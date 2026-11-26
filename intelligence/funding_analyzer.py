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
"""
from __future__ import annotations

from collections import defaultdict

from backend.database.schema import FundingEvent, WalletRelationship

EVIDENCE_SOURCE = "funding_events"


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
                                 observed_at=observed_at)
        session.add(row)
    else:
        row.supporting_observations = (row.supporting_observations or 0) + observations
        row.confidence = max(row.confidence or 0.0, confidence)
        if signature:
            row.signature = signature
    return row


def analyze_funding(session, commit=True):
    """Run all funding analyses; returns a summary dict of counts."""
    events = session.query(FundingEvent).order_by(FundingEvent.observed_at).all()
    summary = {"direct_funding": 0, "shared_funding_source": 0, "repeated_funding": 0}

    pair_counts = defaultdict(int)
    by_source = defaultdict(set)
    for ev in events:
        pair_counts[(ev.from_wallet, ev.to_wallet)] += 1
        by_source[ev.from_wallet].add(ev.to_wallet)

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
                if _upsert(session, recips[i], recips[j], "shared_funding_source",
                           None, 0.5, 1):
                    summary["shared_funding_source"] += 1
    if commit:
        session.commit()
    return summary
