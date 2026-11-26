"""Health summary — database, heartbeats and provider status.

Callable from code (:func:`health_summary`) and from the CLI:

    .venv/bin/python -m monitoring.health [--db-path PATH]

Reports, from stored rows only (nothing is probed or fabricated):
* whether the database answers queries;
* the latest ``system_health`` heartbeat per component and its age;
* the latest ``provider_health`` status per provider and its last success;
* whether the paper-trader runner heartbeat is fresh (``runner_alive``);
* open paper positions / token counts for a quick sanity read.

PAPER TRADING ONLY.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from typing import Optional

from backend.database.schema import (
    PaperPosition, ProviderHealth, SystemHealth, Token,
)
from intelligence.common import naive

RUNNER_COMPONENT = "paper_trader"
DEFAULT_STALE_AFTER_SECONDS = 180.0


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _age_seconds(ts, now) -> Optional[float]:
    ts_n = naive(ts)
    if ts_n is None:
        return None
    return max(0.0, (naive(now) - ts_n).total_seconds())


def health_summary(session_factory, *, stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
                   now: Optional[datetime] = None) -> dict:
    """Build the health summary dict from stored health rows."""
    now = now or utcnow()
    summary = {
        "paper_only": True,
        "checked_at": now.isoformat(),
        "db_ok": False,
        "components": {},
        "providers": {},
        "runner_alive": False,
        "runner_heartbeat_age_seconds": None,
        "tokens_tracked": 0,
        "open_paper_positions": 0,
    }
    session = session_factory()
    try:
        # Latest heartbeat per component.
        rows = session.query(SystemHealth).order_by(SystemHealth.id).all()
        latest = {}
        for row in rows:
            latest[row.component] = row
        for component, row in sorted(latest.items()):
            age = _age_seconds(row.last_heartbeat, now)
            summary["components"][component] = {
                "status": row.status,
                "last_heartbeat": str(row.last_heartbeat),
                "age_seconds": age,
                "stale": age is None or age > stale_after_seconds,
                "detail": row.detail,
            }
        runner = latest.get(RUNNER_COMPONENT)
        if runner is not None:
            age = _age_seconds(runner.last_heartbeat, now)
            summary["runner_heartbeat_age_seconds"] = age
            summary["runner_alive"] = bool(
                age is not None and age <= stale_after_seconds
                and runner.status == "Running"
            )

        # Latest status per provider; last success is the max across all
        # of the provider's rows (an outage row's own last_success_at is
        # NULL by construction and must not read as "never succeeded").
        prow = session.query(ProviderHealth).order_by(ProviderHealth.id).all()
        platest = {}
        plast_success = {}
        for row in prow:
            platest[row.provider] = row
            if row.last_success_at is not None:
                prev = plast_success.get(row.provider)
                if prev is None or row.last_success_at > prev:
                    plast_success[row.provider] = row.last_success_at
        for provider, row in sorted(platest.items()):
            success = plast_success.get(provider)
            summary["providers"][provider] = {
                "status": row.status,
                "last_success_at": str(success) if success else None,
                "last_success_age_seconds": _age_seconds(success, now),
                "detail": row.detail,
            }

        summary["tokens_tracked"] = session.query(Token).count()
        summary["open_paper_positions"] = (
            session.query(PaperPosition)
            .filter(PaperPosition.status == "OPEN").count()
        )
        summary["db_ok"] = True
    finally:
        session.close()
    return summary


def format_summary(summary: dict) -> str:
    lines = [
        f"paper-trading terminal health @ {summary['checked_at']} (SIMULATED system)",
        f"database: {'OK' if summary['db_ok'] else 'UNREACHABLE'}",
        f"runner ({RUNNER_COMPONENT}): "
        + ("ALIVE" if summary["runner_alive"] else "NOT RUNNING / STALE")
        + f" (heartbeat age: {summary['runner_heartbeat_age_seconds']}s)",
        f"tokens tracked: {summary['tokens_tracked']}, "
        f"open paper positions: {summary['open_paper_positions']}",
        "components:",
    ]
    for name, comp in summary["components"].items():
        lines.append(
            f"  - {name}: {comp['status']} heartbeat {comp['age_seconds']}s ago"
            + (" [STALE]" if comp["stale"] else "")
        )
    if not summary["components"]:
        lines.append("  - (no heartbeats recorded)")
    lines.append("providers:")
    for name, prov in summary["providers"].items():
        lines.append(
            f"  - {name}: {prov['status']} (last success: {prov['last_success_at']})"
        )
    if not summary["providers"]:
        lines.append("  - (no provider health recorded)")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None,
                        help="SQLite path (default: PUMPFUN_DB_PATH env or config)")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--stale-after", type=float,
                        default=DEFAULT_STALE_AFTER_SECONDS)
    args = parser.parse_args(argv)

    from ingestion.provider_manager import build_session_factory

    factory = build_session_factory(args.db_path)
    try:
        summary = health_summary(factory, stale_after_seconds=args.stale_after)
    except Exception as exc:
        print(f"health check failed: database unreachable: {exc}")
        return 2
    print(json.dumps(summary, indent=2, default=str) if args.json
          else format_summary(summary))
    return 0 if summary["runner_alive"] else 1


if __name__ == "__main__":
    sys.exit(main())
