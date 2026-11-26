"""Per-mint timeline assembly from stored events and snapshots (Part 5/7)."""
from __future__ import annotations

from backend.database.schema import (
    AuditResult, AuthoritySnapshot, BundleObservation, HolderSnapshot,
    LiquiditySnapshot, MarketObservation, Token, TokenEvent,
)
from .common import naive


def token_timeline(session, mint):
    """Chronologically ordered timeline of everything stored for ``mint``."""
    token = session.query(Token).filter(Token.mint == mint).first()
    items = []
    if token is not None:
        items.append({"kind": "token", "time": naive(token.block_time) or naive(token.detected_at),
                      "mint": mint, "creator_wallet": token.creator_wallet,
                      "status": token.status, "slot": token.slot,
                      "creation_signature": token.creation_signature})
    for e in session.query(TokenEvent).filter(TokenEvent.mint == mint).all():
        items.append({"kind": "event", "time": naive(e.event_time) or naive(e.observed_at),
                      "event_type": e.event_type, "signature": e.signature,
                      "slot": e.slot, "source": e.source})
    for cls, kind in ((HolderSnapshot, "holder_snapshot"), (AuthoritySnapshot, "authority_snapshot"),
                      (LiquiditySnapshot, "liquidity_snapshot"), (MarketObservation, "market_observation"),
                      (BundleObservation, "bundle_observation"), (AuditResult, "audit_result")):
        time_attr = {"holder_snapshot": "snapshot_at", "authority_snapshot": "snapshot_at",
                     "liquidity_snapshot": "snapshot_at", "market_observation": "observed_at",
                     "bundle_observation": "observed_at", "audit_result": "audited_at"}[kind]
        for row in session.query(cls).filter(cls.mint == mint).all():
            items.append({"kind": kind, "time": naive(getattr(row, time_attr, None)), "id": row.id})
    items.sort(key=lambda x: (x["time"] is None, x["time"]))
    return {"mint": mint, "found": token is not None, "timeline": items}
