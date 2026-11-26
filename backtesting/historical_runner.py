"""Historical event-replay backtester (Part 13). PAPER ONLY.

The runner consumes a chronological stream of recorded events — loaded
from ``token_events`` / ``market_observations`` in the DB, or supplied
as an in-memory fixture stream for tests — and for each mint:

* reconstructs bonding-curve / PumpSwap pool state over time,
* maintains a point-in-time :class:`FeatureStore`, so a strategy at
  decision time ``t`` only ever sees features available at or before
  ``t`` (no look-ahead),
* routes BUY/EXIT decisions through the Phase 5 paper fill engine via a
  replay state provider whose state reflects the replay at landing
  time (decision time + simulated latency),
* closes every open position at the mint's final event (exit attempt);
  a failed final exit leaves the trade recorded as UNSELLABLE with 0
  exit proceeds — dead / abandoned / unsellable tokens are NEVER
  filtered out of the results (no survivorship bias),
* persists ``backtest_runs`` + ``backtest_results`` and (optionally)
  trade-journal entries for trades AND rejections.

Determinism: events are processed in (timestamp, sequence) order, the
executor RNG is seeded from the run config, and client order ids are
derived from the run id + strategy + mint. Same config + same dataset
=> same results.

Event format (dicts or :class:`ReplayEvent`):
``mint``, ``timestamp``, ``kind`` in {create, trade, observation,
graduate, dead}, optional ``features`` (dict), ``feature_available_at``
(dict name->datetime overriding availability for specific features —
used to prove no-look-ahead), ``audit`` (dict), ``price`` (SOL/token
mark), ``side``/``sol_amount``/``token_amount`` (external trades that
move the reconstructed state), ``extra`` (strategy context extras).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime

from backend.database.schema import (
    BacktestResult, BacktestRun, MarketObservation, TokenEvent,
)
from execution import bonding_curve_simulator as curve
from execution import pumpswap_simulator as pumpswap
from execution.fill_engine import Order, StaticStateProvider
from execution.paper_executor import PaperExecutor
from intelligence.common import naive, parse_payload
from strategies.base_strategy import BUY, EXIT, StrategyContext

from .performance_metrics import MetricsBundle, TradeRecord, compute_metrics
from .point_in_time import FeatureStore

TOKEN_SUPPLY_FOR_STATE = 1_000_000_000.0


@dataclass
class ReplayEvent:
    mint: str
    timestamp: datetime
    kind: str = "observation"
    features: dict = field(default_factory=dict)
    feature_available_at: dict = field(default_factory=dict)
    audit: dict | None = None
    price: float | None = None
    side: str | None = None
    sol_amount: float | None = None
    token_amount: float | None = None
    extra: dict = field(default_factory=dict)
    evaluate: bool = True
    # An exact recorded venue state (CurveState / PoolState), e.g. from
    # market_state_snapshots. When present it is adopted verbatim —
    # SOL-native recorded state, never a price-derived reconstruction.
    state: object | None = None


def _as_event(e) -> ReplayEvent:
    if isinstance(e, ReplayEvent):
        return e
    return ReplayEvent(
        mint=e["mint"], timestamp=e["timestamp"], kind=e.get("kind", "observation"),
        features=e.get("features") or {}, feature_available_at=e.get("feature_available_at") or {},
        audit=e.get("audit"), price=e.get("price"), side=e.get("side"),
        sol_amount=e.get("sol_amount"), token_amount=e.get("token_amount"),
        extra=e.get("extra") or {}, evaluate=e.get("evaluate", True),
        state=e.get("state"))


def load_events_from_db(session, start=None, end=None) -> list[ReplayEvent]:
    """Build a chronological replay stream from stored raw observations.

    token_events supply trades/creations (raw_payload parsed); market
    observations supply prices. Nothing is fabricated: mints with no
    price observations simply never produce a tradeable state.
    """
    events: list[ReplayEvent] = []
    for row in session.query(TokenEvent).all():
        t = naive(row.event_time) or naive(row.observed_at)
        if t is None or (start and t < naive(start)) or (end and t >= naive(end)):
            continue
        payload = parse_payload(row.raw_payload)
        kind = "create" if (row.event_type or "").lower() in ("create", "created") else "trade"
        events.append(ReplayEvent(
            mint=row.mint, timestamp=t, kind=kind,
            side=payload.get("side") or (row.event_type or "").upper(),
            sol_amount=payload.get("sol_amount") or payload.get("solAmount"),
            token_amount=payload.get("token_amount"),
            features=payload.get("features") or {}))
    for row in session.query(MarketObservation).all():
        t = naive(row.observed_at)
        if t is None or (start and t < naive(start)) or (end and t >= naive(end)):
            continue
        events.append(ReplayEvent(mint=row.mint, timestamp=t, kind="observation",
                                  price=row.mark_price,
                                  features={"market_cap": row.market_cap,
                                            "current_price": row.mark_price}))
    return sorted(events, key=lambda e: naive(e.timestamp))


def _state_for_price(price: float, graduated: bool, dead: bool):
    """Reconstruct a venue state whose spot price is ``price``."""
    if dead:
        # No exit liquidity: sells simulate to ~0 SOL.
        return curve.CurveState(virtual_sol=1e-9, virtual_tokens=TOKEN_SUPPLY_FOR_STATE,
                                real_tokens_remaining=793_100_000.0)
    if graduated:
        sol_reserve = 100.0
        return pumpswap.PoolState(sol_reserve=sol_reserve,
                                  token_reserve=sol_reserve / price)
    return curve.CurveState(virtual_sol=price * TOKEN_SUPPLY_FOR_STATE,
                            virtual_tokens=TOKEN_SUPPLY_FOR_STATE,
                            real_tokens_remaining=793_100_000.0)


@dataclass
class BacktestConfig:
    position_size_sol: float = 0.5
    initial_bankroll_sol: float = 10.0
    assumed_latency_ms: float = 900.0
    rng_seed: int = 1234
    simulated_failure_rate: float = 0.0
    sol_price_usd: float | None = None
    split: str = "full"

    def fingerprint(self) -> dict:
        return {"position_size_sol": self.position_size_sol,
                "initial_bankroll_sol": self.initial_bankroll_sol,
                "assumed_latency_ms": self.assumed_latency_ms,
                "rng_seed": self.rng_seed,
                "simulated_failure_rate": self.simulated_failure_rate,
                "split": self.split}


@dataclass
class BacktestOutcome:
    run_id: int | None
    strategy_id: str
    trades: list[TradeRecord]
    metrics: MetricsBundle
    decisions: list = field(default_factory=list)   # all Decision objects
    rejections: list = field(default_factory=list)  # decisions != BUY/EXIT
    attempts: dict = field(default_factory=dict)
    final_prices: dict = field(default_factory=dict)  # mint -> last price


class HistoricalRunner:
    def __init__(self, session=None, config: BacktestConfig | None = None):
        self.session = session
        self.config = config or BacktestConfig()

    # -- state reconstruction -------------------------------------------
    def _apply_event_state(self, ev: ReplayEvent, provider, mint_state):
        st = mint_state.setdefault(ev.mint, {"graduated": False, "dead": False,
                                             "state": None, "last_price": None})
        if ev.state is not None:
            # Exact recorded state (round-2 state replay): adopt verbatim.
            st["state"] = ev.state
            st["graduated"] = isinstance(ev.state, pumpswap.PoolState)
            try:
                st["last_price"] = ev.state.spot_price
            except Exception:
                pass
            provider.set_state(ev.mint, st["state"])
            return st
        if ev.kind == "create":
            st["state"] = curve.launch_state()
        elif ev.kind == "graduate":
            st["graduated"] = True
            if ev.price:
                st["state"] = _state_for_price(ev.price, True, False)
        elif ev.kind == "dead":
            st["dead"] = True
            st["state"] = _state_for_price(0.0, st["graduated"], True)
        elif ev.kind == "trade" and ev.side:
            state = st["state"] or curve.launch_state()
            try:
                if isinstance(state, curve.CurveState):
                    res = (curve.simulate_buy(state, ev.sol_amount or 0.0)
                           if ev.side.upper() == "BUY"
                           else curve.simulate_sell(state, ev.token_amount or 0.0))
                else:
                    res = (pumpswap.simulate_buy(state, ev.sol_amount or 0.0)
                           if ev.side.upper() == "BUY"
                           else pumpswap.simulate_sell(state, ev.token_amount or 0.0))
                st["state"] = res.new_state
            except Exception:
                st["state"] = state
        if ev.price is not None and ev.kind in ("observation", "graduate"):
            st["last_price"] = ev.price
            if not st["dead"]:
                st["state"] = _state_for_price(ev.price, st["graduated"], False)
        if st["state"] is not None:
            provider.set_state(ev.mint, st["state"])
        if ev.price is not None:
            st["last_price"] = ev.price
        return st

    # -- main entry point -------------------------------------------------
    def run(self, strategy, events, persist: bool = True,
            journal: bool = False) -> BacktestOutcome:
        cfg = self.config
        events = sorted((_as_event(e) for e in events),
                        key=lambda e: naive(e.timestamp))
        sid = strategy.strategy_id

        run_row = None
        if persist and self.session is not None:
            run_row = BacktestRun(
                strategy=sid,
                config_json=json.dumps(cfg.fingerprint(), sort_keys=True),
                dataset_range=(f"{naive(events[0].timestamp) if events else None}"
                               f"..{naive(events[-1].timestamp) if events else None}"),
                status="RUNNING",
                started_at=events[0].timestamp if events else None)
            self.session.add(run_row)
            self.session.commit()
        run_key = run_row.id if run_row else 0

        provider = StaticStateProvider()
        executor = PaperExecutor(self.session, provider,
                                 initial_bankroll_sol=cfg.initial_bankroll_sol,
                                 simulated_failure_rate=cfg.simulated_failure_rate,
                                 rng_seed=cfg.rng_seed) if self.session is not None else None
        # Without a DB session we still need execution: use a throwaway one.
        if executor is None:
            from sqlalchemy import create_engine
            from sqlalchemy.orm import sessionmaker
            from backend.database.schema import Base
            eng = create_engine("sqlite://")
            Base.metadata.create_all(bind=eng)
            executor = PaperExecutor(sessionmaker(bind=eng)(), provider,
                                     initial_bankroll_sol=cfg.initial_bankroll_sol,
                                     simulated_failure_rate=cfg.simulated_failure_rate,
                                     rng_seed=cfg.rng_seed)

        store = FeatureStore()
        mint_state: dict = {}
        audits: dict = {}
        last_time: dict = {}
        for ev in events:
            last_time[ev.mint] = ev.timestamp
        open_trades: dict[str, dict] = {}
        trades: list[TradeRecord] = []
        decisions, rejections = [], []
        attempts = {"entry_attempts": 0, "entry_failures": 0,
                    "exit_attempts": 0, "exit_failures": 0}
        first_reject_price: dict = {}

        def attempt_exit(mint, when, record):
            attempts["exit_attempts"] += 1
            pos = executor.open_position(sid, mint)
            if pos is None:
                return
            qty = pos.quantity
            basis = pos.cost_basis_sol
            result = executor.execute(Order(
                strategy=sid, mint=mint, side="SELL", token_quantity=qty,
                decision_time=when, assumed_latency_ms=cfg.assumed_latency_ms,
                client_order_id=f"bt-{run_key}-{sid}-{mint}-sell"))
            if result.status in ("FILLED", "PARTIAL") and result.sol_received is not None \
                    and executor.open_position(sid, mint) is None:
                record.update(
                    exit_time=result.landing_time or when,
                    exit_price=result.avg_price,
                    gross_proceeds_sol=result.sol_received + result.network_cost_sol
                                       + result.venue_fee_sol,
                    net_proceeds_sol=result.sol_received,
                    fees_sol=record["entry_fees"] + result.venue_fee_sol
                             + result.network_cost_sol,
                    slippage_pct=(record["entry_slippage"] + result.slippage_pct) / 2.0,
                    status="CLOSED")
            else:
                attempts["exit_failures"] += 1
                record.update(exit_time=when, exit_price=0.0, gross_proceeds_sol=0.0,
                              net_proceeds_sol=0.0,
                              fees_sol=record["entry_fees"],
                              slippage_pct=record["entry_slippage"],
                              unsellable=True, status="UNSELLABLE")
            trades.append(TradeRecord(
                strategy=sid, mint=mint, entry_time=record["entry_time"],
                exit_time=record["exit_time"], entry_price=record["entry_price"],
                exit_price=record["exit_price"], quantity=record["quantity"],
                cost_basis_sol=basis,
                gross_proceeds_sol=record["gross_proceeds_sol"],
                net_proceeds_sol=record["net_proceeds_sol"],
                fees_sol=record["fees_sol"], slippage_pct=record["slippage_pct"],
                latency_ms=cfg.assumed_latency_ms,
                unsellable=record.get("unsellable", False), status=record["status"]))
            open_trades.pop(mint, None)

        for ev in events:
            st = self._apply_event_state(ev, provider, mint_state)
            # Point-in-time features: each feature becomes available at
            # its override time if given, else at the event time.
            for name, value in (ev.features or {}).items():
                avail = (ev.feature_available_at or {}).get(name, ev.timestamp)
                store.add(ev.mint, {name: value}, avail)
            if ev.audit:
                audits[ev.mint] = ev.audit
            if not ev.evaluate:
                continue
            features, available = store.snapshot_as_of(ev.mint, ev.timestamp)
            state = provider.get_state(ev.mint, ev.timestamp)
            ctx = StrategyContext(
                mint=ev.mint, decision_time=ev.timestamp, features=features,
                feature_available_at=available, audit=audits.get(ev.mint),
                curve_state=state if isinstance(state, curve.CurveState) else None,
                pool_state=state if isinstance(state, pumpswap.PoolState) else None,
                extra=dict(ev.extra or {}))
            decision = strategy.evaluate(ctx, session=None)
            decisions.append(decision)
            if decision.decision == BUY and ev.mint not in open_trades:
                attempts["entry_attempts"] += 1
                result = executor.execute(Order(
                    strategy=sid, mint=ev.mint, side="BUY",
                    size_sol=cfg.position_size_sol, decision_time=ev.timestamp,
                    assumed_latency_ms=cfg.assumed_latency_ms,
                    client_order_id=f"bt-{run_key}-{sid}-{ev.mint}-buy"))
                if result.status in ("FILLED", "PARTIAL") and result.position is not None:
                    open_trades[ev.mint] = {
                        "entry_time": result.landing_time or ev.timestamp,
                        "entry_price": result.avg_price,
                        "quantity": result.tokens,
                        "entry_fees": result.venue_fee_sol + result.network_cost_sol,
                        "entry_slippage": result.slippage_pct,
                        "decision": decision}
                else:
                    attempts["entry_failures"] += 1
            elif decision.decision == EXIT and ev.mint in open_trades:
                attempt_exit(ev.mint, ev.timestamp, open_trades[ev.mint])
            elif decision.decision not in (BUY, EXIT):
                rejections.append(decision)
                if ev.mint not in first_reject_price and st.get("last_price"):
                    first_reject_price[ev.mint] = st["last_price"]

        # Final close-out: every still-open position gets an exit attempt
        # at its mint's last event. Failures stay in the results as
        # UNSELLABLE — nothing is survivorship-filtered away.
        for mint, record in list(open_trades.items()):
            attempt_exit(mint, last_time[mint], record)

        final_prices = {m: s.get("last_price") for m, s in mint_state.items()}
        metrics = compute_metrics(trades, initial_capital_sol=cfg.initial_bankroll_sol,
                                  sol_price_usd=cfg.sol_price_usd, attempts=attempts)

        if run_row is not None:
            run_row.status = "COMPLETED"
            run_row.finished_at = events[-1].timestamp if events else None
            m = metrics.after_costs
            self.session.add(BacktestResult(
                run_id=run_row.id, strategy=sid, split=cfg.split,
                trade_count=m.trades, win_rate=m.win_rate.value,
                net_expectancy=m.net_expectancy_sol, profit_factor=(
                    m.profit_factor if m.profit_factor not in (float("inf"), None) else None),
                max_drawdown=m.max_drawdown_sol, net_pnl_sol=m.net_profit_sol))
            self.session.commit()

        outcome = BacktestOutcome(run_id=run_row.id if run_row else None,
                                  strategy_id=sid, trades=trades, metrics=metrics,
                                  decisions=decisions, rejections=rejections,
                                  attempts=attempts, final_prices=final_prices)
        if journal and self.session is not None:
            from analytics.trade_journal import JournalWriter
            writer = JournalWriter(self.session)
            for t in trades:
                writer.record_trade(t, entry_context={
                    "known_at_entry": {}, "filters_passed": [], "filters_failed": [],
                    "simulated_price": t.entry_price, "decision": "BUY",
                    "source": "backtest"})
            for d in rejections:
                start_price = first_reject_price.get(d.mint)
                end_price = final_prices.get(d.mint)
                outcome_pct = ((end_price / start_price - 1.0) * 100.0
                               if start_price and end_price else None)
                writer.record_rejection(
                    strategy=sid, mint=d.mint, reason=d.reason,
                    known_at_entry={}, filters_passed=[], filters_failed=[],
                    simulated_price=start_price,
                    subsequent_outcome={"final_price": end_price,
                                        "return_pct_after_rejection": outcome_pct})
        return outcome
