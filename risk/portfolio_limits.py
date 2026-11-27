"""Portfolio limits — enforces config/risk_limits.yaml per strategy (Part 19).

Checks, all hard and deterministic:
* emergency halt (global or per-strategy) blocks new entries;
* max concurrent open positions per strategy;
* max total exposure (sum of open cost basis) per strategy;
* max daily simulated loss: once a strategy's realised paper P&L for the
  day reaches -max_daily_simulated_loss_sol, no new entries that day;
* stale data: if the newest market data for the mint is older than the
  configurable threshold, no new entries (existing positions still track);
* emergency account threshold: realised+headline loss >= 30% of the
  initial bankroll halts the strategy (Part 11 baseline).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from backend.core.config import load_risk_limits
from backend.database.schema import PaperTrade
from intelligence.common import naive

from .emergency_controls import EmergencyControls

DEFAULTS = {
    "initial_bankroll_sol": 10.0,
    "max_position_size_sol": 0.5,
    "max_daily_simulated_loss_sol": 1.0,
    "max_concurrent_positions": 5,
    "max_total_exposure_sol": 2.5,
    "emergency_account_loss_pct": 30.0,
}
DEFAULT_STALE_THRESHOLD_SECONDS = 120.0


def load_limits() -> dict:
    raw = (load_risk_limits() or {}).get("risk_limits", {}) or {}
    return {**DEFAULTS, **raw}


@dataclass
class LimitCheck:
    allowed: bool
    reasons: list[str] = field(default_factory=list)


class PortfolioLimits:
    def __init__(self, limits: dict | None = None, controls: EmergencyControls | None = None,
                 stale_threshold_seconds: float = DEFAULT_STALE_THRESHOLD_SECONDS):
        self.limits = limits or load_limits()
        self.controls = controls or EmergencyControls()
        self.stale_threshold_seconds = stale_threshold_seconds

    def daily_realised_pnl(self, session, strategy: str, day: datetime,
                           variant: str | None = None) -> float:
        """Realised paper P&L from closed paper_trades for ``strategy``
        on ``day``. Phase 7 (F-63): when ``variant`` is given, only that
        variant portfolio's trades count — variant portfolios have
        independent bankrolls and caps, so one variant's losses must
        not halt another's entries. variant="legacy" counts the
        unattributed (NULL-variant) pre-Phase-7 trades, which belong to
        the legacy portfolio."""
        total = 0.0
        rows = (session.query(PaperTrade)
                .filter(PaperTrade.strategy == strategy, PaperTrade.status == "CLOSED")
                .all())
        for r in rows:
            if variant is not None:
                row_variant = getattr(r, "variant", None)
                if variant == "legacy":
                    if row_variant is not None:
                        continue
                elif row_variant != variant:
                    continue
            closed = naive(r.closed_at)
            if closed is not None and closed.date() == naive(day).date():
                total += r.net_pnl_sol or 0.0
        return total

    def check_entry(self, session, strategy: str, mint: str, size_sol: float,
                    open_positions, now: datetime,
                    market_data_age_seconds: float | None = None,
                    account_pnl_sol: float | None = None,
                    variant: str | None = None) -> LimitCheck:
        """``open_positions``: PositionState-like objects for this
        strategy — Phase 7 (F-63): for a variant decision these must be
        the variant portfolio's positions only, so the concurrent-
        position and exposure caps bind per portfolio."""
        reasons = []
        allowed_halt, halt_reason = self.controls.entries_allowed(strategy)
        if not allowed_halt:
            reasons.append(halt_reason)
        if size_sol > self.limits["max_position_size_sol"]:
            reasons.append(f"size {size_sol} exceeds max_position_size_sol "
                           f"{self.limits['max_position_size_sol']}")
        if len(open_positions) >= self.limits["max_concurrent_positions"]:
            reasons.append("max_concurrent_positions reached")
        exposure = sum(p.cost_basis_sol for p in open_positions) + size_sol
        if exposure > self.limits["max_total_exposure_sol"]:
            reasons.append("max_total_exposure_sol would be exceeded")
        if session is not None:
            daily = self.daily_realised_pnl(session, strategy, now,
                                            variant=variant)
            if daily <= -self.limits["max_daily_simulated_loss_sol"]:
                reasons.append(f"max_daily_simulated_loss_sol reached (daily PnL {daily:.4f})")
        if market_data_age_seconds is not None and market_data_age_seconds > self.stale_threshold_seconds:
            reasons.append(f"stale_market_data: age {market_data_age_seconds:.0f}s > "
                           f"{self.stale_threshold_seconds:.0f}s threshold")
        if account_pnl_sol is not None:
            threshold = -self.limits["emergency_account_loss_pct"] / 100.0 * self.limits["initial_bankroll_sol"]
            if account_pnl_sol <= threshold:
                reasons.append(f"emergency_account_loss_threshold reached (PnL {account_pnl_sol:.4f})")
        return LimitCheck(allowed=not reasons, reasons=reasons)
