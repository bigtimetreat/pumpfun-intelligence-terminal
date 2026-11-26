"""Alert conditions for the paper-trading runner (Phase 7).

:func:`check_alerts` inspects stored state and returns a list of alert
dicts ``{"key", "kind", "detail"}`` for:

* **provider_outage** — a provider whose latest health row is an outage
  and whose last recorded success is older than ``provider_outage_minutes``
  (or who has never succeeded);
* **emergency_halt** — the file-backed emergency halt is active, globally
  or for a specific strategy;
* **daily_loss_halt** — a strategy's realised paper P&L today has reached
  the configured max daily simulated loss (entries are blocked by
  portfolio_limits; this alert makes the halt visible).

Alerting never fabricates state: a provider with no health rows at all is
reported as ``provider_unknown`` only when ``report_unknown_providers`` is
set. Writing audit rows / log lines is the caller's choice (the runner
deduplicates by alert ``key`` so a persistent condition alerts once).

PAPER TRADING ONLY — all losses referenced here are SIMULATED.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from typing import Optional

from backend.core.config import load_strategies
from backend.database.schema import ProviderHealth
from intelligence.common import naive
from monitoring.audit_log import log_event
from risk.emergency_controls import EmergencyControls
from risk.portfolio_limits import PortfolioLimits, load_limits

log = logging.getLogger("monitoring.alerts")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def strategy_ids() -> list[str]:
    cfg = load_strategies() or {}
    ids = [s.get("id") for s in cfg.get("strategies", []) if s.get("id")]
    return ids or ["launch_sniper", "graduation_dip", "momentum_confirmation",
                   "hybrid_adaptive", "wallet_following"]


def check_alerts(session_factory, *, provider_outage_minutes: float = 5.0,
                 controls: Optional[EmergencyControls] = None,
                 limits: Optional[dict] = None,
                 now: Optional[datetime] = None,
                 report_unknown_providers: bool = False) -> list[dict]:
    """Return the currently-active alerts (no side effects)."""
    now = now or utcnow()
    now_n = naive(now)
    controls = controls or EmergencyControls()
    limits = limits or load_limits()
    alerts: list[dict] = []

    session = session_factory()
    try:
        # --- provider outages -------------------------------------------
        rows = session.query(ProviderHealth).order_by(ProviderHealth.id).all()
        latest: dict[str, object] = {}
        last_success: dict[str, datetime] = {}
        for row in rows:
            latest[row.provider] = row
            if row.last_success_at is not None:
                prev = last_success.get(row.provider)
                if prev is None or naive(row.last_success_at) > prev:
                    last_success[row.provider] = naive(row.last_success_at)
        for provider, row in sorted(latest.items()):
            if str(row.status).lower() != "outage":
                continue
            success = last_success.get(provider)
            age_minutes = (None if success is None
                           else (now_n - success).total_seconds() / 60.0)
            if age_minutes is None or age_minutes >= provider_outage_minutes:
                alerts.append({
                    "key": f"provider_outage:{provider}",
                    "kind": "provider_outage",
                    "detail": (f"provider {provider} in outage; last success "
                               f"{'never' if age_minutes is None else f'{age_minutes:.1f} min ago'}; "
                               f"latest detail: {row.detail}"),
                })
        if report_unknown_providers and not latest:
            alerts.append({
                "key": "provider_unknown:all",
                "kind": "provider_unknown",
                "detail": "no provider health rows recorded yet",
            })

        # --- daily simulated-loss halt ----------------------------------
        checker = PortfolioLimits(limits=limits, controls=controls)
        max_loss = float(limits.get("max_daily_simulated_loss_sol", 1.0))
        for sid in strategy_ids():
            daily = checker.daily_realised_pnl(session, sid, now)
            if daily <= -max_loss:
                alerts.append({
                    "key": f"daily_loss_halt:{sid}",
                    "kind": "daily_loss_halt",
                    "detail": (f"strategy {sid} daily SIMULATED loss halt: "
                               f"realised {daily:.4f} SOL today "
                               f"(limit -{max_loss:.4f} SOL)"),
                })
    finally:
        session.close()

    # --- emergency halt (file-backed, checked outside the DB session) ---
    if controls.is_globally_halted():
        alerts.append({
            "key": "emergency_halt:global",
            "kind": "emergency_halt",
            "detail": "global emergency halt is ACTIVE — all new paper entries blocked",
        })
    for sid in strategy_ids():
        if controls.is_strategy_halted(sid) and not controls.is_globally_halted():
            alerts.append({
                "key": f"emergency_halt:{sid}",
                "kind": "emergency_halt",
                "detail": f"emergency halt ACTIVE for strategy {sid} — its paper entries are blocked",
            })
    return alerts


def emit_alerts(session_factory, alerts: list[dict], *,
                actor: str = "monitoring.alerts") -> None:
    """Log lines + audit_logs rows for the given alerts."""
    for alert in alerts:
        log.warning("ALERT [%s] %s", alert["kind"], alert["detail"])
        log_event(session_factory, actor, "alert",
                  f"[{alert['kind']}] {alert['detail']}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None)
    parser.add_argument("--provider-outage-minutes", type=float, default=5.0)
    parser.add_argument("--no-write", action="store_true",
                        help="do not write audit_logs rows for alerts")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from ingestion.provider_manager import build_session_factory

    factory = build_session_factory(args.db_path)
    alerts = check_alerts(factory,
                          provider_outage_minutes=args.provider_outage_minutes)
    if not alerts:
        print("no active alerts")
        return 0
    for alert in alerts:
        print(f"ALERT [{alert['kind']}] {alert['detail']}")
    if not args.no_write:
        emit_alerts(factory, alerts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
