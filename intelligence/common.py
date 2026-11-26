"""Shared helpers for intelligence modules. Pure analysis of stored data.

PAPER TRADING ONLY — no network, wallet, signing or trading code here.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone


def naive(dt):
    """Return a naive-UTC datetime for safe comparison (SQLite drops tz)."""
    if dt is None:
        return None
    if isinstance(dt, datetime) and dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def parse_payload(raw):
    """Best-effort JSON parse of a stored raw_payload; {} on failure."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def median(values):
    vals = sorted(values)
    if not vals:
        return None
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0
