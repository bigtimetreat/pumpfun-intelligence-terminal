"""Insider concentration and sell pressure — spec Part 7.

Combines bundle observations, holder snapshots and stored wallet
relationships. "Insider" here means wallets potentially related to the
creator (shared funding / launch-window evidence) — an analytical label
for a stored-evidence group, never an assertion about a person's identity
or intent.
"""
from __future__ import annotations

from backend.database.schema import BundleObservation, HolderSnapshot, Token, TokenEvent
from .common import clamp, naive, parse_payload


def insider_analysis(session, mint, as_of=None):
    """Return insider concentration + sell pressure for ``mint``.

    insider_concentration: max of (estimated bundle concentration,
    creator + potentially-related allocation) when known, else None.
    insider_sell_pressure: share of stored sell events (by count) in this
    mint attributable to the creator or potentially related wallets;
    None when no sells are stored.
    """
    as_of_n = naive(as_of)
    token = session.query(Token).filter(Token.mint == mint).first()
    creator = token.creator_wallet if token else None

    # Phase 6 (F-28): the bundle row must be the latest one OBSERVED
    # at/before as_of — previously the latest row overall was used
    # regardless of as_of, leaking future observations into historical
    # analysis. A NULL observed_at cannot be proven at/before as_of.
    bundle_rows = (session.query(BundleObservation)
                   .filter(BundleObservation.mint == mint).all())
    if as_of_n is not None:
        bundle_rows = [b for b in bundle_rows
                       if naive(b.observed_at) is not None and naive(b.observed_at) <= as_of_n]
    bundle = (max(bundle_rows, key=lambda b: (naive(b.observed_at) is not None,
                                              naive(b.observed_at), b.id))
              if bundle_rows else None)
    candidates = []
    if bundle is not None:
        if bundle.estimated_bundle_concentration is not None:
            candidates.append(bundle.estimated_bundle_concentration)
        parts = [v for v in (bundle.creator_initial_allocation, bundle.related_wallet_allocation)
                 if v is not None]
        if parts:
            candidates.append(min(1.0, sum(parts)))
    concentration = round(max(candidates), 4) if candidates else None

    events = session.query(TokenEvent).filter(TokenEvent.mint == mint).all()
    sells = []
    for e in events:
        if as_of_n is not None:
            et = naive(e.event_time) or naive(e.observed_at)
            if et is None or et > as_of_n:
                continue  # Phase 6 (F-46): NULL-time events are unprovable as-of
        payload = parse_payload(e.raw_payload)
        if (e.event_type or "").upper() in ("SELL", "CREATOR_SELL") or payload.get("side") == "sell":
            sells.append(payload.get("wallet") or payload.get("seller"))
    pressure = None
    if sells:
        from .wallet_graph import WalletGraph
        graph = WalletGraph.build_from_db(session)
        related = set(graph.related_wallets(creator)) if creator else set()
        insiders = {creator} | related
        pressure = round(sum(1 for w in sells if w in insiders) / len(sells), 4)

    # Phase 6 (F-28): this is a read analysis — it previously WROTE the
    # computed pressure back onto the bundle row and committed, mutating
    # stored evidence while analysing it. The value is returned only;
    # persisting derived values is a caller's explicit decision.

    return {
        "mint": mint,
        "insider_concentration": concentration,
        "insider_sell_pressure": pressure,
        "sell_event_count": len(sells),
        "basis": ("concentration from stored bundle observations; sell pressure = "
                  "creator/potentially-related sell events / all stored sell events"),
    }
