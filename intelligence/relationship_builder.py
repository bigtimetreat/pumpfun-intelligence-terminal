"""Wallet relationship builder — spec Part 6, Phase 6.

Produces ``wallet_relationships`` rows from stored data, each carrying
the Phase 6 evidence standard: evidence source, confidence, detection
method (relationship_type), first/last observed timestamps, and an
explicit classification:

* ``CONFIRMED LINK`` — a stored artefact directly evidences the link
  itself (a funding transfer in ``funding_events``; produced by
  :func:`intelligence.funding_analyzer.analyze_funding`, which stamps
  this class). The *link* is confirmed; identity is never asserted.
* ``STRONG INFERENCE`` — two creators share an exact metadata URI
  that NO other creator uses, and also launch tokens under the same
  (name, symbol): a shared, exclusive content fingerprint plus a
  shared identity presentation. Still not ownership proof.
* ``WEAK INFERENCE`` — two creators share an exact metadata URI also
  used by others: a shared asset/template. Copied templates are
  common on pump.fun; this is weak evidence by design.
* ``UNKNOWN`` — never written as a row. Absence of a row means the
  relationship is unknown, and as-of profiles say so explicitly.

Hard rules (spec): same-slot co-occurrence is NOT used as evidence
(it does not prove a bundle, let alone common ownership); common
funding does NOT prove ownership (funding-derived shared-source rows
are WEAK INFERENCE, stamped by the funding analyzer); a (name, symbol)
pair alone is a copied ticker, not a fingerprint — it is counted in
the audit but produces no rows. URIs used by more than
``MAX_CREATORS_PER_URI`` creators are treated as public templates and
produce no pairs (a 34-creator template URI would otherwise mint
hundreds of meaningless pairs).

Confidence values are EXPERIMENTAL ordinal grades (0.3 / 0.6), not
probabilities. Writes are idempotent: keyed on
(wallet_a, wallet_b, relationship_type), re-runs update in place.

PAPER TRADING ONLY — pure analysis of stored data.
"""
from __future__ import annotations

from collections import defaultdict

from backend.database.schema import Token, WalletRelationship
from .common import naive
from .funding_analyzer import (
    CONFIRMED_LINK, STRONG_INFERENCE, WEAK_INFERENCE, analyze_funding,
)

EVIDENCE_SOURCE = "metadata_fingerprint"
MAX_CREATORS_PER_URI = 10  # above this, a URI is a public template
STRONG_CONFIDENCE = 0.6    # EXPERIMENTAL ordinal grade
WEAK_CONFIDENCE = 0.3      # EXPERIMENTAL ordinal grade


def _token_time(tok):
    return naive(tok.block_time) or naive(tok.detected_at)


def _upsert(session, a, b, rel_type, classification, confidence,
            signature, observations, first_obs, last_obs):
    a, b = sorted((a, b))
    row = (session.query(WalletRelationship)
           .filter(WalletRelationship.wallet_a == a, WalletRelationship.wallet_b == b,
                   WalletRelationship.relationship_type == rel_type).first())
    if row is None:
        row = WalletRelationship(
            wallet_a=a, wallet_b=b, relationship_type=rel_type,
            signature=signature, evidence_source=EVIDENCE_SOURCE,
            confidence=confidence, supporting_observations=observations,
            observed_at=last_obs, classification=classification,
            first_observed_at=first_obs, last_observed_at=last_obs)
        session.add(row)
    else:
        row.supporting_observations = observations
        row.confidence = confidence
        row.classification = classification
        row.evidence_source = EVIDENCE_SOURCE
        if signature:
            row.signature = signature
        row.first_observed_at = first_obs
        row.last_observed_at = last_obs
        row.observed_at = last_obs
    return row


def build_metadata_relationships(session, as_of=None, commit=True):
    """Derive creator<->creator relationships from shared metadata URIs.

    ``as_of`` (optional) restricts the evidence to launches timed
    at/before it, so historical relationship state can be rebuilt.
    Returns a summary dict of counts.
    """
    as_of_n = naive(as_of)
    tokens = (session.query(Token)
              .filter(Token.creator_wallet.isnot(None),
                      Token.metadata_uri.isnot(None),
                      Token.metadata_uri != "").all())
    by_uri = defaultdict(list)
    for tok in tokens:
        t = _token_time(tok)
        if as_of_n is not None and (t is None or t > as_of_n):
            continue
        by_uri[tok.metadata_uri].append((tok, t))

    summary = {"strong": 0, "weak": 0, "pairs": 0,
               "uris_considered": 0, "uris_excluded_template": 0,
               "uris_single_creator": 0}
    for uri, items in by_uri.items():
        creators = {tok.creator_wallet for tok, _ in items}
        if len(creators) < 2:
            summary["uris_single_creator"] += 1
            continue
        if len(creators) > MAX_CREATORS_PER_URI:
            summary["uris_excluded_template"] += 1
            continue
        summary["uris_considered"] += 1
        creators = sorted(creators)
        for i in range(len(creators)):
            for j in range(i + 1, len(creators)):
                a, b = creators[i], creators[j]
                pair_items = [(tok, t) for tok, t in items
                              if tok.creator_wallet in (a, b)]
                times = [t for _, t in pair_items if t is not None]
                first_obs = min(times) if times else None
                last_obs = max(times) if times else None
                sig_tok = min(pair_items, key=lambda x: x[1] or x[0].id)[0]
                # STRONG requires the URI to be exclusive to this pair
                # AND both creators presenting the same (name, symbol)
                # under it — a shared exclusive fingerprint plus a
                # shared identity presentation.
                pairs_a = {(tok.name, tok.symbol) for tok, _ in pair_items
                           if tok.creator_wallet == a and tok.name and tok.symbol}
                pairs_b = {(tok.name, tok.symbol) for tok, _ in pair_items
                           if tok.creator_wallet == b and tok.name and tok.symbol}
                shared_identity = len(creators) == 2 and bool(pairs_a & pairs_b)
                if shared_identity:
                    _upsert(session, a, b, "shared_metadata_identity",
                            STRONG_INFERENCE, STRONG_CONFIDENCE,
                            sig_tok.creation_signature, len(pair_items),
                            first_obs, last_obs)
                    summary["strong"] += 1
                else:
                    _upsert(session, a, b, "shared_metadata_uri",
                            WEAK_INFERENCE, WEAK_CONFIDENCE,
                            sig_tok.creation_signature, len(pair_items),
                            first_obs, last_obs)
                    summary["weak"] += 1
                summary["pairs"] += 1
    if commit:
        session.commit()
    return summary


def build_all_relationships(session, commit=True):
    """Run every stored-data relationship producer; merged summary."""
    funding = analyze_funding(session, commit=False)
    metadata = build_metadata_relationships(session, commit=False)
    if commit:
        session.commit()
    return {"funding": funding, "metadata": metadata}
