"""Phase 7 — continuous paper trading runner.

ONE async process that runs the whole paper-trading terminal:

* **Ingestion** — PumpPortal primary via the provider manager (single
  connection enforced there), Solana public-RPC websocket fallback
  automatic, PumpSwap/migration tracking, and the DexScreener poller
  writing ``market_observations``. Ingestion runs as its own tasks; a
  failure in strategy code can never stop it.
* **Watchlist** — every new mint is audit+score evaluated shortly after
  creation (``auditor.token_safety`` -> ``audit_results``;
  ``scoring.feature_engine`` -> ``feature_snapshots`` with the launch
  score stored on the snapshot row), using only data available then.
* **Strategies** — the five Phase-4 strategies, driven by the data that
  actually exists (see ``runner/market_state.py`` for the data reality):
    - launch_sniper variants at their timing horizons, measured from the
      create event: ``decision_time = create_time + horizon_ms``; features
      are built point-in-time as of that decision time and the strategy
      itself enforces its slot-0 whitelist;
    - graduation_dip / momentum_confirmation / hybrid_adaptive on new
      DexScreener market observations and on migrations (throttled per
      strategy+mint so the decisions table stays a research record, not
      a flood);
    - wallet_following on a schedule. It needs followed-wallet trade
      activity, which the free data set does NOT provide (no per-trade
      stream); with no activity it WAITs, honestly, and says why.
* **Execution** — BUY decisions route through ``risk.portfolio_limits``
  and ``risk.position_sizing`` into the paper executor (landing-time
  repricing against the reconstructed state provider). Open positions are
  run through ``risk.exit_manager`` on every new observation. Trades and
  rejections are written to the trade journal.
* **Operations** — heartbeat to ``system_health`` every ~15s, provider
  health via the provider manager, emergency halts honoured (entries
  blocked by portfolio_limits; alerts raised by monitoring), daily report
  generated into ``data/exports/``, dashboard snapshot pushed every
  ~5 minutes when configured, clean SIGINT/SIGTERM shutdown.

Robustness rule: every per-mint unit of work is wrapped in try/except and
logged — one bad mint never kills the process.

PAPER TRADING ONLY. There is no wallet, keypair, signing or transaction
submission code here or anywhere in this project. All capital is
fictional (per-strategy simulated SOL bankrolls from config).

Usage:
    .venv/bin/python -m runner.paper_trader [--duration SECONDS]
                                            [--db-path PATH]
                                            [--solana-only]
                                            [--no-dexscreener]
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
import pathlib
import signal
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

from analytics.daily_report import generate_daily_report
from analytics.trade_journal import JournalWriter
from auditor.token_safety import audit_token
from backend.core.config import PROJECT_ROOT, load_strategies
from backend.database.schema import (
    AuditResult, ExperimentConfig, FeatureSnapshot, MarketObservation,
    MarketStateSnapshot, PaperPosition, PaperTrade, Token, TokenEvent,
)
from execution import bonding_curve_simulator as curve
from execution import pumpswap_simulator as pumpswap
from execution.fill_engine import Order
from execution.paper_executor import PaperExecutor, PositionState
from ingestion.historical_collector import HistoricalCollector
from ingestion.provider_manager import ProviderManager, build_session_factory
from ingestion.pumpfun_listener import PumpFunListener
from ingestion.pumpswap_listener import PumpSwapListener
from intelligence.common import naive, parse_payload
from monitoring import alerts as alerts_module
from monitoring.audit_log import AuditLogger
from risk.emergency_controls import EmergencyControls
from risk.exit_manager import ExitManager
from risk.portfolio_limits import PortfolioLimits, load_limits
from risk.position_sizing import position_size
from scoring.feature_engine import build_features
from scoring.launch_score import launch_score
from strategies.base_strategy import BUY, EXIT, REJECT, Decision, StrategyContext
from strategies.graduation_dip import GraduationDip
from strategies.hybrid_adaptive import HybridAdaptive
from strategies.launch_sniper import HORIZONS_MS, VARIANTS, LaunchSniper
from strategies.momentum_confirmation import MomentumConfirmation
from strategies.wallet_following import WalletFollowing

from .market_state import ReconstructedStateProvider

log = logging.getLogger("runner.paper_trader")

# Module-level so tests can shrink the sniper grid.
SNIPER_HORIZONS_MS = list(HORIZONS_MS)
SNIPER_VARIANTS = list(VARIANTS.keys())

OBSERVATION_STRATEGIES = ("graduation_dip", "momentum_confirmation",
                          "hybrid_adaptive")
GRADUATED_STATUSES = ("GRADUATED", "PUMPSWAP_ACTIVE")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def strategy_ids() -> list[str]:
    cfg = load_strategies() or {}
    ids = [s.get("id") for s in cfg.get("strategies", []) if s.get("id")]
    return ids or ["launch_sniper", "graduation_dip", "momentum_confirmation",
                   "hybrid_adaptive", "wallet_following"]


STRATEGY_IDS = strategy_ids()


def _normalize_availability(available: dict | None,
                            decision_time: datetime) -> dict:
    """feature_engine stores availability as strings; FeatureView compares
    datetimes. Convert strings back to datetimes (unparseable markers such
    as "stored-latest" mean the feature was built as-of the decision time,
    so the decision time itself is the honest availability)."""
    out = {}
    for key, value in (available or {}).items():
        if isinstance(value, datetime):
            out[key] = naive(value)
        elif isinstance(value, str):
            try:
                out[key] = naive(datetime.fromisoformat(value))
            except ValueError:
                out[key] = naive(decision_time)
        else:
            out[key] = naive(decision_time)
    return out


def _estimated_exit_liquidity_sol(state, max_position_sol: float) -> float:
    """SOL the simulator would pay out for a max-size position bought now —
    the depth figure position sizing is allowed to lean on."""
    try:
        if isinstance(state, curve.CurveState):
            tokens = curve.tokens_out_for_sol(state, max_position_sol)
            return curve.sol_out_for_tokens(state, tokens)
        tokens = pumpswap.simulate_buy(state, max_position_sol).tokens_out
        return pumpswap.sol_out_for_tokens(state, tokens)
    except Exception:
        return 0.0


class PaperTrader:
    """The continuous paper-trading process (see module docstring)."""

    def __init__(
        self,
        session_factory=None,
        *,
        db_path: str | pathlib.Path | None = None,
        enable_ingestion: bool = True,
        enable_dexscreener: bool = True,
        solana_only: bool = False,
        ingestion_factory: Optional[Callable] = None,
        dexscreener_interval: float = 60.0,
        pumpswap_interval: float = 120.0,
        poll_interval: float = 1.0,
        heartbeat_interval: float = 15.0,
        sync_interval: float = 300.0,
        wallet_interval: float = 300.0,
        obs_eval_interval: float = 60.0,
        alerts_interval: float = 60.0,
        exit_sweep_interval: float = 30.0,
        export_dir: str | pathlib.Path | None = None,
        controls_path: str | pathlib.Path | None = None,
        assumed_latency_ms: float = 900.0,
        max_tokens_per_cycle: int = 25,
    ):
        self.session_factory = session_factory or build_session_factory(db_path)
        self.manager = ProviderManager(session_factory=self.session_factory)
        self.enable_ingestion = enable_ingestion
        self.enable_dexscreener = enable_dexscreener
        self.solana_only = solana_only
        self.ingestion_factory = ingestion_factory
        self.dexscreener_interval = dexscreener_interval
        self.pumpswap_interval = pumpswap_interval
        self.poll_interval = poll_interval
        self.heartbeat_interval = heartbeat_interval
        self.sync_interval = sync_interval
        self.wallet_interval = wallet_interval
        self.obs_eval_interval = obs_eval_interval
        self.alerts_interval = alerts_interval
        self.exit_sweep_interval = exit_sweep_interval
        self.assumed_latency_ms = assumed_latency_ms
        self.max_tokens_per_cycle = max_tokens_per_cycle
        self.export_dir = (pathlib.Path(export_dir) if export_dir
                           else PROJECT_ROOT / "data" / "exports")

        # Risk stack (file-backed emergency controls so halts survive
        # restarts and can be set by any process).
        self.controls = EmergencyControls(controls_path) if controls_path \
            else EmergencyControls()
        self.limits = load_limits()
        self.limits_engine = PortfolioLimits(limits=self.limits,
                                             controls=self.controls)
        self.exit_manager = ExitManager()

        # Reconstructed market state + paper executor (fictional capital).
        self.provider = ReconstructedStateProvider()
        self._executor_session = self.session_factory()
        self.executor = PaperExecutor(
            self._executor_session, self.provider,
            initial_bankroll_sol=float(self.limits["initial_bankroll_sol"]),
        )

        self.strategies = {
            "launch_sniper": LaunchSniper(),
            "graduation_dip": GraduationDip(),
            "momentum_confirmation": MomentumConfirmation(),
            "hybrid_adaptive": HybridAdaptive(),
            "wallet_following": WalletFollowing(),
        }
        self.audit = AuditLogger(self.session_factory, actor="paper_trader")

        self.stop_event = asyncio.Event()
        self._pumpfun: Optional[PumpFunListener] = None

        # Watchlist bookkeeping (in-memory; DB checks make restarts safe).
        self._processed_tokens: set[str] = set()
        self._sniper_pending: dict[str, datetime] = {}   # mint -> create_time (naive)
        self._sniper_done: set[tuple[str, int, str]] = set()
        self._sniper_features: dict[tuple[str, int], tuple[dict, dict]] = {}
        self._audit_cache: dict[str, dict] = {}
        self._last_obs_eval: dict[tuple[str, str], datetime] = {}
        self._obs_watermark = 0
        self._migration_watermark = 0
        self._alerted_keys: set[str] = set()
        # Mints whose reconstructed state changed since the last publish;
        # flushed to market_state_snapshots on the report tick so the
        # dashboard can price positions/scanner rows from real state.
        self._state_dirty: set[str] = set()
        self._creators_dirty: set[str] = set()
        self._last_alerts_check = 0.0
        self._last_wallet_eval = 0.0
        self._last_report_check = 0.0
        self._last_exit_sweep = 0.0
        self.stats = {
            "tokens_processed": 0, "observations_processed": 0,
            "migrations_processed": 0, "decisions_handled": 0,
            "buys_filled": 0, "buys_rejected": 0, "exits_filled": 0,
            "errors": 0, "sync_pushes_ok": 0, "sync_pushes_failed": 0,
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def stop(self) -> None:
        self.stop_event.set()

    async def run(self, duration: Optional[float] = None) -> dict:
        """Run until stopped (signal / stop() / duration). Returns stats."""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass  # not in main thread; stop() still works

        self._restore_positions()
        # Counters are process-local; seed them from the DB so reported
        # stats reflect system totals (including positions restored after
        # a restart), not only this process's own fills.
        try:
            _s = self.session_factory()
            try:
                self.stats["buys_filled"] = _s.query(PaperPosition).count()
                self.stats["exits_filled"] = _s.query(PaperTrade).filter(
                    PaperTrade.status == "CLOSED").count()
            finally:
                _s.close()
        except Exception:
            log.exception("stats seeding failed; counters start at zero")
        self._init_watermarks()
        self._seed_experiment_configs()
        self._ensure_daily_report()
        self.audit.runner_started(
            f"ingestion={self.enable_ingestion} dexscreener={self.enable_dexscreener} "
            f"solana_only={self.solana_only} strategies={','.join(STRATEGY_IDS)}")
        self.manager.heartbeat("paper_trader", "Running", "runner started")
        log.info("paper trader started (PAPER ONLY); strategies=%s", STRATEGY_IDS)

        tasks: list[asyncio.Task] = []
        if self.enable_ingestion:
            tasks.extend(await self._start_ingestion(self.stop_event))
        tasks.append(asyncio.create_task(self._heartbeat_loop(self.stop_event)))
        tasks.append(asyncio.create_task(self._supervise_loop(self.stop_event)))
        tasks.append(asyncio.create_task(self._sync_loop(self.stop_event)))

        try:
            if duration:
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=duration)
                except asyncio.TimeoutError:
                    pass
                self.stop_event.set()
            else:
                await self.stop_event.wait()
        except asyncio.CancelledError:
            self.stop_event.set()
        finally:
            self.stop_event.set()
            for task in tasks:
                task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout=15)
            except asyncio.TimeoutError:
                log.warning("some runner tasks did not stop within 15s; "
                            "forcing shutdown")
            try:
                await self.manager.close_pumpportal()
            except Exception:
                pass
            self.manager.heartbeat("paper_trader", "Stopped", "clean shutdown")
            self.audit.runner_stopped(f"stats={self.stats}")
            log.info("paper trader stopped; stats=%s", self.stats)
        return self.stats

    async def _start_ingestion(self, stop_event: asyncio.Event) -> list[asyncio.Task]:
        """Start ingestion tasks. A custom factory (tests) may replace the
        real components entirely; it receives (trader, stop_event) and
        returns a list of tasks (or a coroutine resolving to one)."""
        if self.ingestion_factory is not None:
            result = self.ingestion_factory(self, stop_event)
            if inspect.isawaitable(result):
                result = await result
            return list(result or [])

        pumpswap = PumpSwapListener(
            self.manager, self.session_factory,
            poll_interval_seconds=self.pumpswap_interval)
        pumpfun = PumpFunListener(
            self.manager, self.session_factory,
            on_migration=pumpswap.handle_migration)
        self._pumpfun = pumpfun
        tasks: list[asyncio.Task] = []
        if self.solana_only:
            tasks.append(asyncio.create_task(self.manager.run_with_reconnect(
                "solana_public_rpc",
                lambda: pumpfun.run_solana_fallback(stop_event),
                stop_event, max_backoff=60.0)))
        else:
            tasks.append(asyncio.create_task(pumpfun.run(stop_event)))
        # Periodic Solana RPC probe: the WS fallback only runs while
        # PumpPortal is down, so without this the provider's health row
        # would never recover from a single transient fallback failure.
        tasks.append(asyncio.create_task(
            self.manager.solana_probe_loop(stop_event)))
        tasks.append(asyncio.create_task(pumpswap.run(stop_event)))
        if self.enable_dexscreener:
            collector = HistoricalCollector(
                self.manager, self.session_factory,
                poll_interval_seconds=self.dexscreener_interval)
            tasks.append(asyncio.create_task(collector.run(stop_event)))
        # On-chain enrichment: writes the authority/holder snapshots the
        # auditor reads (without it every audit check stays UNKNOWN).
        from ingestion.enrichment_collector import EnrichmentCollector
        enrichment = EnrichmentCollector(self.manager, self.session_factory)
        tasks.append(asyncio.create_task(enrichment.run(stop_event)))
        # Ingestion heartbeat (component "ingestion"), reusing Phase 2's loop.
        from ingestion.run_listener import heartbeat_loop
        tasks.append(asyncio.create_task(
            heartbeat_loop(self.manager, stop_event, pumpfun)))
        return tasks

    def _init_watermarks(self) -> None:
        """Only NEW observations/migrations drive trading after startup;
        history is not replayed into the reconstructed state."""
        session = self.session_factory()
        try:
            self._obs_watermark = session.query(MarketObservation.id).order_by(
                MarketObservation.id.desc()).limit(1).scalar() or 0
            self._migration_watermark = session.query(TokenEvent.id).filter(
                TokenEvent.event_type == "MIGRATION").order_by(
                TokenEvent.id.desc()).limit(1).scalar() or 0
        finally:
            session.close()

    def _restore_positions(self) -> None:
        """Rebuild the executor's in-memory positions from OPEN DB rows so
        positions opened before a restart keep being exit-managed.

        Approximation (documented): cost basis is rebuilt as
        entry_price x quantity (the original network costs are not stored
        per position), and exit-manager bookkeeping (peak price, the
        sold-half-at-2x flag) restarts from the entry price.

        The provider's USD baseline is re-anchored at the mint's latest
        stored observation: the reconstructed state rescales by the
        RATIO between consecutive observations, so without an anchor the
        first post-restart observation would become the baseline and the
        entire entry->now price move would be invisible — marks would
        sit at entry level forever despite fresh observations flowing.
        """
        session = self.session_factory()
        try:
            rows = (session.query(PaperPosition)
                    .filter(PaperPosition.status == "OPEN").all())
            restored = 0
            for row in rows:
                trade = (session.query(PaperTrade)
                         .filter(PaperTrade.strategy == row.strategy,
                                 PaperTrade.mint == row.mint,
                                 PaperTrade.status == "OPEN")
                         .order_by(PaperTrade.id.desc()).first())
                token = session.query(Token).filter_by(mint=row.mint).first()
                venue = ("pumpswap" if token is not None
                         and token.status in GRADUATED_STATUSES else "curve")
                self.executor.positions[(row.strategy, row.mint)] = PositionState(
                    strategy=row.strategy, mint=row.mint,
                    quantity=row.quantity or 0.0,
                    entry_price=row.entry_price or 0.0,
                    cost_basis_sol=(row.entry_price or 0.0) * (row.quantity or 0.0),
                    opened_at=naive(row.opened_at) or naive(utcnow()),
                    venue=venue, peak_price=row.entry_price or 0.0,
                    db_position_id=row.id,
                    db_trade_id=trade.id if trade else None)
                # Re-anchor the USD baseline at the last stored
                # observation (see docstring): apply_observation records
                # the baseline without rescaling, so the next fresh
                # observation moves the state by the true ratio.
                latest_obs = (session.query(MarketObservation)
                              .filter(MarketObservation.mint == row.mint)
                              .order_by(MarketObservation.id.desc())
                              .first())
                if latest_obs is not None and latest_obs.mark_price:
                    self.provider.apply_observation(
                        row.mint, latest_obs.mark_price,
                        naive(latest_obs.observed_at))
                restored += 1
            if restored:
                log.info("restored %d open paper positions from DB", restored)
        except Exception:
            log.exception("position restore failed; continuing with none")
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Supervise loop: watchlist + strategies + exits + housekeeping
    # ------------------------------------------------------------------

    async def _supervise_loop(self, stop_event: asyncio.Event) -> None:
        import time as _time
        while not stop_event.is_set():
            try:
                # Cooperative yields between sub-steps: the sync work
                # below can run for seconds during a backlog, and without
                # yields it starves the event loop so badly that the
                # websocket handshakes (PumpPortal / Solana fallback)
                # time out — ingestion stalls exactly when there is the
                # most data to process.
                self._process_new_tokens()
                await asyncio.sleep(0)
                self._process_sniper_due()
                await asyncio.sleep(0)
                self._process_new_migrations()
                await asyncio.sleep(0)
                self._process_new_observations()
                await asyncio.sleep(0)
                now_mono = _time.monotonic()
                if now_mono - self._last_exit_sweep >= self.exit_sweep_interval:
                    self._last_exit_sweep = now_mono
                    self._sweep_time_exits()
                    await asyncio.sleep(0)
                if now_mono - self._last_wallet_eval >= self.wallet_interval:
                    self._last_wallet_eval = now_mono
                    self._evaluate_wallet_following()
                if now_mono - self._last_alerts_check >= self.alerts_interval:
                    self._last_alerts_check = now_mono
                    self._check_alerts()
                if now_mono - self._last_report_check >= 60.0:
                    self._last_report_check = now_mono
                    self._ensure_daily_report()
                    self._publish_market_states()
                    self._flush_deployer_metrics()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.stats["errors"] += 1
                log.exception("supervise cycle failed; continuing")
            try:
                await asyncio.wait_for(stop_event.wait(),
                                       timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------
    # Watchlist: new tokens -> state seed, audit, features + launch score
    # ------------------------------------------------------------------

    def _process_new_tokens(self) -> None:
        session = self.session_factory()
        try:
            # Newest first: the live scanner and the sniper horizons care
            # about fresh launches; oldest-first processing left the
            # newest tokens (the ones the dashboard shows) unprocessed —
            # and their state unpublished — for whole backlog cycles.
            rows = (session.query(Token).order_by(Token.id.desc())
                    .limit(500).all())
            pending = [r for r in rows if r.mint not in self._processed_tokens]
        finally:
            session.close()
        for token in pending[: self.max_tokens_per_cycle]:
            try:
                self._process_token(token.mint)
            except Exception:
                self.stats["errors"] += 1
                log.exception("watchlist processing failed for %s", token.mint)
            finally:
                self._processed_tokens.add(token.mint)

    def _process_token(self, mint: str) -> None:
        session = self.session_factory()
        try:
            token = session.query(Token).filter_by(mint=mint).first()
            if token is None:
                return
            create_event = (session.query(TokenEvent)
                            .filter(TokenEvent.mint == mint,
                                    TokenEvent.event_type == "CREATE")
                            .order_by(TokenEvent.id).first())
            payload = parse_payload(create_event.raw_payload) if create_event else {}
            create_time = (
                naive(create_event.event_time if create_event else None)
                or naive(create_event.observed_at if create_event else None)
                or naive(token.block_time) or naive(token.detected_at)
                or naive(utcnow()))

            # 1) Seed reconstructed state from the create event.
            self.provider.seed_create(mint, payload)
            self._state_dirty.add(mint)
            if token.creator_wallet:
                self._creators_dirty.add(token.creator_wallet)
            if token.status in GRADUATED_STATUSES:
                self.provider.seed_graduated(mint)

            # 2) Audit (once per mint; audit_results are the record).
            existing_audit = (session.query(AuditResult)
                              .filter_by(mint=mint).first())
            if existing_audit is None:
                summary = audit_token(session, mint)
            else:
                summary = {"mint": mint,
                           "overall_classification":
                           existing_audit.overall_classification}
            self._audit_cache[mint] = summary

            # 3) Features + launch score at processing time.
            built = build_features(session, mint, as_of=utcnow())
            self._store_launch_score(session, mint, built["features"])

            # 4) Register for sniper-horizon evaluations from create time.
            self._sniper_pending[mint] = create_time
            self.stats["tokens_processed"] += 1
            log.info("watchlist: %s audited=%s state=%s",
                     mint, summary.get("overall_classification"),
                     self.provider.seed_source(mint))
        finally:
            session.close()

    def _store_launch_score(self, session, mint: str, features: dict) -> float:
        score = launch_score(features)["launch_score"]
        snap = (session.query(FeatureSnapshot).filter_by(mint=mint)
                .order_by(FeatureSnapshot.id.desc()).first())
        if snap is not None:
            snap.launch_score = score
            session.commit()
        return score

    def _audit_summary(self, session, mint: str) -> Optional[dict]:
        cached = self._audit_cache.get(mint)
        if cached is not None:
            return cached
        row = (session.query(AuditResult).filter_by(mint=mint)
               .order_by(AuditResult.id.desc()).first())
        if row is None:
            return None
        summary = {"mint": mint,
                   "overall_classification": row.overall_classification}
        self._audit_cache[mint] = summary
        return summary

    # ------------------------------------------------------------------
    # Feature/context construction (point-in-time, augmented honestly)
    # ------------------------------------------------------------------

    def _build_context(self, session, mint: str, decision_time: datetime,
                       *, extra: Optional[dict] = None) -> StrategyContext:
        built = build_features(session, mint, as_of=decision_time)
        features = dict(built["features"] or {})
        self._augment_features(session, mint, features, decision_time)
        available = _normalize_availability(built["feature_available_at"],
                                            decision_time)
        state = self.provider.get_state(mint, decision_time)
        return StrategyContext(
            mint=mint, decision_time=naive(decision_time), features=features,
            feature_available_at=available,
            audit=self._audit_summary(session, mint),
            curve_state=state if isinstance(state, curve.CurveState) else None,
            pool_state=state if isinstance(state, pumpswap.PoolState) else None,
            extra=extra or {})

    def _augment_features(self, session, mint: str, features: dict,
                          decision_time: datetime) -> None:
        """Add features derivable from stored market observations.

        Units: observation prices are USD (DexScreener); the strategies
        only ever compare them *relatively* (dip from high, swing), which
        is currency-independent. Features that cannot be derived from
        stored data (unique-buyer series, sell-pressure stabilisation,
        dev-buy size, ...) are left absent — strategies then WAIT/REJECT
        with that reason instead of trading on invented data.
        """
        dt_n = naive(decision_time)
        obs = (session.query(MarketObservation)
               .filter(MarketObservation.mint == mint)
               .order_by(MarketObservation.observed_at).all())
        obs = [o for o in obs if naive(o.observed_at) is None
               or dt_n is None or naive(o.observed_at) <= dt_n]
        prices = [o.mark_price for o in obs if o.mark_price]
        if prices:
            features["current_price"] = prices[-1]
            window = [o.mark_price for o in obs
                      if o.mark_price and naive(o.observed_at) is not None
                      and dt_n is not None
                      and (dt_n - naive(o.observed_at)) <= timedelta(minutes=10)]
            if window:
                features["high_10m_price"] = max(window)
            if len(prices) >= 2 and min(prices) > 0:
                features["price_swing_pct"] = (
                    (max(prices) - min(prices)) / min(prices)) * 100.0
            volumes = [o.volume for o in obs if o.volume is not None]
            if len(volumes) >= 2:
                features["volume_series"] = volumes
        # feature_engine reports insider concentration as a fraction under
        # "insider_concentration"; strategies read percentage points.
        insider = features.get("insider_concentration")
        if insider is not None and features.get("insider_concentration_pct") is None:
            features["insider_concentration_pct"] = (
                insider * 100.0 if insider <= 1.0 else insider)
        # Pool age for graduated tokens: minutes since the migration event.
        migration = (session.query(TokenEvent)
                     .filter(TokenEvent.mint == mint,
                             TokenEvent.event_type == "MIGRATION")
                     .order_by(TokenEvent.id).first())
        if migration is not None:
            mig_time = naive(migration.event_time) or naive(migration.observed_at)
            if mig_time is not None and dt_n is not None and dt_n >= mig_time:
                features["pool_age_minutes"] = (dt_n - mig_time).total_seconds() / 60.0

    # ------------------------------------------------------------------
    # Sniper horizons
    # ------------------------------------------------------------------

    def _process_sniper_due(self) -> None:
        now = naive(utcnow())
        finished = []
        for mint, create_time in list(self._sniper_pending.items()):
            try:
                for horizon in SNIPER_HORIZONS_MS:
                    decision_time = create_time + timedelta(milliseconds=horizon)
                    if decision_time > now:
                        continue  # horizon not reached yet
                    for variant in SNIPER_VARIANTS:
                        key = (mint, horizon, variant)
                        if key in self._sniper_done:
                            continue
                        self._evaluate_sniper(mint, decision_time, horizon, variant)
                        self._sniper_done.add(key)
                if all((mint, h, v) in self._sniper_done
                       for h in SNIPER_HORIZONS_MS for v in SNIPER_VARIANTS):
                    finished.append(mint)
            except Exception:
                self.stats["errors"] += 1
                log.exception("sniper evaluation failed for %s", mint)
        for mint in finished:
            self._sniper_pending.pop(mint, None)

    def _evaluate_sniper(self, mint: str, decision_time: datetime,
                         horizon_ms: int, variant: str) -> None:
        session = self.session_factory()
        try:
            # Features built once per (mint, horizon), shared by variants:
            # one feature_snapshots row per horizon, point-in-time as of
            # the decision time.
            cache_key = (mint, horizon_ms)
            if cache_key not in self._sniper_features:
                built = build_features(session, mint, as_of=decision_time)
                self._store_launch_score(session, mint, built["features"])
                self._sniper_features[cache_key] = (
                    dict(built["features"] or {}),
                    _normalize_availability(built["feature_available_at"],
                                            decision_time))
            features, available = self._sniper_features[cache_key]
            state = self.provider.get_state(mint, decision_time)
            ctx = StrategyContext(
                mint=mint, decision_time=naive(decision_time),
                features=features, feature_available_at=available,
                audit=self._audit_summary(session, mint),
                curve_state=state if isinstance(state, curve.CurveState) else None,
                pool_state=state if isinstance(state, pumpswap.PoolState) else None)
            decision = self.strategies["launch_sniper"].evaluate(
                ctx, session=session, horizon_ms=horizon_ms, variant=variant)
            self._handle_decision(decision, ctx)
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Migrations + observations: state, exits, observation strategies
    # ------------------------------------------------------------------

    def _process_new_migrations(self) -> None:
        session = self.session_factory()
        try:
            rows = (session.query(TokenEvent)
                    .filter(TokenEvent.event_type == "MIGRATION",
                            TokenEvent.id > self._migration_watermark)
                    .order_by(TokenEvent.id).limit(200).all())
            events = [(r.mint, naive(r.event_time) or naive(r.observed_at), r.id)
                      for r in rows]
        finally:
            session.close()
        for mint, when, row_id in events:
            self._migration_watermark = max(self._migration_watermark, row_id)
            if not mint:
                continue
            try:
                self.provider.seed_graduated(mint)
                self.stats["migrations_processed"] += 1
                # Graduation is new information: evaluate the
                # observation-driven strategies immediately.
                self._evaluate_observation_strategies(
                    mint, when or naive(utcnow()), force=True)
            except Exception:
                self.stats["errors"] += 1
                log.exception("migration processing failed for %s", mint)

    def _process_new_observations(self) -> None:
        session = self.session_factory()
        try:
            rows = (session.query(MarketObservation)
                    .filter(MarketObservation.id > self._obs_watermark)
                    .order_by(MarketObservation.id).limit(500).all())
            observations = [(r.mint, r.mark_price, naive(r.observed_at), r.id)
                            for r in rows]
        finally:
            session.close()
        for mint, price, observed_at, row_id in observations:
            self._obs_watermark = max(self._obs_watermark, row_id)
            try:
                self._process_observation(mint, price, observed_at)
            except Exception:
                self.stats["errors"] += 1
                log.exception("observation processing failed for %s", mint)

    def _process_observation(self, mint: str, price: Optional[float],
                             observed_at: Optional[datetime]) -> None:
        when = observed_at or naive(utcnow())
        # A token first seen via an observation still gets a launch state
        # if it is pre-graduation (its create defines that state).
        if not self.provider.has_state(mint):
            session = self.session_factory()
            try:
                token = session.query(Token).filter_by(mint=mint).first()
            finally:
                session.close()
            if token is not None and token.status not in GRADUATED_STATUSES:
                self.provider.seed_create(mint)
        self.provider.apply_observation(mint, price, when)
        self._state_dirty.add(mint)
        self.stats["observations_processed"] += 1
        self._manage_exits(mint, when)
        self._evaluate_observation_strategies(mint, when)

    def _evaluate_observation_strategies(self, mint: str, when: datetime,
                                         *, force: bool = False) -> None:
        for sid in OBSERVATION_STRATEGIES:
            key = (sid, mint)
            last = self._last_obs_eval.get(key)
            if (not force and last is not None
                    and (when - last).total_seconds() < self.obs_eval_interval):
                continue
            self._last_obs_eval[key] = when
            session = self.session_factory()
            try:
                ctx = self._build_context(session, mint, when)
                decision = self.strategies[sid].evaluate(ctx, session=session)
                self._handle_decision(decision, ctx)
            except Exception:
                self.stats["errors"] += 1
                log.exception("strategy %s evaluation failed for %s", sid, mint)
            finally:
                session.close()

    # ------------------------------------------------------------------
    # Wallet following (scheduled; no free activity feed — see docstring)
    # ------------------------------------------------------------------

    def _evaluate_wallet_following(self) -> None:
        session = self.session_factory()
        try:
            cutoff = naive(utcnow()) - timedelta(hours=1)
            recent = (session.query(Token).order_by(Token.id.desc())
                      .limit(50).all())
            mints = [t.mint for t in recent
                     if naive(t.detected_at) is None
                     or naive(t.detected_at) >= cutoff]
        finally:
            session.close()
        open_mints = {mint for (_, mint) in self.executor.positions}
        for mint in sorted(set(mints) | open_mints):
            try:
                session = self.session_factory()
                try:
                    extra = {"followed_wallet_activity":
                             self._wallet_activity(session, mint),
                             "wallet_stats": {}}
                    ctx = self._build_context(session, mint, utcnow(), extra=extra)
                    decision = self.strategies["wallet_following"].evaluate(
                        ctx, session=session)
                    self._handle_decision(decision, ctx)
                finally:
                    session.close()
            except Exception:
                self.stats["errors"] += 1
                log.exception("wallet_following evaluation failed for %s", mint)

    @staticmethod
    def _wallet_activity(session, mint: str) -> Optional[dict]:
        """Followed-wallet activity from stored events, if any exists.

        Stored token events are creates/migrations (the free data set has
        no per-trade stream), so this returns None in practice — the
        strategy then WAITs rather than following invented activity.
        """
        events = (session.query(TokenEvent)
                  .filter(TokenEvent.mint == mint).all())
        for event in events:
            payload = parse_payload(event.raw_payload)
            side = payload.get("side")
            wallet = payload.get("wallet") or payload.get("traderPublicKey")
            if side and wallet and str(event.event_type).upper() in ("BUY", "SELL", "TRADE"):
                return {"wallet": wallet, "side": str(side).upper(), "mint": mint}
        return None

    # ------------------------------------------------------------------
    # Decision routing: BUY -> risk + sizing + executor; EXIT -> sell;
    # REJECT -> journal. WAIT/HOLD need no action (row already persisted).
    # ------------------------------------------------------------------

    def _handle_decision(self, decision: Decision, ctx: StrategyContext) -> None:
        self.stats["decisions_handled"] += 1
        try:
            if decision.decision == BUY:
                self._route_buy(decision, ctx)
            elif decision.decision == EXIT:
                self._route_strategy_exit(decision)
            elif decision.decision == REJECT:
                self._journal_rejection(
                    decision.strategy_id, decision.mint, decision.reason,
                    known_at_entry={"confidence": decision.confidence,
                                    "decision_time": str(decision.timestamp)})
        except Exception:
            self.stats["errors"] += 1
            log.exception("decision routing failed for %s/%s",
                          decision.strategy_id, decision.mint)

    def _journal_rejection(self, strategy: str, mint: str, reason: str,
                           known_at_entry: Optional[dict] = None) -> None:
        session = self.session_factory()
        try:
            state = self.provider.get_state(mint)
            JournalWriter(session).record_rejection(
                strategy, mint, reason,
                known_at_entry=known_at_entry or {},
                simulated_price=state.spot_price if state is not None else None)
        finally:
            session.close()

    def _route_buy(self, decision: Decision, ctx: StrategyContext) -> None:
        strategy, mint = decision.strategy_id, decision.mint
        now = naive(decision.timestamp) or naive(utcnow())
        state = self.provider.get_state(mint, now)
        if state is None:
            self.stats["buys_rejected"] += 1
            self._journal_rejection(
                strategy, mint,
                "no reconstructable curve/pool state from stored data "
                "(create/migration not observed) — order not attempted",
                known_at_entry={"decision_reason": decision.reason})
            return

        session = self.session_factory()
        try:
            exit_liquidity = _estimated_exit_liquidity_sol(
                state, float(self.limits["max_position_size_sol"]))
            size = position_size(
                exit_liquidity, self.executor.balance(strategy),
                max_position_sol=float(self.limits["max_position_size_sol"]))
            open_positions = [p for (s, _), p in self.executor.positions.items()
                              if s == strategy]
            last_obs = self.provider.last_observation_at(mint)
            age = (max(0.0, (now - last_obs).total_seconds())
                   if last_obs is not None else None)
            account_pnl = (self.executor.balance(strategy)
                           - float(self.limits["initial_bankroll_sol"]))
            check = self.limits_engine.check_entry(
                session, strategy, mint, size, open_positions, now,
                market_data_age_seconds=age, account_pnl_sol=account_pnl)
            reasons = list(check.reasons)
            if size <= 0:
                reasons.append("position_size_zero: no exit liquidity or "
                               "bankroll available for sizing")
            if reasons:
                self.stats["buys_rejected"] += 1
                self._journal_rejection(
                    strategy, mint, "; ".join(reasons),
                    known_at_entry={"decision_reason": decision.reason,
                                    "size_sol": size,
                                    "exit_liquidity_sol": exit_liquidity})
                log.info("BUY blocked %s %s: %s", strategy, mint, reasons)
                return
        finally:
            session.close()

        order = Order(strategy=strategy, mint=mint, side="BUY",
                      decision_time=now, size_sol=size,
                      assumed_latency_ms=self.assumed_latency_ms)
        result = self.executor.execute(order)
        if result.status in ("FILLED", "PARTIAL") and result.position is not None:
            self.stats["buys_filled"] += 1
            self._journal_trade(result.position.db_trade_id,
                                entry_context={
                                    "strategy": strategy,
                                    "decision_reason": decision.reason,
                                    "confidence": decision.confidence,
                                    "variant": decision.variant,
                                    "size_sol": size,
                                    "avg_price": result.avg_price,
                                    "state_seed": self.provider.seed_source(mint),
                                    "simulated": True})
            log.info("paper BUY filled %s %s size=%.4f avg=%.3e (%s)",
                     strategy, mint, size, result.avg_price, result.status)
        else:
            self.stats["buys_rejected"] += 1
            self._journal_rejection(
                strategy, mint,
                f"paper fill {result.status}: {result.reason}",
                known_at_entry={"decision_reason": decision.reason,
                                "size_sol": size})

    def _route_strategy_exit(self, decision: Decision) -> None:
        """A strategy EXIT decision (e.g. followed wallet sold): sell the
        whole position that strategy holds in the mint, if any."""
        pos = self.executor.open_position(decision.strategy_id, decision.mint)
        if pos is None:
            return
        now = naive(decision.timestamp) or naive(utcnow())
        trade_id = pos.db_trade_id
        order = Order(strategy=pos.strategy, mint=pos.mint, side="SELL",
                      token_quantity=pos.quantity, decision_time=now,
                      assumed_latency_ms=self.assumed_latency_ms)
        result = self.executor.execute(order)
        if result.status in ("FILLED", "PARTIAL"):
            self.stats["exits_filled"] += 1
            if self.executor.open_position(pos.strategy, pos.mint) is None:
                self._journal_trade(trade_id, outcome_notes={
                    "exit_rule": "strategy_exit_decision",
                    "decision_reason": decision.reason})

    def _journal_trade(self, db_trade_id: Optional[int],
                       entry_context: Optional[dict] = None,
                       outcome_notes: Optional[dict] = None) -> None:
        if db_trade_id is None:
            return
        session = self.session_factory()
        try:
            trade = session.query(PaperTrade).filter_by(id=db_trade_id).first()
            if trade is not None:
                JournalWriter(session).record_trade(
                    trade, entry_context=entry_context,
                    outcome_notes=outcome_notes)
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Exit management on every new observation for open positions
    # ------------------------------------------------------------------

    def _manage_exits(self, mint: str, when: datetime,
                      extra_notes: Optional[dict] = None) -> None:
        positions = [p for (_, m), p in list(self.executor.positions.items())
                     if m == mint]
        if not positions:
            return
        state = self.provider.get_state(mint, when)
        if state is None:
            # No reconstructable state: a stop is not a guaranteed price
            # and we cannot price an exit honestly. Hold and say so in logs.
            log.info("exit check skipped for %s: no reconstructable state", mint)
            return
        price = state.spot_price
        for pos in positions:
            try:
                decision = self.exit_manager.evaluate(pos, price, when,
                                                      signals={})
                if decision.action == "NONE":
                    continue
                trade_id = pos.db_trade_id
                result = self.exit_manager.execute_exit(
                    self.executor, pos, decision, when,
                    assumed_latency_ms=self.assumed_latency_ms)
                if result is not None and result.status in ("FILLED", "PARTIAL"):
                    self.stats["exits_filled"] += 1
                    log.info("paper EXIT %s %s rule=%s status=%s",
                             pos.strategy, mint, decision.rule, result.status)
                    if self.executor.open_position(pos.strategy, mint) is None:
                        notes = {"exit_rule": decision.rule,
                                 "exit_reason": decision.reason}
                        if extra_notes:
                            notes.update(extra_notes)
                        self._journal_trade(trade_id, outcome_notes=notes)
                elif result is not None:
                    log.info("exit attempt for %s/%s did not fill: %s %s",
                             pos.strategy, mint, result.status, result.reason)
            except Exception:
                self.stats["errors"] += 1
                log.exception("exit management failed for %s/%s",
                              pos.strategy, mint)

    def _sweep_time_exits(self) -> None:
        """Scheduled exit pass for positions past the time-exit horizon.

        Price-driven exit evaluation happens on every fresh observation
        (``_process_observation`` -> ``_manage_exits``), but the 3h time
        exit must not depend on a fresh mark arriving: if a position's
        mint stops being observed, no observation ever lands and the
        position would be held forever. This sweep re-evaluates every
        position aged past the horizon against the best available
        reconstructed state (the same state the fill engine re-prices
        at landing time), and records the mark's staleness in the trade
        journal when the exit closes the position.
        """
        if not self.executor.positions:
            return
        now = naive(utcnow())
        horizon = timedelta(hours=self.exit_manager.time_exit_hours)
        stale_after = self.dexscreener_interval * 2
        for (strategy, mint), pos in list(self.executor.positions.items()):
            opened = naive(pos.opened_at)
            if opened is None or now - opened < horizon:
                continue
            last_obs = self.provider.last_observation_at(mint)
            mark_age = ((now - naive(last_obs)).total_seconds()
                        if last_obs is not None else None)
            notes = {
                "exit_trigger": "scheduled_time_exit_check",
                "mark_stale": mark_age is None or mark_age > stale_after,
                "last_observation_at": (naive(last_obs).isoformat()
                                        if last_obs is not None else None),
                "mark_age_seconds": mark_age,
            }
            try:
                self._manage_exits(mint, now, extra_notes=notes)
            except Exception:
                self.stats["errors"] += 1
                log.exception("scheduled exit sweep failed for %s/%s",
                              strategy, mint)

    # ------------------------------------------------------------------
    # Heartbeat, alerts, daily report, dashboard sync
    # ------------------------------------------------------------------

    async def _heartbeat_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            detail = (
                f"tokens={self.stats['tokens_processed']} "
                f"observations={self.stats['observations_processed']} "
                f"migrations={self.stats['migrations_processed']} "
                f"decisions={self.stats['decisions_handled']} "
                f"buys_filled={self.stats['buys_filled']} "
                f"buys_rejected={self.stats['buys_rejected']} "
                f"exits={self.stats['exits_filled']} "
                f"errors={self.stats['errors']} "
                f"open_positions={len(self.executor.positions)} "
                f"tracked_states={len(self.provider.tracked_mints())}")
            self.manager.heartbeat("paper_trader", "Running", detail)
            try:
                await asyncio.wait_for(stop_event.wait(),
                                       timeout=self.heartbeat_interval)
            except asyncio.TimeoutError:
                pass
        self.manager.heartbeat("paper_trader", "Stopped", "clean shutdown")

    def _check_alerts(self) -> None:
        try:
            active = alerts_module.check_alerts(
                self.session_factory, controls=self.controls,
                limits=self.limits)
        except Exception:
            log.exception("alert check failed")
            return
        active_keys = {a["key"] for a in active}
        for alert in active:
            if alert["key"] not in self._alerted_keys:
                log.warning("ALERT [%s] %s", alert["kind"], alert["detail"])
                self.audit.alert(f"[{alert['kind']}] {alert['detail']}")
                if alert["kind"] == "emergency_halt":
                    self.audit.halt_observed(alert["detail"])
        self._alerted_keys = active_keys

    def _publish_market_states(self) -> None:
        """Persist reconstructed states so the dashboard can price from
        them (open positions first, then any mint whose state changed).

        Without this, the executor's in-memory states are invisible to
        the read-only dashboard and position pricing renders blank.
        """
        mints = set(self._state_dirty)
        mints.update(mint for (_, mint) in self.executor.positions)
        if not mints:
            return
        self._state_dirty.clear()
        session = self.session_factory()
        try:
            now = utcnow()
            written = 0
            for mint in mints:
                exported = self.provider.export_state(mint)
                if exported is None:
                    continue
                session.add(MarketStateSnapshot(exported_at=now, **exported))
                written += 1
            if written:
                session.commit()
        except Exception:
            session.rollback()
            log.exception("market state publish failed")
        finally:
            session.close()

    def _flush_deployer_metrics(self) -> None:
        """Compute + store deployer metrics for creators seen recently.

        The Phase 3 analyzer is DB-only, but nothing invoked it in the
        live loop, so deployer_metrics stayed empty and the Deployer
        Intelligence page (and scanner deployer scores) rendered blank.
        """
        if not self._creators_dirty:
            return
        creators, self._creators_dirty = self._creators_dirty, set()
        from intelligence.deployer_analyzer import compute_and_store
        session = self.session_factory()
        try:
            for wallet in creators:
                try:
                    compute_and_store(session, wallet)
                except Exception:
                    session.rollback()
                    log.exception("deployer metrics failed for %s", wallet)
        finally:
            session.close()

    def _seed_experiment_configs(self) -> None:
        """Record the running strategy configurations in experiment_configs
        (once) so the Experiment Lab reflects what is actually running."""
        session = self.session_factory()
        try:
            if session.query(ExperimentConfig).count():
                return
            cfg = load_strategies() or {}
            for s in cfg.get("strategies", []):
                sid = s.get("id")
                if not sid:
                    continue
                session.add(ExperimentConfig(
                    name=f"Baseline — {s.get('name') or sid}",
                    strategy=sid, version="1",
                    approved=1,
                    parameters_json=json.dumps(s.get("thresholds", {})),
                ))
            session.commit()
            log.info("seeded baseline experiment configs from strategies.yaml")
        except Exception:
            session.rollback()
            log.exception("experiment config seeding failed")
        finally:
            session.close()

    def _ensure_daily_report(self, day: Optional[date] = None) -> Optional[pathlib.Path]:
        """Generate today's SIMULATED daily report if it is missing."""
        day = day or datetime.now(timezone.utc).date()
        path = self.export_dir / f"daily-{day.isoformat()}.md"
        if path.exists():
            return path
        session = self.session_factory()
        try:
            written = generate_daily_report(session, day, STRATEGY_IDS,
                                            out_dir=self.export_dir)
            log.info("daily report generated: %s", written)
            self.audit.event("daily_report", f"generated {written.name}")
            return written
        except Exception:
            log.exception("daily report generation failed")
            return None
        finally:
            session.close()

    async def _sync_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(),
                                       timeout=self.sync_interval)
            except asyncio.TimeoutError:
                pass
            if stop_event.is_set():
                break
            await self._push_snapshot()

    async def _push_snapshot(self) -> bool:
        configured = bool(os.environ.get("DASHBOARD_WORKER_URL")
                          and os.environ.get("DASHBOARD_SYNC_TOKEN"))
        def _do() -> bool:
            from dashboard.sync import build_snapshot, push_snapshot
            session = self.session_factory()
            try:
                snapshot = build_snapshot(db=session)
            finally:
                session.close()
            return push_snapshot(snapshot)
        try:
            ok = await asyncio.to_thread(_do)
        except Exception:
            ok = False
            log.exception("dashboard snapshot push raised")
        if ok:
            self.stats["sync_pushes_ok"] += 1
        else:
            self.stats["sync_pushes_failed"] += 1
        self.audit.sync_push(ok, "configured" if configured
                             else "not configured (env unset) — skipped")
        return ok


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def _load_dotenv(path: pathlib.Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, never overrides real env,
    never logs values."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None,
                        help="SQLite path (default: PUMPFUN_DB_PATH env or config)")
    parser.add_argument("--duration", type=float, default=None,
                        help="Seconds to run before a clean stop (default: until signal)")
    parser.add_argument("--solana-only", action="store_true",
                        help="Skip PumpPortal; run only the Solana RPC WS fallback")
    parser.add_argument("--no-dexscreener", action="store_true",
                        help="Disable the DexScreener market-observation poller")
    parser.add_argument("--no-ingestion", action="store_true",
                        help="Do not start ingestion (watchlist/strategies only)")
    parser.add_argument("--dexscreener-interval", type=float, default=60.0)
    parser.add_argument("--pumpswap-interval", type=float, default=120.0)
    parser.add_argument("--sync-interval", type=float, default=300.0)
    parser.add_argument("--heartbeat-interval", type=float, default=15.0)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _load_dotenv(PROJECT_ROOT / ".env")

    trader = PaperTrader(
        db_path=args.db_path,
        enable_ingestion=not args.no_ingestion,
        enable_dexscreener=not args.no_dexscreener,
        solana_only=args.solana_only,
        dexscreener_interval=args.dexscreener_interval,
        pumpswap_interval=args.pumpswap_interval,
        sync_interval=args.sync_interval,
        heartbeat_interval=args.heartbeat_interval,
    )
    try:
        stats = asyncio.run(trader.run(duration=args.duration))
    except KeyboardInterrupt:
        return 0
    print(f"paper trader stopped; stats={stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
