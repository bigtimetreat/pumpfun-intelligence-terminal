"""Placeholder probability model — spec Part 9, deliberately honest.

There is no empirically trained model yet. Until at least MIN_LABELLED
labelled outcomes exist in stored data, :func:`predict` reports
INSUFFICIENT_DATA and emits NO probability. Once enough labelled outcomes
exist it returns the simple historical base rate (documented as such —
a base rate, not a fitted model), so calibration can begin.

A launch score (launch_score.py) is not a probability and is never
converted into one here.
"""
from __future__ import annotations

from backend.database.schema import Token, TokenEvent

MIN_LABELLED = 30  # EXPERIMENTAL minimum sample before any estimate is emitted


def labelled_outcomes(session):
    """(mint, graduated 0/1) for tokens whose outcome is known from stored
    data: a graduation event / graduated status = 1; a failed/inactive
    status = 0. Tokens with unknown outcomes are excluded, not guessed."""
    out = []
    grad_mints = {e.mint for e in session.query(TokenEvent).all()
                  if (e.event_type or "").upper() in ("GRADUATED", "GRADUATION")}
    for tok in session.query(Token).all():
        status = (tok.status or "").upper()
        if tok.mint in grad_mints or status in ("GRADUATED", "PUMPSWAP_ACTIVE"):
            out.append((tok.mint, 1))
        elif status in ("FAILED_OR_UNAVAILABLE", "INACTIVE", "FAILED"):
            out.append((tok.mint, 0))
    return out


def predict(session, mint=None, features=None):
    outcomes = labelled_outcomes(session)
    if len(outcomes) < MIN_LABELLED:
        return {"status": "INSUFFICIENT_DATA", "probability": None,
                "labelled_outcomes": len(outcomes), "min_labelled_required": MIN_LABELLED,
                "note": "insufficient labelled outcomes; no probability emitted"}
    base_rate = sum(o for _, o in outcomes) / len(outcomes)
    return {"status": "BASE_RATE_PLACEHOLDER", "probability": round(base_rate, 4),
            "labelled_outcomes": len(outcomes),
            "note": "historical graduation base rate only; not a fitted model, not per-token"}
