"""Shared auditor helpers — spec Part 8.

Statuses: PASS / WARNING / FAIL / UNKNOWN. Missing data is UNKNOWN,
NEVER a pass.

All thresholds below are EXPERIMENTAL initial settings from the spec /
config/strategies.yaml (graduation-dip strategy) — hypotheses to test,
not established facts. They are labelled experimental in every result's
evidence string.
"""
from __future__ import annotations

import json

# EXPERIMENTAL thresholds (from config/strategies.yaml, graduation_dip).
EXPERIMENTAL_THRESHOLDS = {
    "max_developer_holdings_pct": 5.0,
    "max_top10_concentration_pct": 25.0,
    "max_bundle_group_size": 5,
    "max_insider_concentration_pct": 15.0,
    "min_pool_age_minutes": 10.0,
    "min_locked_or_burned_liquidity_pct": 99.0,
}
EXPERIMENTAL_LABEL = "threshold is an EXPERIMENTAL setting, not an established fact"


def result(check_name, status, evidence):
    return {"check_name": check_name, "status": status,
            "evidence": f"{evidence} [{EXPERIMENTAL_LABEL}]"}


def naive(dt):
    from datetime import timezone
    if dt is not None and getattr(dt, "tzinfo", None) is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def latest(session, model, mint, time_attr, as_of=None):
    """Latest snapshot row for a mint at/before as_of (None = latest stored)."""
    rows = session.query(model).filter(model.mint == mint).all()
    if as_of is not None:
        rows = [r for r in rows if naive(getattr(r, time_attr)) is None
                or naive(getattr(r, time_attr)) <= naive(as_of)]
    if not rows:
        return None
    return max(rows, key=lambda r: (naive(getattr(r, time_attr)) is not None,
                                    naive(getattr(r, time_attr)), r.id))


def parse_payload(raw):
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}
