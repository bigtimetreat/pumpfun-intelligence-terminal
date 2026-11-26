"""Funding analysis — spec Part 6.

Derives ``wallet_relationships`` rows (with evidence) from stored
``funding_events``:

* direct SOL funding links (from_wallet -> to_wallet in one event);
* shared funding sources (two wallets funded by the same source) —
  described only as a "shared funding relationship" / "potentially
  related", never as the same person;
* repeated funding sequences (the same pair funded repeatedly), which
  raise the supporting-observation count and confidence.

Writes are de-duplicated on (wallet_a, wallet_b, relationship_type).

Phase 6 evidence classes (spec): every relationship carries a
``classification`` plus first/last observed timestamps. A stored funding
event is direct evidence of a transfer, so direct / repeated funding
links are ``CONFIRMED LINK`` — the *transfer* is confirmed; what it
means about identity is not asserted. A shared funding source is
``WEAK INFERENCE`` only: common funding (e.g. the same exchange hot
wallet) does NOT prove common ownership.
"""
from __future__ import annotations

from collections import defaultdict

from backend.database.schema import FundingEvent, WalletRelationship

EVIDENCE_SOURCE = "funding_events"

CONFIRMED_LINK = "CONFIRMED LINK"
STRONG_INFERENCE = "STRONG INFERENCE"
WEAK_INFERENCE = "WEAK INFERENCE"
UNKNOWN = "UNKNOWN"

_CLASSIFICATION = {
    "direct_funding": CONFIRMED_LINK,
    "repeated_funding_sequence": CONFIRMED_LINK,
    "shared_funding_source": WEAK_INFERENCE,
}


def _upsert(session, a, b, rel_type, signature, confidence, observations, observed_at=None):
    if not a or not b or a == b:
        return None
    a, b = sorted((a, b)) if rel_type == "shared_funding_source" else (a, b)
    row = (session.query(WalletRelationship)
           .filter(WalletRelationship.wallet_a == a, WalletRelationship.wallet_b == b,
                   WalletRelationship.relationship_type == rel_type).first())
    if row is None:
        row = WalletRelationship(wallet_a=a, wallet_b=b, relationship_type=rel_type,
                                 signature=signature, evidence_source=EVIDENCE_SOURCE,
                                 confidence=confidence, supporting_observations=observations,
                                 observed_at=observed_at,
                                 classification=_CLASSIFICATION.get(rel_type, UNKNOWN),
                                 first_observed_at=observed_at,
                                 last_observed_at=observed_at)
        session.add(row)
    else:
        row.supporting_observations = (row.supporting_observations or 0) + observations
        row.confidence = max(row.confidence or 0.0, confidence)
        if signature:
            row.signature = signature
        if row.classification is None:
            row.classification = _CLASSIFICATION.get(rel_type, UNKNOWN)
        if observed_at is not None:
            if row.first_observed_at is None or observed_at < row.first_observed_at:
                row.first_observed_at = observed_at
            if row.last_observed_at is None or observed_at > row.last_observed_at:
                row.last_observed_at = observed_at
            row.observed_at = row.last_observed_at
    return row


def analyze_funding(session, commit=True):
    """Run all funding analyses; returns a summary dict of counts."""
    events = session.query(FundingEvent).order_by(FundingEvent.observed_at).all()
    summary = {"direct_funding": 0, "shared_funding_source": 0, "repeated_funding": 0}

    pair_counts = defaultdict(int)
    by_source = defaultdict(set)
    first_seen = {}
    last_seen = {}
    for ev in events:
        pair_counts[(ev.from_wallet, ev.to_wallet)] += 1
        by_source[ev.from_wallet].add(ev.to_wallet)
        if ev.observed_at is not None:
            key = (ev.from_wallet, ev.to_wallet)
            if key not in first_seen or ev.observed_at < first_seen[key]:
                first_seen[key] = ev.observed_at
            if key not in last_seen or ev.observed_at > last_seen[key]:
                last_seen[key] = ev.observed_at

    seen_pairs = set()
    for ev in events:
        if (ev.from_wallet, ev.to_wallet) in seen_pairs:
            continue
        seen_pairs.add((ev.from_wallet, ev.to_wallet))
        count = pair_counts[(ev.from_wallet, ev.to_wallet)]
        if count > 1:
            # Repeated sequence: one relationship, confidence grows with count.
            if _upsert(session, ev.from_wallet, ev.to_wallet, "repeated_funding_sequence",
                       ev.signature, min(0.95, 0.6 + 0.1 * count), count, ev.observed_at):
                summary["repeated_funding"] += 1
        else:
            if _upsert(session, ev.from_wallet, ev.to_wallet, "direct_funding",
                       ev.signature, 0.9, 1, ev.observed_at):
                summary["direct_funding"] += 1

    for source, recipients in by_source.items():
        recips = sorted(r for r in recipients if r and r != source)
        for i in range(len(recips)):
            for j in range(i + 1, len(recips)):
                # The shared-source link becomes observable only once
                # BOTH recipients have been funded by the source.
                starts = [first_seen.get((source, r)) for r in (recips[i], recips[j])]
                ends = [last_seen.get((source, r)) for r in (recips[i], recips[j])]
                link_first = max(starts) if all(s is not None for s in starts) else None
                link_last = max(ends) if all(e is not None for e in ends) else link_first
                if _upsert(session, recips[i], recips[j], "shared_funding_source",
                           None, 0.5, 1, link_first):
                    summary["shared_funding_source"] += 1
                row = (session.query(WalletRelationship)
                       .filter(WalletRelationship.wallet_a == recips[i],
                               WalletRelationship.wallet_b == recips[j],
                               WalletRelationship.relationship_type == "shared_funding_source")
                       .first())
                if row is not None and link_last is not None:
                    if row.last_observed_at is None or link_last > row.last_observed_at:
                        row.last_observed_at = link_last
                        row.observed_at = link_last
    if commit:
        session.commit()
    return summary
