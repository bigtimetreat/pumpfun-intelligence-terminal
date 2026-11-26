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
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func

from backend.database.schema import (
    PaperPosition, ProviderHealth, SystemHealth, Token, TokenEvent,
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
        "metrics": {},
    }
    _started = time.perf_counter()
    session = session_factory()
    try:
        # Latest heartbeat per component (F-48: latest-per-group query
        # instead of scanning the whole system_health table).
        _latest_sub = (
            session.query(SystemHealth.component.label("component"),
                          func.max(SystemHealth.id).label("max_id"))
            .group_by(SystemHealth.component).subquery())
        rows = (session.query(SystemHealth)
                .join(_latest_sub, SystemHealth.id == _latest_sub.c.max_id)
                .all())
        latest = {row.component: row for row in rows}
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

        # Latest status per provider; last success is MAX(last_success_at)
        # across all of the provider's rows (an outage row's own
        # last_success_at is NULL by construction and must not read as
        # "never succeeded"). F-48: latest-per-group queries, no full scan.
        _platest_sub = (
            session.query(ProviderHealth.provider.label("provider"),
                          func.max(ProviderHealth.id).label("max_id"))
            .group_by(ProviderHealth.provider).subquery())
        prow = (session.query(ProviderHealth)
                .join(_platest_sub,
                      ProviderHealth.id == _platest_sub.c.max_id)
                .all())
        platest = {row.provider: row for row in prow}
        plast_success = dict(
            session.query(ProviderHealth.provider,
                          func.max(ProviderHealth.last_success_at))
            .group_by(ProviderHealth.provider).all())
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

        # ---- Phase 2 metrics -------------------------------------------
        # Runner uptime: walk paper_trader heartbeats newest -> oldest
        # (bounded) until a >300s gap or a "Stopped" row; uptime spans
        # from the run-start heartbeat to the newest one.
        runner_uptime = None
        runner_rows = (
            session.query(SystemHealth)
            .filter(SystemHealth.component == RUNNER_COMPONENT)
            .order_by(SystemHealth.id.desc()).limit(20000).all())
        if runner_rows:
            newest_hb = naive(runner_rows[0].last_heartbeat)
            run_start_hb = newest_hb
            prev_hb = newest_hb
            if runner_rows[0].status != "Stopped" and newest_hb is not None:
                for row in runner_rows[1:]:
                    if row.status == "Stopped":
                        break
                    hb = naive(row.last_heartbeat)
                    if hb is None or prev_hb is None:
                        break
                    if (prev_hb - hb).total_seconds() > 300.0:
                        break
                    run_start_hb = hb
                    prev_hb = hb
                runner_uptime = max(
                    0.0, (newest_hb - run_start_hb).total_seconds())
            elif newest_hb is not None:
                runner_uptime = 0.0

        # Last token event: TokenEvent's timestamp column is named
        # "created_at" in the DB (attribute ``_ts_`` in the ORM model).
        last_event_at = session.query(func.max(TokenEvent._ts_)).scalar()

        # Provider ok/outage event counts in the last 24h, by
        # ProviderHealth's created_at column (attribute ``_ts_``).
        cutoff_24h = naive(now) - timedelta(hours=24)
        ok_24h = (session.query(func.count(ProviderHealth.id))
                  .filter(ProviderHealth.status == "ok",
                          ProviderHealth._ts_ >= cutoff_24h).scalar() or 0)
        outage_24h = (session.query(func.count(ProviderHealth.id))
                      .filter(ProviderHealth.status == "outage",
                              ProviderHealth._ts_ >= cutoff_24h).scalar() or 0)

        summary["metrics"] = {
            "runner_uptime_seconds": runner_uptime,
            "last_event_at": str(last_event_at) if last_event_at else None,
            "last_event_age_seconds": _age_seconds(last_event_at, now),
            "provider_ok_events_24h": int(ok_24h),
            "provider_outage_events_24h": int(outage_24h),
            "db_query_latency_ms": round(
                (time.perf_counter() - _started) * 1000.0, 2),
        }
        summary["db_ok"] = True
        # Phase 3: ingestion data-quality block (coverage, provenance,
        # latency, ordering, staleness). Guarded: a quality-query
        # failure must never take the health summary down with it.
        try:
            from ingestion.data_quality import ingestion_quality
            summary["ingestion"] = ingestion_quality(
                session_factory, now=now)
        except Exception as exc:  # measurement failure, reported openly
            summary["ingestion"] = {"error": f"{type(exc).__name__}: {exc}"}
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
    metrics = summary.get("metrics") or {}
    lines.append(
        f"metrics: runner_uptime={metrics.get('runner_uptime_seconds')}s "
        f"last_event_at={metrics.get('last_event_at')} "
        f"last_event_age={metrics.get('last_event_age_seconds')}s "
        f"provider_ok_24h={metrics.get('provider_ok_events_24h')} "
        f"provider_outage_24h={metrics.get('provider_outage_events_24h')} "
        f"db_query_latency={metrics.get('db_query_latency_ms')}ms")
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
