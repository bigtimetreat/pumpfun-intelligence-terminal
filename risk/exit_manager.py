"""Exit manager — Part 11. Runs independently of any analyst logic.

Variants (all thresholds EXPERIMENTAL baselines from the spec):
* "benchmark": fixed take-profit / fixed stop-loss only.
* "creator_baseline": stop -25%; at 2x sell 50%; after 2x a 40% trailing
  stop from the peak; time exit after 3h if appreciation < +5%; the 30%
  emergency account-loss halt lives in portfolio_limits/emergency_controls.
* "dynamic": the pre-registered rule stack of
  backtesting/DYNAMIC_EXIT_DESIGN.md §1 — hard stop, spike-collapse,
  time-decaying take-profit ladder with a one-shot partial harvest,
  armed trailing stop with a breakeven lock, stagnation exit and a 6h
  max hold. Parameters are §2 of that note; defaults are the centre /
  fixed values.
* "dynamic": the pre-registered rule stack of
  backtesting/DYNAMIC_EXIT_DESIGN.md §1 — hard stop, spike-collapse,
  time-decaying take-profit ladder with a one-shot partial harvest,
  armed trailing stop with a breakeven lock, stagnation exit and a 6h
  max hold. Parameters are §2 of that note; defaults are the centre /
  fixed values.

CONFIG SOURCE (F-15): the single source of truth for exit parameters is
``config/risk_limits.yaml``, loaded by the runner via
``exit_params_from_limits()`` and passed into the constructor. The
module constants below are only the fallbacks used when a key is absent
from the YAML (and by unit tests that construct ExitManager() bare).
Note the sign convention: the YAML writes stop_loss_pct as a positive
25 (percent loss); the code convention is -25.0 (a PnL percent), and
``exit_params_from_limits()`` performs that conversion in exactly one
place.

Signal-driven exits (both variants): developer-selling, insider-selling
and liquidity-deterioration signals force a full exit — but ONLY when a
caller supplies them from a real stored-data source. Phase 7 status
(F-09): NO live signal source exists. Phase 6 proved zero sell/trade
events are stored (token_events holds CREATE/MIGRATION only), so
dev_selling and insider_selling have no honest data source, and
liquidity_deterioration has none either (liquidity_snapshots are
sparse point-in-time rows, not a per-mint trajectory at exit cadence;
market_state_snapshots are reconstructed model state, not observed
liquidity). The runner therefore passes NO signals and reports all
three as DATA UNAVAILABLE in its published status
(``EXIT_SIGNAL_STATUS``); evaluate() must never be fed a fabricated
signal. The signal branches remain for callers (tests, future honest
sources) that genuinely have the data.

F-08: evaluate() is SIDE-EFFECT FREE with respect to exit bookkeeping.
It never sets ``sold_half_at_2x`` (the old code set it inside
evaluate(); a failed execution then permanently lost the 50% sale and
armed the trailing stop on a sale that never happened). The flag is
set only by the confirm step after a FILLED/PARTIAL exit result —
``PaperExecutor.confirm_partial_exit``, wired in the runner's exit
path. evaluate() DOES update ``peak_price``: that update is a pure
max() over observed prices, idempotent and harmless to repeat after a
failed execution, and the runner persists it via the executor's
bookkeeping sync (F-35).

A stop is NOT a guaranteed price: evaluate() only decides; execute_exit()
routes the sell through the paper fill engine, which re-prices at the
landing-time state — gaps and slippage are realised, not assumed away.
Prices passed to evaluate() should be ESTIMATED EXIT prices per token
(net of own-size impact and exit fees), not spot — the runner computes
them via PaperExecutor.valuation() (F-33).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from execution.fill_engine import Order
from intelligence.common import naive

STOP_LOSS_PCT = -25.0            # EXPERIMENTAL baseline (fallback; YAML is source)
TAKE_PROFIT_PCT = 100.0          # benchmark fixed TP: +100% (2x)
TWO_X_MULTIPLE = 2.0
TWO_X_SELL_FRACTION = 0.50
TRAILING_STOP_PCT = 40.0
TIME_EXIT_HOURS = 3.0
TIME_EXIT_MIN_GAIN_PCT = 5.0

# Dynamic variant defaults — DYNAMIC_EXIT_DESIGN.md §2: gridded
# parameters at their CENTRE values, fixed parameters at their frozen
# values. The YAML (dynamic_exit block) is the live source (F-15);
# these constants are the fallbacks when a key is absent.
DYNAMIC_ARM_PCT = 15.0
DYNAMIC_TRAIL_GIVEBACK_POINTS = 12.0
DYNAMIC_BREAKEVEN_LOCK_PCT = 3.5
# (age ceiling in minutes or None, gain %) — first rung whose ceiling
# is >= the position age applies; the None rung is the floor level.
DYNAMIC_TP_LADDER = ((10, 60.0), (60, 40.0), (180, 25.0), (None, 15.0))
DYNAMIC_HARVEST_FRACTION = 0.5
DYNAMIC_SPIKE_MIN_GAIN_PCT = 15.0
DYNAMIC_SPIKE_COLLAPSE_DD_PCT = 12.0
DYNAMIC_SPIKE_WINDOW_SECONDS = 180
DYNAMIC_STAGNATION_MINUTES = 45
DYNAMIC_STAGNATION_MAX_GAIN_PCT = 2.0
DYNAMIC_MAX_HOLD_HOURS = 6.0

# F-09: honest live status of every signal-driven exit. All three are
# DATA UNAVAILABLE in live operation — see module docstring. Surfaced
# verbatim in the runner's published snapshot/status.
EXIT_SIGNAL_STATUS = {
    "dev_selling": "DATA UNAVAILABLE",
    "insider_selling": "DATA UNAVAILABLE",
    "liquidity_deterioration": "DATA UNAVAILABLE",
}
EXIT_SIGNAL_NOTES = {
    "dev_selling": "no sell/trade events are stored (token_events holds "
                   "CREATE/MIGRATION only), so developer selling cannot "
                   "be detected from stored data",
    "insider_selling": "no sell/trade events are stored and bundle "
                       "observations carry no insider sell pressure, so "
                       "insider selling cannot be detected from stored data",
    "liquidity_deterioration": "no per-mint liquidity time series exists "
                               "at exit-evaluation cadence (liquidity_"
                               "snapshots are sparse; market-state snapshots "
                               "are reconstructed model state, not observed "
                               "liquidity)",
}


def exit_params_from_limits(limits: dict | None) -> dict:
    """Translate config/risk_limits.yaml values (as merged by
    risk.portfolio_limits.load_limits) into ExitManager kwargs (F-15).

    YAML keys: stop_loss_pct (+25 = percent loss -> code -25.0),
    trailing_stop_after_2x_pct, time_exit_hours. Missing keys fall back
    to the module constants. take_profit / 2x parameters have no YAML
    keys and stay at their documented constants.

    Dynamic variant (DYNAMIC_EXIT_DESIGN.md §3): ``exit_variant`` maps
    to the constructor's ``variant`` kwarg and the ``dynamic_exit``
    mapping's keys map one-to-one onto the dynamic kwargs, with
    ``tp_ladder`` as [ceiling_minutes_or_null, gain_pct] pairs. With
    both keys absent the output is exactly the pre-dynamic behaviour;
    setting ``exit_variant: creator_baseline`` (or removing the keys)
    fully disables the dynamic rules (the documented kill switch)."""
    limits = limits or {}
    params: dict = {}
    if limits.get("stop_loss_pct") is not None:
        params["stop_loss_pct"] = -abs(float(limits["stop_loss_pct"]))
    if limits.get("trailing_stop_after_2x_pct") is not None:
        params["trailing_stop_pct"] = float(limits["trailing_stop_after_2x_pct"])
    if limits.get("time_exit_hours") is not None:
        params["time_exit_hours"] = float(limits["time_exit_hours"])
    if limits.get("exit_variant") is not None:
        params["variant"] = str(limits["exit_variant"])
    dynamic_exit = limits.get("dynamic_exit")
    if isinstance(dynamic_exit, dict):
        for key in ("arm_pct", "trail_giveback_points", "breakeven_lock_pct",
                    "harvest_fraction", "spike_min_gain_pct",
                    "spike_collapse_dd_pct", "spike_window_seconds",
                    "stagnation_minutes", "stagnation_max_gain_pct",
                    "max_hold_hours"):
            if dynamic_exit.get(key) is not None:
                params[key] = float(dynamic_exit[key])
        if dynamic_exit.get("tp_ladder") is not None:
            params["tp_ladder"] = tuple(
                (None if ceiling is None else float(ceiling), float(gain))
                for ceiling, gain in dynamic_exit["tp_ladder"])
    return params


@dataclass
class ExitDecision:
    action: str  # NONE / SELL_PARTIAL / SELL_ALL
    fraction: float = 0.0
    rule: str = ""
    reason: str = ""


def confirm_partial_exit(position, decision, result) -> bool:
    """F-08 confirm step: mark a partial sale as done ONLY after its
    execution actually filled (FILLED/PARTIAL). Returns True when the
    flag was (or already is) set by a confirmed fill. A failed /
    rejected / unattempted execution leaves the flag unset, so the
    next evaluate() offers the partial sale again and the trailing
    stop stays unarmed.

    Two partial-sale rules share this discipline:
    * ``sell_half_at_2x`` (creator_baseline) -> ``sold_half_at_2x``;
    * ``dynamic_partial_harvest`` (dynamic) -> ``harvested``."""
    if decision is None or result is None:
        return False
    rule = getattr(decision, "rule", "")
    if rule not in ("sell_half_at_2x", "dynamic_partial_harvest"):
        return False
    if getattr(result, "status", "") not in ("FILLED", "PARTIAL"):
        return False
    if rule == "dynamic_partial_harvest":
        position.harvested = True
    else:
        position.sold_half_at_2x = True
    return True


class ExitManager:
    def __init__(self, variant: str = "creator_baseline",
                 stop_loss_pct: float = STOP_LOSS_PCT,
                 take_profit_pct: float = TAKE_PROFIT_PCT,
                 trailing_stop_pct: float = TRAILING_STOP_PCT,
                 time_exit_hours: float = TIME_EXIT_HOURS,
                 arm_pct: float = DYNAMIC_ARM_PCT,
                 trail_giveback_points: float = DYNAMIC_TRAIL_GIVEBACK_POINTS,
                 breakeven_lock_pct: float = DYNAMIC_BREAKEVEN_LOCK_PCT,
                 tp_ladder=DYNAMIC_TP_LADDER,
                 harvest_fraction: float = DYNAMIC_HARVEST_FRACTION,
                 spike_min_gain_pct: float = DYNAMIC_SPIKE_MIN_GAIN_PCT,
                 spike_collapse_dd_pct: float = DYNAMIC_SPIKE_COLLAPSE_DD_PCT,
                 spike_window_seconds: float = DYNAMIC_SPIKE_WINDOW_SECONDS,
                 stagnation_minutes: float = DYNAMIC_STAGNATION_MINUTES,
                 stagnation_max_gain_pct: float = DYNAMIC_STAGNATION_MAX_GAIN_PCT,
                 max_hold_hours: float = DYNAMIC_MAX_HOLD_HOURS):
        if variant not in ("benchmark", "creator_baseline", "dynamic"):
            raise ValueError(f"unknown exit variant {variant!r}")
        self.variant = variant
        self.stop_loss_pct = stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.trailing_stop_pct = trailing_stop_pct
        self.time_exit_hours = time_exit_hours
        # Dynamic-variant parameters (DYNAMIC_EXIT_DESIGN.md §2);
        # inert for the other variants.
        self.arm_pct = float(arm_pct)
        self.trail_giveback_points = float(trail_giveback_points)
        self.breakeven_lock_pct = float(breakeven_lock_pct)
        self.tp_ladder = tuple(
            (None if ceiling is None else float(ceiling), float(gain))
            for ceiling, gain in tp_ladder)
        self.harvest_fraction = float(harvest_fraction)
        self.spike_min_gain_pct = float(spike_min_gain_pct)
        self.spike_collapse_dd_pct = float(spike_collapse_dd_pct)
        self.spike_window_seconds = float(spike_window_seconds)
        self.stagnation_minutes = float(stagnation_minutes)
        self.stagnation_max_gain_pct = float(stagnation_max_gain_pct)
        self.max_hold_hours = float(max_hold_hours)

    def evaluate(self, position, current_price: float, now: datetime,
                 signals: dict | None = None) -> ExitDecision:
        signals = signals or {}
        entry = position.entry_price
        if entry <= 0 or current_price is None:
            return ExitDecision("NONE", reason="no usable price")
        pnl_pct = (current_price / entry - 1.0) * 100.0
        # Peak tracking only: a pure max() over observed prices —
        # idempotent, and safe to repeat when an execution fails and
        # the position is re-evaluated (F-08). No other mutation here.
        # peak_at (dynamic variant, DYNAMIC_EXIT_DESIGN.md §1) is the
        # time the current peak was set: it initialises — when unset —
        # to opened_at if the recorded peak is at/below entry, else to
        # this evaluation's time (the restore rule of §3), and it moves
        # exactly when peak_price improves.
        old_peak = getattr(position, "peak_price", 0.0) or 0.0
        if getattr(position, "peak_at", None) is None:
            try:
                position.peak_at = position.opened_at if old_peak <= entry else now
            except AttributeError:
                pass
        if current_price > old_peak:
            position.peak_price = current_price
            try:
                position.peak_at = now
            except AttributeError:
                pass
        else:
            position.peak_price = old_peak

        # Signal-driven exits first — they override price rules. Only
        # reachable when a caller supplies a signal from a real stored-
        # data source; live, all three are DATA UNAVAILABLE (F-09) and
        # the runner passes no signals at all.
        if signals.get("dev_selling"):
            return ExitDecision("SELL_ALL", 1.0, "dev_selling_exit",
                                "developer selling detected in stored data")
        if signals.get("insider_selling"):
            return ExitDecision("SELL_ALL", 1.0, "insider_selling_exit",
                                "insider/related-wallet selling detected in stored data")
        if signals.get("liquidity_deterioration"):
            return ExitDecision("SELL_ALL", 1.0, "liquidity_deterioration_exit",
                                "liquidity deteriorating in stored data")

        if pnl_pct <= self.stop_loss_pct:
            if self.variant == "dynamic":
                return ExitDecision("SELL_ALL", 1.0, "dynamic_stop_loss",
                                    f"price {pnl_pct:.1f}% <= stop {self.stop_loss_pct}% (dynamic outer bound)")
            return ExitDecision("SELL_ALL", 1.0, "stop_loss",
                                f"price {pnl_pct:.1f}% <= stop {self.stop_loss_pct}% (EXPERIMENTAL)")

        if self.variant == "dynamic":
            return self._evaluate_dynamic(position, current_price, now, pnl_pct)

        if self.variant == "benchmark":
            if pnl_pct >= self.take_profit_pct:
                return ExitDecision("SELL_ALL", 1.0, "fixed_take_profit",
                                    f"price +{pnl_pct:.1f}% >= fixed TP +{self.take_profit_pct}% (EXPERIMENTAL)")
            return ExitDecision("NONE", reason=f"holding at {pnl_pct:.1f}%")

        # creator_baseline variant
        multiple = current_price / entry
        if multiple >= TWO_X_MULTIPLE and not getattr(position, "sold_half_at_2x", False):
            # F-08: do NOT set sold_half_at_2x here. The flag is set by
            # the confirm step after the partial exit actually fills
            # (PaperExecutor.confirm_partial_exit, called by the runner),
            # so a failed execution leaves the sale retryable and the
            # trailing stop unarmed.
            return ExitDecision("SELL_PARTIAL", TWO_X_SELL_FRACTION, "sell_half_at_2x",
                                "price reached 2x: sell 50% (EXPERIMENTAL baseline)")
        if getattr(position, "sold_half_at_2x", False) and position.peak_price > 0:
            drawdown = (1.0 - current_price / position.peak_price) * 100.0
            if drawdown >= self.trailing_stop_pct:
                return ExitDecision("SELL_ALL", 1.0, "trailing_stop_after_2x",
                                    f"down {drawdown:.1f}% from peak >= {self.trailing_stop_pct}% trailing stop (EXPERIMENTAL)")
        age = naive(now) - naive(position.opened_at)
        if age >= timedelta(hours=self.time_exit_hours) and pnl_pct < TIME_EXIT_MIN_GAIN_PCT:
            return ExitDecision("SELL_ALL", 1.0, "time_exit",
                                f"held {self.time_exit_hours}h with only {pnl_pct:.1f}% (< +{TIME_EXIT_MIN_GAIN_PCT}%) (EXPERIMENTAL)")
        return ExitDecision("NONE", reason=f"holding at {pnl_pct:.1f}%")

    def _evaluate_dynamic(self, position, current_price: float,
                          now: datetime, pnl_pct: float) -> ExitDecision:
        """Dynamic rule stack (DYNAMIC_EXIT_DESIGN.md §1, rules 3-7;
        signals and the hard stop are handled in evaluate() before
        this runs). First match wins. Decision-only apart from the
        peak/peak_at tracking evaluate() already performed: in
        particular the ``harvested`` flag is NEVER set here (F-08 —
        it is set by the confirm step after a filled harvest)."""
        entry = position.entry_price
        peak_price = getattr(position, "peak_price", 0.0) or 0.0
        peak_gain_pct = (peak_price / entry - 1.0) * 100.0 if peak_price > 0 else pnl_pct
        peak_at = getattr(position, "peak_at", None)
        age = naive(now) - naive(position.opened_at)
        age_minutes = age.total_seconds() / 60.0
        since_peak = (naive(now) - naive(peak_at)) if peak_at is not None else None

        # 3. Spike-collapse: a fast spike that is already collapsing.
        if peak_gain_pct >= self.spike_min_gain_pct and peak_price > 0 \
                and since_peak is not None \
                and since_peak <= timedelta(seconds=self.spike_window_seconds):
            drawdown = (1.0 - current_price / peak_price) * 100.0
            if drawdown >= self.spike_collapse_dd_pct:
                return ExitDecision(
                    "SELL_ALL", 1.0, "dynamic_spike_collapse",
                    f"peak +{peak_gain_pct:.1f}% collapsed {drawdown:.1f}% "
                    f"within {self.spike_window_seconds:.0f}s of the peak")

        # 4. Time-decaying take-profit: first ladder rung whose age
        # ceiling is >= the position age applies (None = floor rung).
        tp_level = self.tp_ladder[-1][1] if self.tp_ladder else None
        for ceiling, gain in self.tp_ladder:
            if ceiling is None or age_minutes <= ceiling:
                tp_level = gain
                break
        if tp_level is not None and pnl_pct >= tp_level:
            if not getattr(position, "harvested", False):
                return ExitDecision(
                    "SELL_PARTIAL", self.harvest_fraction,
                    "dynamic_partial_harvest",
                    f"price +{pnl_pct:.1f}% >= decaying TP +{tp_level:.1f}% "
                    f"at {age_minutes:.0f} min: harvest "
                    f"{self.harvest_fraction:.0%}")
            return ExitDecision(
                "SELL_ALL", 1.0, "dynamic_take_profit",
                f"price +{pnl_pct:.1f}% >= decaying TP +{tp_level:.1f}% "
                f"at {age_minutes:.0f} min (already harvested)")

        # 5. Armed trailing stop with breakeven lock: once the peak
        # gain reaches arm_pct, the stop line never sits below
        # breakeven_lock_pct, so this rule cannot close a trade below
        # whole-trade breakeven (except by gapping through the line
        # between evaluations, which the fill engine realises).
        if peak_gain_pct >= self.arm_pct:
            line = max(peak_gain_pct - self.trail_giveback_points,
                       self.breakeven_lock_pct)
            if pnl_pct <= line:
                return ExitDecision(
                    "SELL_ALL", 1.0, "dynamic_trailing_stop",
                    f"armed at peak +{peak_gain_pct:.1f}%: price "
                    f"{pnl_pct:.1f}% <= trail line {line:.1f}% "
                    f"(giveback {self.trail_giveback_points:.1f} pts, "
                    f"lock +{self.breakeven_lock_pct:.1f}%)")

        # 6. Stagnation: no new peak for stagnation_minutes and the
        # position is below a small gain threshold.
        if since_peak is not None \
                and since_peak >= timedelta(minutes=self.stagnation_minutes) \
                and pnl_pct < self.stagnation_max_gain_pct:
            return ExitDecision(
                "SELL_ALL", 1.0, "dynamic_stagnation",
                f"no new peak for {self.stagnation_minutes:.0f} min and "
                f"price {pnl_pct:.1f}% < +{self.stagnation_max_gain_pct:.1f}%")

        # 7. Max hold (outer bound).
        if age >= timedelta(hours=self.max_hold_hours):
            return ExitDecision(
                "SELL_ALL", 1.0, "dynamic_max_hold",
                f"held {self.max_hold_hours}h (dynamic max hold)")

        return ExitDecision("NONE", reason=f"holding at {pnl_pct:.1f}%")

    def execute_exit(self, executor, position, decision: ExitDecision,
                     now: datetime, assumed_latency_ms: float = 900.0):
        """Route an exit decision through the fill engine (landing-time
        re-pricing; a failed sell leaves the position open)."""
        if decision.action == "NONE":
            return None
        qty = position.quantity * (decision.fraction if decision.action == "SELL_PARTIAL" else 1.0)
        order = Order(strategy=position.strategy, mint=position.mint, side="SELL",
                      token_quantity=qty, decision_time=now,
                      variant=getattr(position, "variant", None),
                      assumed_latency_ms=assumed_latency_ms)
        return executor.execute(order)
