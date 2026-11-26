"""Audit log writer — appends rows to the ``audit_logs`` table.

Records operational events that should survive the process: runner
start/stop, emergency halts observed, dashboard sync pushes, alerts.
This is an operations log, not a trading record (trades live in
trade_journal / paper_* tables).

PAPER TRADING ONLY.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from backend.database.schema import AuditLog

log = logging.getLogger("monitoring.audit_log")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def log_event(session_factory, actor: str, action: str,
              detail: Optional[str] = None) -> Optional[int]:
    """Append one audit_logs row via a fresh session. Returns the row id,
    or None if the write failed (auditing must never crash the caller)."""
    session = session_factory()
    try:
        row = AuditLog(actor=actor, action=action,
                       detail=(detail or "")[:4000] or None,
                       logged_at=utcnow())
        session.add(row)
        session.commit()
        return row.id
    except Exception as exc:  # pragma: no cover - defensive
        session.rollback()
        log.warning("audit log write failed (%s): %s", action, exc)
        return None
    finally:
        session.close()


class AuditLogger:
    """Convenience wrapper binding an actor name to a session factory."""

    def __init__(self, session_factory, actor: str = "paper_trader"):
        self.session_factory = session_factory
        self.actor = actor

    def event(self, action: str, detail: Optional[str] = None) -> Optional[int]:
        return log_event(self.session_factory, self.actor, action, detail)

    # -- lifecycle helpers -------------------------------------------------
    def runner_started(self, detail: str = "") -> Optional[int]:
        return self.event("runner_start", detail or "paper trading runner started")

    def runner_stopped(self, detail: str = "") -> Optional[int]:
        return self.event("runner_stop", detail or "paper trading runner stopped cleanly")

    def halt_observed(self, detail: str) -> Optional[int]:
        return self.event("emergency_halt", detail)

    def sync_push(self, ok: bool, detail: str = "") -> Optional[int]:
        return self.event("dashboard_sync_push",
                          f"ok={ok} {detail}".strip())

    def alert(self, detail: str) -> Optional[int]:
        return self.event("alert", detail)
