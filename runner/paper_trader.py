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
from execution.paper_executor import (
    LEGACY_VARIANT, VARIANT_STRATEGIES, PaperExecutor, PositionState,
)
from ingestion.curve_stream import CurveStream
from ingestion.historical_collector import HistoricalCollector
from ingestion.provider_manager import (
    ProviderManager, backoff_delay, build_session_factory, env_proxy_url,
)
from ingestion.pumpfun_listener import PumpFunListener
from ingestion.pumpswap_listener import PumpSwapListener
from intelligence.common import naive, parse_payload
from monitoring import alerts as alerts_module
from monitoring.audit_log import AuditLogger
from risk.emergency_controls import EmergencyControls
from risk.exit_manager import (
    EXIT_SIGNAL_NOTES, EXIT_SIGNAL_STATUS, ExitManager, exit_params_from_limits,
)
from risk.portfolio_limits import PortfolioLimits, load_limits
from risk.position_sizing import position_size
from scoring.feature_engine import build_features
from scoring.launch_score import launch_score
from strategies.availability import strategy_availability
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

# Phase 7 (F-34): a position's mark is STALE for exit purposes when its
# mint's reconstructed state has absorbed no real observation for this
# long (or ever). Matches the 120 s entry staleness threshold in
# risk/portfolio_limits.py. Staleness never blocks an exit: it is
# recorded on the paper_positions row (exit_stale*) and in the trade
# journal, and the time exit still fires on the stale state.
EXIT_STALE_THRESHOLD_SECONDS = 120.0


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
        enable_curve_stream: bool = True,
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
        self.enable_curve_stream = enable_curve_stream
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
        # F-15: exit parameters come from config/risk_limits.yaml (the
        # single source of truth), translated by exit_params_from_limits;
        # ExitManager's constants are only fallbacks for absent keys.
        self.exit_manager = ExitManager(**exit_params_from_limits(self.limits))
        # F-09: signal-driven exits have NO live data source (see
        # risk/exit_manager.py). They are reported as DATA UNAVAILABLE
        # in the published status and are never fabricated for the
        # exit manager (the runner passes signals={} — i.e. none).
        self.exit_signal_status = dict(EXIT_SIGNAL_STATUS)
        self.exit_stale_threshold_seconds = EXIT_STALE_THRESHOLD_SECONDS
        # F-34: portfolio keys whose positions are currently flagged
        # exit-stale (mirrors the persisted paper_positions.exit_stale).
        self._exit_stale: dict[tuple[str, str], dict] = {}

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
        # Data-pipeline programme: real-time bonding-curve stream
        # (ingestion/curve_stream.py). _curve_keys maps mint ->
        # (bonding_curve_account, first_registered_at, is_mayhem_mode);
        # keys arrive in PumpPortal create payloads (90% of stored
        # creates carry one). The mayhem flag selects the stream's
        # plausibility envelope for the mint (mayhem curves can
        # legitimately drain virtual SOL toward zero).
        self._curve_stream: Optional[CurveStream] = None
        self._curve_keys: dict[str, tuple[str, datetime, bool]] = {}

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
        # Phase 4: data-availability probe snapshot (strategies/
        # availability.py), refreshed at most every 60 s and injected
        # into strategy contexts as extra["data_availability"].
        self._data_availability: dict = {}
        self._last_availability_mono = 0.0
        self._last_alerts_check = 0.0
        self._last_wallet_eval = 0.0
        self._last_report_check = 0.0
        self._last_exit_sweep = 0.0
        self.stats = {
            "tokens_processed": 0, "observations_processed": 0,
            "curve_updates_processed": 0,
            "migrations_processed": 0, "decisions_handled": 0,
            "buys_filled": 0, "buys_rejected": 0, "exits_filled": 0,
            "errors": 0, "sync_pushes_ok": 0, "sync_pushes_failed": 0,
            "task_restarts": 0, "db_write_failures": 0,
        }

    def status_snapshot(self) -> dict:
        """Truthful runner/execution status, published with the
        dashboard snapshot (Phase 7: F-09, F-19, F-32, F-34, F-63).

        * exit_signals: every signal-driven exit is DATA UNAVAILABLE
          live — no sell/trade events are stored, so dev_selling /
          insider_selling have no data source, and liquidity_
          deterioration has no per-mint liquidity trajectory either.
          The exit manager is never fed a fabricated signal.
        * execution: the fill failure model reads OFF when
          failure_rate == 0 and landing repricing reads NO-OP when the
          provider supplies no intervening trades — driven by the
          actual config/capability, not hard-coded claims.
        * portfolios: per-(strategy, variant) balances and open counts
          (F-63 independent portfolios).
        """
        portfolios: dict[str, dict] = {}
        for key in self.executor.portfolio_keys():
            portfolios[key] = {
                "balance_sol": self.executor.balance(key),
                "open_positions": len(self.executor.positions_for(key)),
            }
        return {
            "paper_only": True,
            "exit_signals": {
                name: {"status": status,
                       "note": EXIT_SIGNAL_NOTES[name]}
                for name, status in self.exit_signal_status.items()
            },
            "execution": self.executor.execution_status(),
            "exit_manager": {
                "variant": self.exit_manager.variant,
                "stop_loss_pct": self.exit_manager.stop_loss_pct,
                "take_profit_pct": self.exit_manager.take_profit_pct,
                "trailing_stop_pct": self.exit_manager.trailing_stop_pct,
                "time_exit_hours": self.exit_manager.time_exit_hours,
                "config_source": ("config/risk_limits.yaml via "
                                  "exit_params_from_limits (F-15)"),
                # Dynamic-exit parameters (DYNAMIC_EXIT_DESIGN.md §3):
                # present only when the dynamic variant is active.
                **({"dynamic": {
                    "arm_pct": self.exit_manager.arm_pct,
                    "trail_giveback_points":
                        self.exit_manager.trail_giveback_points,
                    "breakeven_lock_pct": self.exit_manager.breakeven_lock_pct,
                    "tp_ladder": [[ceiling, gain] for ceiling, gain
                                  in self.exit_manager.tp_ladder],
                    "harvest_fraction": self.exit_manager.harvest_fraction,
                    "spike_min_gain_pct": self.exit_manager.spike_min_gain_pct,
                    "spike_collapse_dd_pct":
                        self.exit_manager.spike_collapse_dd_pct,
                    "spike_window_seconds":
                        self.exit_manager.spike_window_seconds,
                    "stagnation_minutes": self.exit_manager.stagnation_minutes,
                    "stagnation_max_gain_pct":
                        self.exit_manager.stagnation_max_gain_pct,
                    "max_hold_hours": self.exit_manager.max_hold_hours,
                }} if self.exit_manager.variant == "dynamic" else {}),
            },
            "portfolios": portfolios,
            "curve_stream": (
                self._curve_stream.stats_snapshot()
                if self._curve_stream is not None
                else {"enabled": False}),
            "exit_stale_positions": [
                {"portfolio": key, "mint": mint, **info}
                for (key, mint), info in sorted(self._exit_stale.items())
            ],
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def stop(self) -> None:
        self.stop_event.set()

    def _spawn_supervised(self, name: str, factory: Callable) -> asyncio.Task:
        """Run ``factory()`` under supervision (F-29).

        If the coroutine raises (other than CancelledError) or returns
        while the stop event is unset, log it, count a restart in
        ``stats["task_restarts"]`` and restart it after an interruptible
        exponential backoff. When stop is set (or the task is cancelled),
        exit promptly and cleanly without restarting.
        """
        async def _runner() -> None:
            attempt = 0
            while not self.stop_event.is_set():
                try:
                    await factory()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception(
                        "supervised task %s failed; will restart", name)
                else:
                    if self.stop_event.is_set():
                        break
                    log.warning(
                        "supervised task %s exited unexpectedly; will restart",
                        name)
                if self.stop_event.is_set():
                    break
                self.stats["task_restarts"] += 1
                delay = backoff_delay(attempt, cap=30.0)
                attempt += 1
                try:
                    await asyncio.wait_for(
                        self.stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass

        return asyncio.create_task(_runner())

    @staticmethod
    def _log_factory_task_exception(task: asyncio.Task) -> None:
        """Done-callback for tasks from a custom ingestion_factory: those
        are NOT supervised/restarted, but their deaths must not be silent."""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("ingestion factory task failed: %s: %s",
                      type(exc).__name__, exc,
                      exc_info=(type(exc), exc, exc.__traceback__))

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
        if env_proxy_url() is None:
            log.warning(
                "no proxy is configured in the process environment: this "
                "VM's direct egress is blocked and provider connections "
                "will fail until http_proxy/https_proxy reach the process "
                "(e.g. via the systemd EnvironmentFile)")

        tasks: list[asyncio.Task] = []
        if self.enable_ingestion:
            ingestion_tasks = await self._start_ingestion(self.stop_event)
            if self.ingestion_factory is not None:
                # Factory-provided tasks are not supervised (tests own
                # them), but a silent death must at least be logged.
                for _t in ingestion_tasks:
                    _t.add_done_callback(self._log_factory_task_exception)
            tasks.extend(ingestion_tasks)
        tasks.append(self._spawn_supervised(
            "heartbeat_loop", lambda: self._heartbeat_loop(self.stop_event)))
        tasks.append(self._spawn_supervised(
            "supervise_loop", lambda: self._supervise_loop(self.stop_event)))
        tasks.append(self._spawn_supervised(
            "sync_loop", lambda: self._sync_loop(self.stop_event)))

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
            tasks.append(self._spawn_supervised(
                "solana_run_with_reconnect",
                lambda: self.manager.run_with_reconnect(
                    "solana_public_rpc",
                    lambda: pumpfun.run_solana_fallback(stop_event),
                    stop_event, max_backoff=60.0)))
        else:
            tasks.append(self._spawn_supervised(
                "pumpfun_listener", lambda: pumpfun.run(stop_event)))
        # Periodic Solana RPC probe: the WS fallback only runs while
        # PumpPortal is down, so without this the provider's health row
        # would never recover from a single transient fallback failure.
        tasks.append(self._spawn_supervised(
            "solana_probe_loop",
            lambda: self.manager.solana_probe_loop(stop_event)))
        tasks.append(self._spawn_supervised(
            "pumpswap_listener", lambda: pumpswap.run(stop_event)))
        if self.enable_dexscreener:
            collector = HistoricalCollector(
                self.manager, self.session_factory,
                poll_interval_seconds=self.dexscreener_interval)
            tasks.append(self._spawn_supervised(
                "historical_collector", lambda: collector.run(stop_event)))
        if self.enable_curve_stream:
            # Real-time bonding-curve state (data-pipeline programme):
            # accountSubscribe over tracked curve accounts replaces
            # the DexScreener poll as the primary state source for
            # subscribed mints; the poller remains as fallback.
            stream = CurveStream(
                self.manager, self.session_factory,
                on_update=self._on_curve_update,
                desired_provider=self._curve_desired,
                mayhem_provider=self._curve_mayhem)
            self._curve_stream = stream
            tasks.append(self._spawn_supervised(
                "curve_stream", lambda: stream.run(stop_event)))
        # On-chain enrichment: writes the authority/holder snapshots the
        # auditor reads (without it every audit check stays UNKNOWN).
        from ingestion.enrichment_collector import EnrichmentCollector
        enrichment = EnrichmentCollector(self.manager, self.session_factory)
        tasks.append(self._spawn_supervised(
            "enrichment_collector", lambda: enrichment.run(stop_event)))
        # Ingestion heartbeat (component "ingestion"), reusing Phase 2's loop.
        from ingestion.run_listener import heartbeat_loop
        tasks.append(self._spawn_supervised(
            "ingestion_heartbeat_loop",
            lambda: heartbeat_loop(self.manager, stop_event, pumpfun)))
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
        positions opened before a restart keep being exit-managed, and
        rebuild every portfolio's bankroll ledger from recorded fills
        (F-10: PaperExecutor.rebuild_ledger — balances after a restart
        equal pre-restart balances; see that method for the exact
        reconstruction and its one documented gap).

        Phase 7 restore rules:
        * Variant (F-63): each position is attributed by
          PaperExecutor.attribute_variant (recorded order/position/trade
          variant, else the trade journal's entry-context variant);
          anything unattributable goes to the documented legacy
          portfolio ``<strategy>:legacy`` (variant strategies only).
          Positions are keyed by (portfolio_key, mint), so the 5 open
          live positions stay open, attributable and exitable.
        * Exit bookkeeping (F-35): peak_price / sold_half_at_2x /
          cost_basis_sol are read back from the persisted
          paper_positions columns. Rows written before Phase 7 have
          NULLs there; for those the documented approximation applies —
          peak = entry price, sold_half = False, basis =
          entry_price x quantity (entry network costs are not in the
          old rows) — and no values are invented beyond that rule.
          Dynamic exits (DYNAMIC_EXIT_DESIGN.md §3) likewise read back
          peak_at / dynamic_harvested: peak_at NULL -> opened_at when
          the peak is at/below entry, else the restore time;
          dynamic_harvested NULL -> False.
        * Realized accumulators (F-07): for a position that already
          sold a partial leg, realized proceeds are recomputed from
          its recorded sell fills and its original basis is remaining
          basis + the basis share those legs removed (derived from
          quantities and the average entry price).

        The provider's USD baseline is re-anchored at the mint's latest
        stored observation: the reconstructed state rescales by the
        RATIO between consecutive observations, so without an anchor the
        first post-restart observation would become the baseline and the
        entire entry->now price move would be invisible — marks would
        sit at entry level forever despite fresh observations flowing.
        """
        # F-10/F-63: rebuild ledgers (and backfill variant columns from
        # the journal) BEFORE restoring positions, so attribution below
        # sees the completed variant data.
        try:
            summary = self.executor.rebuild_ledger()
            log.info("ledger rebuilt from %d fills across portfolios %s",
                     summary["fills_replayed"],
                     sorted(summary["portfolios"]))
        except Exception:
            log.exception("ledger rebuild failed; balances start at "
                          "bankroll until the next restart")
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
                # F-63 attribution (recorded data only; legacy fallback).
                variant = PaperExecutor.attribute_variant(
                    session, row.strategy, row.mint,
                    trade_id=trade.id if trade else None, position_row=row)
                if variant is None and row.strategy in VARIANT_STRATEGIES:
                    variant = LEGACY_VARIANT
                # F-35: persisted bookkeeping, with the documented NULL
                # approximation for pre-Phase-7 rows.
                quantity = row.quantity or 0.0
                entry_price = row.entry_price or 0.0
                cost_basis = (row.cost_basis_sol if row.cost_basis_sol is not None
                              else entry_price * quantity)
                peak_price = (row.peak_price if row.peak_price is not None
                              else entry_price)
                sold_half = bool(row.sold_half_at_2x) \
                    if row.sold_half_at_2x is not None else False
                # Dynamic exits (DYNAMIC_EXIT_DESIGN.md §3): peak_at /
                # dynamic_harvested read back with the documented
                # fallbacks — peak_at NULL -> opened_at if the peak is
                # at/below entry else the restore time (the first
                # evaluation that sees the peak); dynamic_harvested
                # NULL -> False.
                restored_peak_at = getattr(row, "peak_at", None)
                if restored_peak_at is not None:
                    peak_at = naive(restored_peak_at)
                elif peak_price <= entry_price:
                    peak_at = naive(row.opened_at)
                else:
                    peak_at = naive(utcnow())
                harvested = bool(row.dynamic_harvested) \
                    if getattr(row, "dynamic_harvested", None) is not None else False
                # F-07: realized legs of an already-partially-sold lot.
                lot = self.executor.lot_realized(
                    row.strategy, row.mint, row.opened_at, variant=variant)
                sold_qty = lot["sold_quantity"]
                original_qty = quantity + sold_qty
                realized_basis = 0.0
                if sold_qty > 0 and original_qty > 0:
                    # Original basis per token from the average entry
                    # price; network cost sits in the remaining basis.
                    realized_basis = (entry_price * sold_qty
                                      + (cost_basis - entry_price * quantity
                                         if row.cost_basis_sol is not None else 0.0)
                                      * (sold_qty / original_qty))
                pos = PositionState(
                    strategy=row.strategy, mint=row.mint,
                    quantity=quantity,
                    entry_price=entry_price,
                    cost_basis_sol=cost_basis,
                    opened_at=naive(row.opened_at) or naive(utcnow()),
                    venue=venue, peak_price=peak_price,
                    sold_half_at_2x=sold_half,
                    peak_at=peak_at,
                    harvested=harvested,
                    db_position_id=row.id,
                    db_trade_id=trade.id if trade else None,
                    variant=variant,
                    realized_proceeds_sol=lot["realized_proceeds_sol"],
                    realized_basis_sol=realized_basis,
                    original_cost_basis_sol=cost_basis + realized_basis)
                self.executor.positions[(pos.portfolio_key, row.mint)] = pos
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
                # Data-pipeline programme: a restored position's mint
                # rejoins the real-time curve stream immediately — its
                # bonding-curve key is in the stored CREATE payload.
                create_event = (session.query(TokenEvent)
                                .filter(TokenEvent.mint == row.mint,
                                        TokenEvent.event_type == "CREATE")
                                .order_by(TokenEvent.id).first())
                if create_event is not None:
                    payload = parse_payload(create_event.raw_payload) or {}
                    self._register_curve_key(
                        row.mint, payload.get("bondingCurveKey"),
                        mayhem=bool(payload.get("is_mayhem_mode")))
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
            self._register_curve_key(
                mint, payload.get("bondingCurveKey"),
                mayhem=bool(payload.get("is_mayhem_mode")))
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

    def _current_data_availability(self) -> dict:
        """Phase 4: cached data-availability snapshot (60 s TTL). On a
        probe failure the previous snapshot is kept; the initial value
        {} means 'unknown', which strategies treat as evaluate-normally
        — a probe outage must not silence strategies."""
        import time as _time
        now = _time.monotonic()
        if self._data_availability and now - self._last_availability_mono < 60.0:
            return self._data_availability
        session = self.session_factory()
        try:
            self._data_availability = strategy_availability(session)
            self._last_availability_mono = now
        except Exception:
            log.exception("data availability probe failed; keeping "
                          "previous snapshot")
        finally:
            session.close()
        return self._data_availability

    def _build_context(self, session, mint: str, decision_time: datetime,
                       *, extra: Optional[dict] = None) -> StrategyContext:
        extra = {**(extra or {}),
                 "data_availability": self._current_data_availability()}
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
        # Phase 4 integration fix (F-12, partial): Phase 3 added
        # DexScreener buy/sell TRANSACTION COUNTS (trailing-1h window
        # aggregates from the pair payload) to market_observations.
        # Surface them as the activity / imbalance series momentum
        # consumes. These are provider-reported aggregate counts — NOT
        # unique buyers, which no free provider reports; the
        # unique-buyer series remains unbuildable (see
        # strategies/availability.py).
        txn_pairs = [(o.txns_h1_buys, o.txns_h1_sells) for o in obs
                     if o.txns_h1_buys is not None
                     and o.txns_h1_sells is not None]
        if len(txn_pairs) >= 2:
            features["tx_count_series"] = [b + s for b, s in txn_pairs]
            features["buy_sell_imbalance_series"] = [
                round((b - s) / (b + s), 4) if (b + s) else 0.0
                for b, s in txn_pairs]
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

    # ------------------------------------------------------------------
    # Real-time curve stream (data-pipeline programme)
    # ------------------------------------------------------------------

    def _register_curve_key(self, mint: str,
                            bonding_curve_key: Optional[str],
                            mayhem: bool = False) -> None:
        """Record a mint's bonding-curve account for the stream.

        Keys come from create payloads (PumpPortal carries
        ``bondingCurveKey``; the Solana-fallback path generally does
        not — those mints keep DexScreener coverage). First
        registration wins: the account never changes for a mint.
        """
        if not mint or not bonding_curve_key:
            return
        if mint not in self._curve_keys:
            self._curve_keys[mint] = (
                bonding_curve_key, naive(utcnow()), bool(mayhem))

    def _curve_mayhem(self) -> dict:
        """{mint: is_mayhem_mode} for the stream's plausibility gate."""
        return {mint: entry[2] for mint, entry in self._curve_keys.items()}

    def _curve_desired(self) -> dict:
        """The stream's desired subscription set, priority-ordered
        (Phase 3 order applied to subscriptions): open positions
        first (exit pricing), then sniper-pending fresh launches,
        then other registered mints newest-first. The stream applies
        its own cap. Stale registrations (not a position, not
        pending, older than 2 h) are pruned here.
        """
        now = naive(utcnow())
        open_mints = {mint for (_, mint) in self.executor.positions}
        desired: dict[str, str] = {}
        for mint in sorted(open_mints):
            entry = self._curve_keys.get(mint)
            if entry is not None:
                desired[mint] = entry[0]
        pending = sorted(
            self._sniper_pending.items(),
            key=lambda kv: kv[1], reverse=True)
        for mint, _created in pending:
            entry = self._curve_keys.get(mint)
            if entry is not None and mint not in desired:
                desired[mint] = entry[0]
        others = sorted(
            self._curve_keys.items(),
            key=lambda kv: kv[1][1], reverse=True)
        for mint, (account, _seen, _mayhem) in others:
            if mint not in desired:
                desired[mint] = account
        # Prune: registrations with no live reason to exist age out.
        cutoff = now - timedelta(hours=2)
        for mint in list(self._curve_keys):
            if mint in open_mints or mint in self._sniper_pending:
                continue
            if self._curve_keys[mint][1] < cutoff:
                del self._curve_keys[mint]
        return desired

    def _on_curve_update(self, mint: str, state, slot,
                         received_at: datetime, complete: bool) -> None:
        """One applied curve-stream update: install the exact chain
        state, then run the same downstream path as a fresh
        observation — exit management immediately (unthrottled),
        observation strategies under their existing throttle. The
        update row itself is persisted by the stream (provenance).
        """
        when = naive(received_at) or naive(utcnow())
        try:
            if not self.provider.apply_chain_state(mint, state, when):
                return
            self._state_dirty.add(mint)
            self.stats["curve_updates_processed"] += 1
            if complete:
                # The curve reports graduation: convert the tracked
                # state to a pool (the PumpPortal migration event
                # drives the same conversion through its own path).
                self.provider.seed_graduated(mint)
            self._manage_exits(mint, when)
            self._evaluate_observation_strategies(mint, when)
        except Exception:
            self.stats["errors"] += 1
            log.exception("curve update handling failed for %s", mint)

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
                             "wallet_stats": {},
                             "data_availability":
                                 self._current_data_availability()}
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
        # F-63: the decision's variant threads through sizing, limits
        # and the order, so each variant portfolio gets its own
        # bankroll, ledger, position key and 5-position cap.
        variant = decision.variant
        pkey = f"{strategy}:{variant}" if variant else strategy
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
                exit_liquidity, self.executor.balance(pkey),
                max_position_sol=float(self.limits["max_position_size_sol"]))
            open_positions = self.executor.positions_for(pkey)
            last_obs = self.provider.last_observation_at(mint)
            age = (max(0.0, (now - last_obs).total_seconds())
                   if last_obs is not None else None)
            account_pnl = (self.executor.balance(pkey)
                           - float(self.limits["initial_bankroll_sol"]))
            check = self.limits_engine.check_entry(
                session, strategy, mint, size, open_positions, now,
                market_data_age_seconds=age, account_pnl_sol=account_pnl,
                variant=variant)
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
                      decision_time=now, size_sol=size, variant=variant,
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
                      variant=pos.variant,
                      assumed_latency_ms=self.assumed_latency_ms)
        result = self.executor.execute(order)
        if result.status in ("FILLED", "PARTIAL"):
            self.stats["exits_filled"] += 1
            if self.executor.open_position(pos.portfolio_key, pos.mint) is None:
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

    # ---- exit staleness: a recorded, queryable fact (F-34) ---------------

    def _flag_exit_stale(self, pos: PositionState, when: datetime,
                         mark_age: Optional[float]) -> None:
        """Record that this position's exit mark is stale/missing:
        persisted on its paper_positions row (exit_stale=1,
        exit_stale_at, exit_stale_age_seconds) and mirrored in the
        published status snapshot — not just a log line."""
        info = {"mark_age_seconds": mark_age,
                "flagged_at": naive(when).isoformat() if when else None}
        self._exit_stale[(pos.portfolio_key, pos.mint)] = info
        if not pos.db_position_id:
            return
        session = self.session_factory()
        try:
            row = session.get(PaperPosition, pos.db_position_id)
            if row is not None:
                row.exit_stale = 1
                row.exit_stale_at = when
                row.exit_stale_age_seconds = mark_age
                session.commit()
        except Exception:
            session.rollback()
            log.exception("exit-stale flag persist failed for %s/%s",
                          pos.portfolio_key, pos.mint)
        finally:
            session.close()

    def _clear_exit_stale(self, pos: PositionState) -> None:
        key = (pos.portfolio_key, pos.mint)
        if key not in self._exit_stale:
            return
        del self._exit_stale[key]
        if not pos.db_position_id:
            return
        session = self.session_factory()
        try:
            row = session.get(PaperPosition, pos.db_position_id)
            if row is not None and row.exit_stale:
                row.exit_stale = 0
                session.commit()
        except Exception:
            session.rollback()
            log.exception("exit-stale clear failed for %s/%s",
                          pos.portfolio_key, pos.mint)
        finally:
            session.close()

    def _manage_exits(self, mint: str, when: datetime,
                      extra_notes: Optional[dict] = None) -> None:
        positions = [p for (_, m), p in list(self.executor.positions.items())
                     if m == mint]
        if not positions:
            return
        state = self.provider.get_state(mint, when)
        if state is None:
            # No reconstructable state: a stop is not a guaranteed price
            # and we cannot price an exit honestly. Hold — but F-34:
            # the position is visibly flagged stale (persisted +
            # snapshot), never silently skipped.
            log.info("exit check skipped for %s: no reconstructable state", mint)
            for pos in positions:
                self._flag_exit_stale(pos, when, mark_age=None)
            return
        last_obs = self.provider.last_observation_at(mint)
        mark_age = ((naive(when) - naive(last_obs)).total_seconds()
                    if last_obs is not None else None)
        mark_stale = mark_age is None or mark_age > self.exit_stale_threshold_seconds
        for pos in positions:
            try:
                if mark_stale:
                    self._flag_exit_stale(pos, when, mark_age)
                else:
                    self._clear_exit_stale(pos)
                # F-33: triggers are computed on the ESTIMATED EXIT
                # PRICE per token (full-position exit through the
                # simulator: own-size impact + exit fees), not on spot.
                # The mark/spot price is recorded alongside for reporting.
                valuation = self.executor.valuation(pos, state)
                exit_price = valuation["estimated_exit_price"]
                mark_price = valuation["mark_price"]
                peak_before = pos.peak_price
                peak_at_before = getattr(pos, "peak_at", None)
                # F-09: signals={} — no signal is fabricated. All three
                # signal exits are DATA UNAVAILABLE live (no sell/trade
                # events are stored) and are reported as such in
                # status_snapshot(); the exit manager's signal branches
                # stay unreachable until an honest source exists.
                decision = self.exit_manager.evaluate(pos, exit_price, when,
                                                      signals={})
                if pos.peak_price != peak_before \
                        or getattr(pos, "peak_at", None) != peak_at_before:
                    # F-35: persist the new peak (and its timestamp,
                    # for the dynamic rules) whenever either moves.
                    self.executor.sync_position_bookkeeping(pos)
                if decision.action == "NONE":
                    continue
                trade_id = pos.db_trade_id
                result = self.exit_manager.execute_exit(
                    self.executor, pos, decision, when,
                    assumed_latency_ms=self.assumed_latency_ms)
                if result is not None and result.status in ("FILLED", "PARTIAL"):
                    self.stats["exits_filled"] += 1
                    # F-08: confirm step — only a filled partial exit
                    # sets sold_half_at_2x / harvested (and persists
                    # the changed flag, F-35).
                    self.executor.confirm_partial_exit(pos, decision, result)
                    log.info("paper EXIT %s %s rule=%s status=%s",
                             pos.portfolio_key, mint, decision.rule, result.status)
                    if self.executor.open_position(pos.portfolio_key, mint) is None:
                        self._clear_exit_stale(pos)
                        notes = {"exit_rule": decision.rule,
                                 "exit_reason": decision.reason,
                                 "mark_price": mark_price,
                                 "estimated_exit_price": exit_price,
                                 "mark_stale": mark_stale,
                                 "mark_age_seconds": mark_age}
                        if extra_notes:
                            notes.update(extra_notes)
                        self._journal_trade(trade_id, outcome_notes=notes)
                elif result is not None:
                    log.info("exit attempt for %s/%s did not fill: %s %s",
                             pos.portfolio_key, mint, result.status, result.reason)
            except Exception:
                self.stats["errors"] += 1
                log.exception("exit management failed for %s/%s",
                              pos.portfolio_key, mint)

    def _sweep_time_exits(self) -> None:
        """Scheduled exit pass over ALL open positions (F-34).

        Price-driven exit evaluation also happens on every fresh
        observation (``_process_observation`` -> ``_manage_exits``), but
        exits must not depend on a fresh mark arriving: if a position's
        mint stops being observed, no observation ever lands. This
        sweep therefore re-evaluates every open position on the normal
        sweep cadence REGARDLESS OF AGE (the old sweep skipped
        positions younger than the 3h time-exit horizon entirely, so a
        young position whose mint stopped being observed got no
        SL/TP/trailing checks at all). Positions whose mark is missing
        or stale beyond EXIT_STALE_THRESHOLD_SECONDS are flagged as a
        recorded fact (paper_positions.exit_stale + status snapshot),
        and evaluation still runs on the best available state — in
        particular the time exit fires on stale data, with the
        staleness recorded in the trade journal, so a position is
        never silently un-exitable.

        Interaction with fresh observations: open-position mints keep
        round-3 priority in the DexScreener scheduler
        (HistoricalCollector.priority_mints reads OPEN paper_positions
        rows every cycle), so staleness should be rare; when it does
        happen the flag above is the visible record, and the flag
        clears on the first evaluation with a fresh mark.
        """
        if not self.executor.positions:
            return
        now = naive(utcnow())
        mints = sorted({mint for (_, mint) in self.executor.positions})
        for mint in mints:
            last_obs = self.provider.last_observation_at(mint)
            mark_age = ((now - naive(last_obs)).total_seconds()
                        if last_obs is not None else None)
            notes = {
                "exit_trigger": "scheduled_time_exit_check",
                "mark_stale": mark_age is None
                              or mark_age > self.exit_stale_threshold_seconds,
                "last_observation_at": (naive(last_obs).isoformat()
                                        if last_obs is not None else None),
                "mark_age_seconds": mark_age,
            }
            try:
                self._manage_exits(mint, now, extra_notes=notes)
            except Exception:
                self.stats["errors"] += 1
                log.exception("scheduled exit sweep failed for %s", mint)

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
                f"tracked_states={len(self.provider.tracked_mints())} "
                f"task_restarts={self.stats['task_restarts']} "
                f"db_write_failures={self.stats['db_write_failures']} "
                f"sniper_pending={len(self._sniper_pending)}")
            try:
                _hb_result = self.manager.heartbeat(
                    "paper_trader", "Running", detail)
                if _hb_result is False:
                    self.stats["db_write_failures"] += 1
                    log.error("heartbeat DB write failed: manager.heartbeat "
                              "returned False")
            except Exception:
                self.stats["db_write_failures"] += 1
                log.exception("heartbeat DB write failed")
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
            # Phase 7: truthful runner status rides along with the
            # published snapshot (F-09 DATA UNAVAILABLE signals, F-19
            # failure model OFF, F-32 landing repricing NO-OP, F-34
            # stale positions, F-63 per-portfolio balances).
            snapshot["runner_status"] = self.status_snapshot()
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


def acquire_instance_lock(lock_path):
    """Take the single-instance lock (F-30).

    Returns the open file object on success — the caller must keep it
    referenced for the process lifetime, as closing it (or process exit)
    releases the flock. Returns None if another runner already holds it.
    """
    import fcntl

    path = pathlib.Path(lock_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = open(path, "a+")
    except OSError:
        log.exception("could not open instance lock file %s", path)
        return None
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_file.close()
        return None
    return lock_file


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

    # Single instance only (F-30): a second runner on the same DB would
    # double-process everything. The lock object must stay referenced
    # for the whole run.
    _instance_lock = acquire_instance_lock(PROJECT_ROOT / "logs" / "runner.lock")
    if _instance_lock is None:
        log.error("another paper_trader instance is already running "
                  "(logs/runner.lock is held); exiting")
        return 2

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
