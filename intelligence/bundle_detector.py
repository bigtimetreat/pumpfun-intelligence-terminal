"""Bundle detection — spec Part 7.

Analyzes stored ``token_events`` in the creation slot and adjacent slots
(default window: creation slot through slot+2, an EXPERIMENTAL setting).

Hard distinctions enforced here:
* ``observed_grouping`` records only what was actually observed: the
  transaction signatures, slots and wallets present in the window.
* ``inferred_relationship`` records any inference separately, in
  "potentially related" language.
* Same-slot co-occurrence is NOT assumed to be one Jito bundle. The
  ``calculation_method`` / ``basis`` text states exactly what each
  estimate rests on. Fresh wallets are not assumed malicious.

Allocations come from event ``raw_payload`` JSON fields
(``allocation_pct`` / ``amount_pct`` / ``holdings_pct``, as a fraction
0-1) when present; when no allocation data was stored, concentration is
reported as None (unknown), never invented.
"""
from __future__ import annotations

import json

from backend.database.schema import BundleObservation, Token, TokenEvent, Wallet, WalletRelationship
from .common import naive, parse_payload

ADJACENT_SLOT_WINDOW = 2  # EXPERIMENTAL setting


def _alloc(payload):
    for key in ("allocation_pct", "amount_pct", "holdings_pct"):
        v = payload.get(key)
        if isinstance(v, (int, float)):
            return float(v)
    return None


def analyze_bundle(session, mint, window=ADJACENT_SLOT_WINDOW, commit=True):
    """Analyze the launch window for ``mint``; writes a BundleObservation."""
    token = session.query(Token).filter(Token.mint == mint).first()
    events = (session.query(TokenEvent).filter(TokenEvent.mint == mint)
              .order_by(TokenEvent.slot).all())
    if token is None or not events:
        return None
    creation_slot = token.slot if token.slot is not None else min(
        (e.slot for e in events if e.slot is not None), default=None)
    if creation_slot is None:
        return None
    window_events = [e for e in events if e.slot is not None
                     and creation_slot <= e.slot <= creation_slot + window]
    creator = token.creator_wallet

    wallets = {}   # wallet -> allocation (or None)
    observed = []
    for e in window_events:
        payload = parse_payload(e.raw_payload)
        wallet = payload.get("wallet") or payload.get("buyer") or payload.get("signer")
        observed.append({"signature": e.signature, "slot": e.slot,
                         "event_type": e.event_type, "wallet": wallet})
        if wallet:
            alloc = _alloc(payload)
            if wallet not in wallets or alloc is not None:
                wallets[wallet] = alloc if alloc is not None else wallets.get(wallet)

    non_creator = {w: a for w, a in wallets.items() if w != creator}
    bundle_wallet_count = len(non_creator)
    allocs_known = [a for a in non_creator.values() if a is not None]
    if allocs_known and len(allocs_known) == bundle_wallet_count and bundle_wallet_count:
        estimated_concentration = round(min(1.0, sum(allocs_known)), 4)
        basis_conc = "sum of stored per-wallet allocation fractions for non-creator wallets in the window"
    else:
        estimated_concentration = None
        basis_conc = "allocation data missing for some/all window wallets; concentration unknown (not estimated)"

    creator_alloc = wallets.get(creator)
    related = set()
    if creator:
        for rel in session.query(WalletRelationship).filter(
                (WalletRelationship.wallet_a == creator) | (WalletRelationship.wallet_b == creator)).all():
            related.add(rel.wallet_b if rel.wallet_a == creator else rel.wallet_a)
    related_allocs = [wallets[w] for w in related if wallets.get(w) is not None]
    related_alloc = round(sum(related_allocs), 4) if related_allocs else None

    fresh_flags = {}
    for w in wallets:
        payload_fresh = any(parse_payload(e.raw_payload).get("is_fresh")
                            for e in window_events
                            if (parse_payload(e.raw_payload).get("wallet") or parse_payload(e.raw_payload).get("buyer")) == w)
        row = session.query(Wallet).filter(Wallet.address == w).first()
        fresh_flags[w] = bool(payload_fresh or (row and row.is_fresh))
    fresh_pct = (round(sum(1 for v in fresh_flags.values() if v) / len(fresh_flags), 4)
                 if fresh_flags else None)

    inferred = {
        "potentially_related_wallets": sorted(w for w in non_creator),
        "known_related_to_creator": sorted(w for w in related if w in wallets),
        "language": "potentially related — shared launch window / stored relationship evidence only; identity NOT asserted",
        "jito_bundle_assumed": False,
    }
    method = (
        f"Window: slots {creation_slot}..{creation_slot + window} (creation + {window} adjacent). "
        f"Observed grouping = transactions actually stored for this mint in that window. "
        f"Concentration basis: {basis_conc}. Same-slot co-occurrence is observed grouping only; "
        "it is NOT assumed to be a single Jito bundle. Relationships are inferred separately.")

    obs = BundleObservation(
        mint=mint, slot=creation_slot,
        observed_grouping=json.dumps({"transactions": observed, "basis": "stored token_events in window"}),
        inferred_relationship=json.dumps(inferred),
        bundle_wallet_count=bundle_wallet_count,
        estimated_bundle_concentration=estimated_concentration,
        creator_initial_allocation=creator_alloc,
        related_wallet_allocation=related_alloc,
        fresh_wallet_percentage=fresh_pct,
        calculation_method=method,
        observed_at=naive(window_events[-1].observed_at) if window_events else None)
    session.add(obs)
    if commit:
        session.commit()
    return {
        "mint": mint, "slot": creation_slot,
        "bundle_wallet_count": bundle_wallet_count,
        "estimated_bundle_concentration": estimated_concentration,
        "creator_initial_allocation": creator_alloc,
        "related_wallet_allocation": related_alloc,
        "fresh_wallet_percentage": fresh_pct,
        "observed_grouping": json.loads(obs.observed_grouping),
        "inferred_relationship": inferred,
        "calculation_method": method,
        "observation_id": obs.id,
    }
