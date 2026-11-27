"""Backtesting over SOL-native recorded market states (round-2 fix).

WHY THIS MODULE EXISTS
----------------------
The recorded DexScreener ``market_observations`` are USD-denominated
while the replay engine prices in SOL, so running the historical
backtester over them would publish mis-scaled P&L — round 1 therefore
( correctly ) left the Backtesting page with zero runs.

The runner now publishes ``market_state_snapshots``: the exact
SOL-native reconstructed curve/pool states it priced live positions
against (reserves + spot price, timestamped). Those states are a
legitimate replay substrate:

* events are built ONLY from recorded snapshots — each event adopts
  the recorded state verbatim (no price-derived reconstruction);
* features are computed point-in-time from the snapshot series itself
  (current price, change vs the mint's first recorded state, running
  price swing) — nothing from after the event time is used;
* the run executes in a SCRATCH database (the paper executor writes
  order/position rows; the live paper-trading tables must never be
  polluted by a backtest), and only the resulting ``backtest_runs`` /
  ``backtest_results`` rows are imported into the production DB;
* splits are chronological (training / validation / test) via the
  existing walk-forward utilities; results are labelled SIMULATED by
  the dashboard, like all P&L in this system.

Strategies: the two Part 13 baselines whose inputs this data can
honestly supply — ``baseline_simple_momentum`` (price_change feature)
and ``baseline_buy_every_eligible`` (state presence). The production
strategies need series the free data does not record (unique buyers,
buy/sell imbalance, ...); they are NOT replayed on invented features.

PAPER ONLY — simulated fills against recorded states; no real funds.
"""
from __future__ import annotations

import json
import pathlib
import tempfile
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    BacktestResult, BacktestRun, Base, MarketStateSnapshot,
)
from execution import bonding_curve_simulator as curve
from execution import pumpswap_simulator as pumpswap
from intelligence.common import naive

from .experiment_manager import BASELINES
from .historical_runner import BacktestConfig, HistoricalRunner, ReplayEvent
from .walk_forward import Split, partition_events

STRATEGIES = ("simple_momentum", "buy_every_eligible")
MIN_SNAPSHOTS_PER_MINT = 2


def _state_from_snapshot(snap):
    if snap.venue == "pumpswap":
        return pumpswap.PoolState(
            sol_reserve=snap.sol_reserve or 0.0,
            token_reserve=snap.token_reserve or 0.0, canonical=True)
    return curve.CurveState(
        virtual_sol=snap.virtual_sol or 0.0,
        virtual_tokens=snap.virtual_tokens or 0.0,
        real_tokens_remaining=snap.real_tokens_remaining or 0.0)


def load_state_events(session, min_snapshots: int = MIN_SNAPSHOTS_PER_MINT):
    """Build the replay stream from recorded market_state_snapshots.

    One event per snapshot, carrying the exact recorded state. Features
    are derived point-in-time from the mint's own snapshot series up to
    and including that snapshot. Mints with fewer than ``min_snapshots``
    recorded states cannot support an entry AND an exit observation and
    are excluded (counted in the returned stats)."""
    rows = (session.query(MarketStateSnapshot)
            .order_by(MarketStateSnapshot.mint,
                      MarketStateSnapshot.exported_at,
                      MarketStateSnapshot.id).all())
    by_mint: dict[str, list] = {}
    for row in rows:
        by_mint.setdefault(row.mint, []).append(row)
    events: list[ReplayEvent] = []
    used = 0
    for mint, snaps in by_mint.items():
        snaps = [s for s in snaps
                 if s.exported_at is not None and s.spot_price_sol]
        if len(snaps) < min_snapshots:
            continue
        used += 1
        first_spot = snaps[0].spot_price_sol
        spots: list[float] = []
        for snap in snaps:
            spot = snap.spot_price_sol
            spots.append(spot)
            features = {
                "current_price": spot,
                "price_change": ((spot / first_spot - 1.0) * 100.0
                                 if first_spot else 0.0),
                "price_swing_pct": ((max(spots) - min(spots)) / min(spots)
                                    * 100.0 if min(spots) > 0 else 0.0),
            }
            events.append(ReplayEvent(
                mint=mint, timestamp=snap.exported_at, kind="state",
                features=features, price=spot,
                state=_state_from_snapshot(snap)))
    events.sort(key=lambda e: naive(e.timestamp))
    stats = {"mints_total": len(by_mint), "mints_used": used,
             "snapshots": len(rows), "events": len(events)}
    return events, stats


def chronological_splits(events):
    """60/20/20 contiguous splits named for the dashboard's split keys."""
    start = naive(events[0].timestamp)
    # Split.contains is end-exclusive, so the end bound must sit AFTER
    # the last event: using the last event's own timestamp as the bound
    # silently dropped every event at that timestamp from all splits
    # (they partitioned into "outside"). Phase 8 audit fix.
    from datetime import timedelta
    end = naive(events[-1].timestamp) + timedelta(microseconds=1)
    total = end - start
    t_end = start + total * 0.6
    v_end = t_end + total * 0.2
    return (Split("training", start, t_end),
            Split("validation", t_end, v_end),
            Split("test", v_end, end))


def run_state_replay(prod_session, *, scratch_path=None,
                     strategies=STRATEGIES) -> dict:
    """Execute the state-replay backtest and import its run/result rows
    into the production session's database. Returns a summary dict."""
    events, stats = load_state_events(prod_session)
    if not events:
        return {"ran": False, "reason": "no mints with >= "
                f"{MIN_SNAPSHOTS_PER_MINT} recorded market states yet",
                **stats}
    splits = chronological_splits(events)
    parts = partition_events(events, splits)

    tmp = None
    if scratch_path is None:
        fd, tmp = tempfile.mkstemp(suffix="-backtest.db")
        import os
        os.close(fd)
        scratch_path = tmp
    engine = create_engine(f"sqlite:///{scratch_path}")
    Base.metadata.create_all(bind=engine)
    scratch = sessionmaker(bind=engine)()
    imported = []
    try:
        for key in strategies:
            strategy = BASELINES[key]()
            for split in splits:
                split_events = parts[split.name]
                if not split_events:
                    continue
                cfg = BacktestConfig(split=split.name,
                                     position_size_sol=0.5,
                                     initial_bankroll_sol=10.0)
                runner = HistoricalRunner(scratch, cfg)
                outcome = runner.run(strategy, split_events, persist=True)
                imported.append({
                    "strategy": strategy.strategy_id, "split": split.name,
                    "run_id": outcome.run_id,
                    "trades": len(outcome.trades)})
        # Import run + result rows into production (fresh ids there).
        id_map = {}
        for run in scratch.query(BacktestRun).all():
            cfg_obj = {}
            try:
                cfg_obj = json.loads(run.config_json or "{}")
            except (ValueError, TypeError):
                pass
            cfg_obj["dataset"] = ("market_state_snapshots — SOL-native "
                                  "recorded reconstructed states")
            cfg_obj["source"] = "backtesting.state_replay"
            new = BacktestRun(
                strategy=run.strategy, config_json=json.dumps(cfg_obj),
                dataset_range=run.dataset_range, status=run.status,
                started_at=run.started_at, finished_at=run.finished_at)
            prod_session.add(new)
            prod_session.flush()
            id_map[run.id] = new.id
        for res in scratch.query(BacktestResult).all():
            prod_session.add(BacktestResult(
                run_id=id_map[res.run_id], strategy=res.strategy,
                split=res.split, trade_count=res.trade_count,
                win_rate=res.win_rate, net_expectancy=res.net_expectancy,
                profit_factor=res.profit_factor,
                max_drawdown=res.max_drawdown, net_pnl_sol=res.net_pnl_sol))
        prod_session.commit()
    finally:
        scratch.close()
        engine.dispose()
        if tmp:
            pathlib.Path(tmp).unlink(missing_ok=True)
    return {"ran": True, "runs_imported": len(id_map),
            "outcomes": imported, **stats}


def main() -> int:
    import logging
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    from backend.database import session as db_session
    db_session.create_all()
    session = db_session.SessionLocal()
    try:
        summary = run_state_replay(session)
    finally:
        session.close()
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
