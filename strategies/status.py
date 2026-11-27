"""Real per-strategy status — Phase 4 (fixes F-17).

Replaces the hard-coded ``not_started`` the API used to return for every
strategy. Status truth comes from the data-availability probes
(``strategies/availability.py``) plus the strategy's own decision record
in ``strategy_decisions`` / ``paper_positions``: a strategy is reported
exactly as it is — EVALUATING with its real decision counts, or
DATA_SOURCE_UNAVAILABLE with the missing inputs named.
"""
from __future__ import annotations

from backend.core.config import load_strategies
from backend.database.schema import PaperPosition, StrategyDecision
from intelligence.common import naive
from strategies.availability import strategy_availability


def strategy_statuses(session) -> list[dict]:
    cfg = load_strategies() or {}
    availability = strategy_availability(session)
    out = []
    for entry in cfg.get("strategies", []):
        sid = entry.get("id")
        if not sid:
            continue
        avail = availability.get(sid, {})
        decisions = (session.query(StrategyDecision)
                     .filter(StrategyDecision.strategy == sid).all())
        buys = sum(1 for d in decisions if d.decision == "BUY")
        last = max((naive(d.decided_at) for d in decisions
                    if d.decided_at is not None), default=None)
        positions = (session.query(PaperPosition)
                     .filter(PaperPosition.strategy == sid).count())
        out.append({
            "id": sid,
            "name": entry.get("name"),
            "experimental": bool(entry.get("experimental", True)),
            "status": avail.get("status", "EVALUATING"),
            "missing_data": avail.get("missing", []),
            "decisions_total": len(decisions),
            "buy_decisions_total": buys,
            "positions_total": positions,
            "last_decision_at": str(last) if last is not None else None,
        })
    return out
