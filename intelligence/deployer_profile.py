"""As-of deployer profiles — spec Part 5/6, Phase 6.

:func:`profile_as_of` answers "what was knowable about this creator at
moment T?" using ONLY stored data timestamped before T. It exists
because the pre-Phase-6 metrics path computed creator metrics as
*current state* and let strategies consume them at decision time —
Phase 5 measured the consequence: at decision time the reputation
input was near-constant (p50 49.0 across 1,496 launches), because
shrinkage pins anyone without accumulated history, and the deployer
gate subtracted value (Experiment A expectancy -11.43% vs -9.34%
unfiltered). Profiles here are therefore built as-of the evaluated
launch: prior launches are those with launch time strictly before
``as_of``, and every outcome is labelled from evidence timestamped
at/before ``as_of``.

Every field carries a Phase 3 data class (CONFIRMED / OBSERVED /
RECONSTRUCTED / INFERRED / UNKNOWN) and an evidence string. Fields
that stored data cannot support return ``value=None`` with class
UNKNOWN and the measured reason — never a zero-fill. In particular
all sell-side fields are UNKNOWN: the database contains zero sell
events (only CREATE and MIGRATION are stored), so early-sell rates
and sell timing are *unmeasured*, not zero. The stored
``developer_dump_probability`` is a model output whose fallback basis
is the failure fraction; it is NOT selling evidence and is never used
as one here.

Outcome labelling (definitions — labelling is INFERRED judgement over
stored evidence, written down so it can be audited and reused):

* ``GRADUATED`` — a MIGRATION (or GRADUATED/GRADUATION) event for the
  mint is stored with effective time at/before ``as_of``. OBSERVED.
* ``RUG`` — not graduated; the mint's market-state trajectory
  at/before ``as_of`` (RECONSTRUCTED spot prices) ends at or below
  2% of its peak: a >=98% peak-to-final collapse.
* ``COLLAPSED`` — same trajectory evidence, final price at/above the
  RUG line but at or below 20% of peak: a >=80% collapse.
* ``SURVIVED`` — trajectory evidence exists and shows neither.
* ``UNKNOWN`` — insufficient trajectory evidence at/before ``as_of``
  (fewer than 2 snapshots, or the last snapshot is less than
  ``MIN_OUTCOME_MINUTES`` after launch: the outcome is right-censored
  and must not be guessed).

PAPER TRADING ONLY — pure analysis of stored data.
"""
from __future__ import annotations

from datetime import timedelta

from backend.database.schema import (
    FundingEvent, MarketStateSnapshot, Token, TokenEvent, WalletRelationship,
)
from ingestion.data_classification import CONFIRMED, INFERRED, OBSERVED, UNKNOWN
from .common import median, naive, parse_payload

# EXPERIMENTAL labelling settings — definitions, not facts.
RUG_FINAL_FRACTION = 0.02        # final <= 2% of peak  -> RUG
COLLAPSE_FINAL_FRACTION = 0.20   # final <= 20% of peak -> COLLAPSED
MIN_OUTCOME_MINUTES = 30         # trajectory must extend this long to label

GRADUATION_EVENT_TYPES = {"MIGRATION", "GRADUATED", "GRADUATION"}
SELL_EVENT_TYPES = {"SELL", "CREATOR_SELL"}


def _token_time(tok):
    return naive(tok.block_time) or naive(tok.detected_at)


def _event_time(ev):
    return naive(ev.event_time) or naive(ev.observed_at)


def _field(value, data_class, evidence, detail=None):
    out = {"value": value, "data_class": data_class, "evidence": evidence}
    if detail is not None:
        out["detail"] = detail
    return out


def _unknown(reason):
    return _field(None, UNKNOWN, reason)


def outcome_label_as_of(session, token, as_of):
    """Label one launch's outcome from evidence at/before ``as_of``.

    Returns (label, basis). See the module docstring for definitions.
    ``as_of`` may be None, meaning "now" (all stored evidence).
    """
    as_of_n = naive(as_of)
    t0 = _token_time(token)
    events = (session.query(TokenEvent).filter(TokenEvent.mint == token.mint).all())
    for ev in events:
        if (ev.event_type or "").upper() not in GRADUATION_EVENT_TYPES:
            continue
        et = _event_time(ev)
        if as_of_n is None or (et is not None and et <= as_of_n):
            return "GRADUATED", f"{(ev.event_type or '').upper()} event {ev.signature} at {et}"
    snaps = (session.query(MarketStateSnapshot)
             .filter(MarketStateSnapshot.mint == token.mint).all())
    pts = []
    for s in snaps:
        st = naive(s.exported_at)
        if s.spot_price_sol is None or st is None:
            continue
        if as_of_n is not None and st > as_of_n:
            continue
        pts.append((st, float(s.spot_price_sol)))
    pts.sort()
    if len(pts) < 2 or t0 is None or (pts[-1][0] - t0) < timedelta(minutes=MIN_OUTCOME_MINUTES):
        return "UNKNOWN", (f"insufficient trajectory evidence at/before as_of "
                           f"({len(pts)} usable snapshots; needs >=2 spanning "
                           f">={MIN_OUTCOME_MINUTES} min after launch)")
    peak = max(p for _, p in pts)
    final = pts[-1][1]
    if peak <= 0:
        return "UNKNOWN", "trajectory peak is zero; drawdown undefined"
    frac = final / peak
    if frac <= RUG_FINAL_FRACTION:
        return "RUG", f"final/peak = {frac:.4f} <= {RUG_FINAL_FRACTION} over {len(pts)} snapshots"
    if frac <= COLLAPSE_FINAL_FRACTION:
        return "COLLAPSED", f"final/peak = {frac:.4f} <= {COLLAPSE_FINAL_FRACTION} over {len(pts)} snapshots"
    return "SURVIVED", f"final/peak = {frac:.4f} over {len(pts)} snapshots"


def profile_as_of(session, creator_wallet, as_of):
    """Historical deployer profile for ``creator_wallet`` as of ``as_of``.

    Prior launches = this creator's tokens with launch time strictly
    before ``as_of``. Returns a dict with one entry per spec field;
    each entry is {"value", "data_class", "evidence"[, "detail"]}.
    """
    as_of_n = naive(as_of)
    if as_of_n is None:
        raise ValueError("profile_as_of requires an explicit as_of; "
                         "current-state metrics live in deployer_analyzer.metrics_as_of")

    tokens = (session.query(Token)
              .filter(Token.creator_wallet == creator_wallet).all())
    prior, untimed = [], 0
    for tok in tokens:
        t = _token_time(tok)
        if t is None:
            untimed += 1
        elif t < as_of_n:
            prior.append((tok, t))
    prior.sort(key=lambda x: x[1])
    prior_mints = [tok.mint for tok, _ in prior]

    fields = {}

    # -- launch counts (CONFIRMED: the create observations themselves) --
    fields["previous_launches"] = _field(
        len(prior), CONFIRMED,
        f"{len(prior)} tokens by this creator with launch time < {as_of_n} "
        f"(of {len(tokens)} stored; {untimed} untimed and excluded)")
    fields["launches_last_1h"] = _field(
        sum(1 for _, t in prior if t >= as_of_n - timedelta(hours=1)), CONFIRMED,
        "prior launches with launch time in [as_of-1h, as_of)")
    fields["launches_last_24h"] = _field(
        sum(1 for _, t in prior if t >= as_of_n - timedelta(hours=24)), CONFIRMED,
        "prior launches with launch time in [as_of-24h, as_of)")

    # -- outcomes as of as_of --
    labels = {}
    for tok, _ in prior:
        label, basis = outcome_label_as_of(session, tok, as_of_n)
        labels[tok.mint] = (label, basis)
    counts = {}
    for label, _ in labels.values():
        counts[label] = counts.get(label, 0) + 1
    n_prior = len(prior)
    n_grad = counts.get("GRADUATED", 0)
    labelled = n_prior - counts.get("UNKNOWN", 0)
    fields["graduation_rate"] = _field(
        round(n_grad / n_prior, 4) if n_prior else None,
        OBSERVED if n_prior else UNKNOWN,
        f"{n_grad} of {n_prior} prior launches have a stored MIGRATION event "
        f"at/before as_of; rate over outcome-labelled launches only: "
        f"{(round(n_grad / labelled, 4) if labelled else None)} "
        f"({counts.get('UNKNOWN', 0)} right-censored/UNKNOWN)",
        detail={"counts": counts})
    fields["rug_outcomes"] = _field(
        {"count": counts.get("RUG", 0),
         "rate": round(counts.get("RUG", 0) / n_prior, 4) if n_prior else None},
        INFERRED,
        f"trajectory definition: final spot <= {RUG_FINAL_FRACTION:.0%} of peak "
        f"(market-state snapshots are RECONSTRUCTED prices; label is a "
        f"definition, not an observed intent)")
    fields["collapse_outcomes"] = _field(
        {"count": counts.get("COLLAPSED", 0),
         "rate": round(counts.get("COLLAPSED", 0) / n_prior, 4) if n_prior else None},
        INFERRED,
        f"trajectory definition: final spot <= {COLLAPSE_FINAL_FRACTION:.0%} of peak "
        f"but above the RUG line, over >={MIN_OUTCOME_MINUTES} min of snapshots")

    # -- sell-side fields: unmeasured, never zero-filled --
    n_sell_events = (session.query(TokenEvent)
                     .filter(TokenEvent.event_type.in_(sorted(SELL_EVENT_TYPES))).count())
    sell_reason = (f"token_events stores {n_sell_events} SELL/CREATOR_SELL events "
                   f"(only CREATE and MIGRATION are ingested); no payload carries "
                   f"a sell side or size — the quantity does not exist in stored data")
    fields["early_sell_rate"] = _unknown(sell_reason)
    fields["median_time_to_first_sell"] = _unknown(sell_reason)
    fields["median_time_to_major_sell"] = _unknown(
        sell_reason + "; 'major' is additionally undefined — no sell sizes are stored")
    fields["historical_selling_behaviour"] = _unknown(
        sell_reason + "; deployer_metrics.developer_dump_probability is a model "
                      "output (failure-fraction fallback basis), not selling evidence")

    # -- creator token allocations from CREATE payloads (OBSERVED) --
    allocs = []
    if prior_mints:
        create_events = (session.query(TokenEvent)
                         .filter(TokenEvent.mint.in_(prior_mints),
                                 TokenEvent.event_type == "CREATE").all())
        by_mint = {}
        for ev in create_events:
            et = _event_time(ev)
            if et is not None and et >= as_of_n:
                continue
            if ev.mint not in by_mint or (et or as_of_n) < (_event_time(by_mint[ev.mint]) or as_of_n):
                by_mint[ev.mint] = ev
        for ev in by_mint.values():
            ib = parse_payload(ev.raw_payload).get("initialBuy")
            if isinstance(ib, (int, float)) and ib >= 0:
                allocs.append(float(ib) / 1_000_000_000.0 * 100.0)
    fields["creator_token_allocations"] = _field(
        {"n_measured": len(allocs),
         "median_initial_buy_pct": round(median(allocs), 4) if allocs else None,
         "mean_initial_buy_pct": round(sum(allocs) / len(allocs), 4) if allocs else None},
        OBSERVED if allocs else UNKNOWN,
        f"initialBuy in the CREATE payloads of {len(allocs)} of {n_prior} prior "
        f"launches (same derivation as feature_engine dev_buy_pct: initialBuy / "
        f"1e9 * 100); RPC-envelope creates carry no initialBuy field")

    # -- associated wallets (stored relationships known by as_of) --
    rels = (session.query(WalletRelationship)
            .filter((WalletRelationship.wallet_a == creator_wallet)
                    | (WalletRelationship.wallet_b == creator_wallet)).all())
    known = []
    for r in rels:
        first = naive(r.first_observed_at) or naive(r.observed_at)
        if first is not None and first <= as_of_n:
            known.append({
                "wallet": r.wallet_b if r.wallet_a == creator_wallet else r.wallet_a,
                "relationship_type": r.relationship_type,
                "classification": r.classification,
                "confidence": r.confidence,
                "evidence_source": r.evidence_source,
                "first_observed_at": str(first),
                "last_observed_at": str(naive(r.last_observed_at) or naive(r.observed_at)),
            })
    total_rels = session.query(WalletRelationship).count()
    fields["known_associated_wallets"] = _field(
        known, OBSERVED if known else UNKNOWN,
        f"{len(known)} stored wallet_relationships rows involve this creator with "
        f"first evidence at/before as_of (table holds {total_rels} rows)")

    # -- funding relationships --
    total_funding = session.query(FundingEvent).count()
    fund_events = []
    if total_funding:
        rows = (session.query(FundingEvent)
                .filter((FundingEvent.from_wallet == creator_wallet)
                        | (FundingEvent.to_wallet == creator_wallet)).all())
        fund_events = [ev for ev in rows
                       if naive(ev.observed_at) is not None and naive(ev.observed_at) <= as_of_n]
    fields["funding_relationships"] = _field(
        {"count": len(fund_events),
         "counterparties": sorted({(ev.to_wallet if ev.from_wallet == creator_wallet
                                     else ev.from_wallet) for ev in fund_events})},
        OBSERVED if total_funding else UNKNOWN,
        f"funding_events holds {total_funding} rows in total; "
        f"{len(fund_events)} involve this creator at/before as_of"
        + ("" if total_funding else " — no funding ingestion exists (F-57)"))

    # -- repeated coordinated buying --
    fields["repeated_coordinated_buying"] = _unknown(
        "no buy events are stored and bundle observed groupings contain no "
        "per-wallet groupings in stored data, so coordinated buying cannot "
        "be detected from stored data")

    # -- metadata fingerprints (OBSERVED exact matches) --
    own_uris = {}
    own_pairs = {}
    for tok, _ in prior:
        if tok.metadata_uri:
            own_uris.setdefault(tok.metadata_uri, []).append(tok.mint)
        if tok.name and tok.symbol:
            own_pairs.setdefault((tok.name, tok.symbol), []).append(tok.mint)
    cross = []
    uri_set = {u for u, ms in own_uris.items() if ms}
    if uri_set:
        others = (session.query(Token)
                  .filter(Token.metadata_uri.in_(sorted(uri_set)),
                          Token.creator_wallet.isnot(None),
                          Token.creator_wallet != creator_wallet).all())
        by_uri = {}
        for tok in others:
            t = _token_time(tok)
            if t is not None and t < as_of_n:
                by_uri.setdefault(tok.metadata_uri, set()).add(tok.creator_wallet)
        cross = [{"uri": u, "other_creators": sorted(cs)}
                 for u, cs in sorted(by_uri.items())]
    fields["metadata_fingerprints"] = _field(
        {"own_reused_uris": {u: len(ms) for u, ms in own_uris.items() if len(ms) > 1},
         "own_reused_name_symbol": {f"{n}|{s}": len(ms) for (n, s), ms in own_pairs.items()
                                    if len(ms) > 1},
         "cross_creator_uri_links": cross},
        OBSERVED,
        "exact metadata_uri / (name, symbol) matches among this creator's prior "
        "launches, and other creators who used the same URI before as_of")

    # -- associated fee payers --
    fields["associated_fee_payers"] = _unknown(
        "no fee-payer field exists in any stored CREATE payload (0 of the "
        "PumpPortal payloads carry one) and no table stores fee payers; the "
        "transaction parser treats the create instruction's fee payer as the "
        "creator itself for RPC-parsed creates, so no DISTINCT fee payer is "
        "recorded — recovery would need getTransaction lookups by stored "
        "creation signature (new ingestion, out of scope)")

    return {
        "creator_wallet": creator_wallet,
        "as_of": str(as_of_n),
        "prior_launch_count": n_prior,
        "outcome_counts": counts,
        "fields": fields,
    }
