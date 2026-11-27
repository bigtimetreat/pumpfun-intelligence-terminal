"""Phase 6 deployer-intelligence tests — synthetic fixtures only.

Pins the as-of contract: profiles and metrics for time T are built
ONLY from evidence timestamped at/before T. Several tests here fail
against the pre-Phase-6 code by design (they encode the F-46/F-27/F-28
leaks): graduation read from a token's CURRENT status, suspicious
launches counted over unfiltered bundle rows, stored metrics with
as_of NULL, insider analysis writing back during a read.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    Base, BundleObservation, FundingEvent, MarketStateSnapshot, Token,
    TokenEvent, WalletRelationship,
)
from intelligence.deployer_analyzer import compute_and_store, metrics_as_of
from intelligence.deployer_profile import profile_as_of
from intelligence.funding_analyzer import analyze_funding
from intelligence.insider_detector import insider_analysis
from intelligence.relationship_builder import build_metadata_relationships
from scoring.feature_engine import build_features

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _token(session, mint, creator, when, status="CREATED", uri=None,
           name=None, symbol=None):
    session.add(Token(mint=mint, creator_wallet=creator, name=name or mint,
                      symbol=symbol or "T", metadata_uri=uri,
                      creation_signature=f"sig-{mint}", block_time=when,
                      status=status))


def _event(session, mint, sig, etype, when=None, payload=None):
    session.add(TokenEvent(event_id=f"e-{sig}", mint=mint, signature=sig,
                           event_type=etype, observed_at=when,
                           raw_payload=json.dumps(payload) if payload else None))


def _snap(session, mint, when, price):
    session.add(MarketStateSnapshot(mint=mint, venue="curve",
                                    spot_price_sol=price, exported_at=when))


# ---------------------------------------------------------------- F-46

def test_graduation_needs_event_not_current_status(session):
    _token(session, "G1", "CG", T0, status="GRADUATED")  # status says graduated NOW
    _event(session, "G1", "mig-g1", "MIGRATION", T0 + timedelta(hours=5))
    session.commit()
    before = metrics_as_of(session, "CG", as_of=T0 + timedelta(hours=2))
    assert before.graduation_rate == 0.0  # migration is future at this as_of
    after = metrics_as_of(session, "CG", as_of=T0 + timedelta(hours=6))
    assert after.graduation_rate == 1.0


def test_graduation_counts_event_even_if_status_lags(session):
    _token(session, "G2", "CG2", T0, status="CREATED")
    _event(session, "G2", "mig-g2", "MIGRATION", T0 + timedelta(hours=1))
    session.commit()
    m = metrics_as_of(session, "CG2", as_of=T0 + timedelta(hours=2))
    assert m.graduation_rate == 1.0


def test_null_time_event_cannot_prove_as_of(session):
    _token(session, "G3", "CG3", T0, status="GRADUATED")
    _event(session, "G3", "mig-g3", "MIGRATION", None)  # no timestamp at all
    session.commit()
    m = metrics_as_of(session, "CG3", as_of=T0 + timedelta(hours=2))
    assert m.graduation_rate == 0.0
    now = metrics_as_of(session, "CG3")  # as_of=None: current-state semantics
    assert now.graduation_rate == 1.0


def test_suspicious_launches_filtered_by_as_of(session):
    _token(session, "S1", "CS", T0)
    session.add(BundleObservation(
        mint="S1", estimated_bundle_concentration=0.9,
        observed_at=T0 + timedelta(hours=10)))
    session.commit()
    early = metrics_as_of(session, "CS", as_of=T0 + timedelta(hours=1))
    assert early.suspicious_launches == 0
    assert early.historical_insider_concentration is None
    late = metrics_as_of(session, "CS", as_of=T0 + timedelta(hours=11))
    assert late.suspicious_launches == 1
    assert late.historical_insider_concentration == 0.9


# ---------------------------------------------------------------- F-27

def test_compute_and_store_stamps_as_of_and_dedupes(session):
    _token(session, "D1", "CD", T0)
    session.commit()
    compute_and_store(session, "CD")
    compute_and_store(session, "CD")
    from backend.database.schema import DeployerMetric
    rows = session.query(DeployerMetric).all()
    assert rows and all(r.as_of is not None for r in rows)
    compute_and_store(session, "CD", as_of=T0 + timedelta(days=1))
    compute_and_store(session, "CD", as_of=T0 + timedelta(days=1))
    stamped = [r for r in session.query(DeployerMetric).all()
               if r.as_of == (T0 + timedelta(days=1)).replace(tzinfo=None)]
    assert len(stamped) == 1  # same (creator, as_of) updated, not duplicated


def test_compute_and_store_seen_window_bounded(session):
    _token(session, "D2", "CD2", T0)
    _token(session, "D3", "CD2", T0 + timedelta(days=10))
    session.commit()
    m = compute_and_store(session, "CD2", as_of=T0 + timedelta(days=1))
    assert m.total_launches == 1
    from backend.database.schema import Creator
    creator = session.query(Creator).filter(Creator.wallet == "CD2").one()
    assert creator.last_seen_at.replace(tzinfo=None) == T0.replace(tzinfo=None)


# ---------------------------------------------------------------- F-28

def test_insider_analysis_respects_as_of_and_never_writes(session):
    _token(session, "I1", "CI", T0)
    session.add(BundleObservation(
        mint="I1", estimated_bundle_concentration=0.7,
        observed_at=T0 + timedelta(hours=10)))
    session.commit()
    assert insider_analysis(session, "I1", as_of=T0 + timedelta(hours=1))[
        "insider_concentration"] is None
    assert insider_analysis(session, "I1", as_of=T0 + timedelta(hours=11))[
        "insider_concentration"] == 0.7

    _event(session, "I1", "sell-1", "SELL", T0 + timedelta(hours=1),
           payload={"wallet": "CI", "side": "sell"})
    session.commit()
    res = insider_analysis(session, "I1")
    assert res["insider_sell_pressure"] == 1.0
    session.expire_all()
    stored = session.query(BundleObservation).filter(
        BundleObservation.mint == "I1").one()
    assert stored.insider_sell_pressure is None  # analysis must not mutate evidence


# ------------------------------------------------------------- profiles

def test_profile_launch_counts_and_windows(session):
    c = "CP"
    _token(session, "P1", c, T0 - timedelta(hours=30))
    _token(session, "P2", c, T0 - timedelta(hours=2))
    _token(session, "P3", c, T0 - timedelta(minutes=30))
    _token(session, "P4", c, T0)  # the evaluated launch itself: excluded
    _token(session, "PX", "OTHER", T0 - timedelta(minutes=10))
    session.commit()
    prof = profile_as_of(session, c, T0)
    f = prof["fields"]
    assert f["previous_launches"]["value"] == 3
    assert f["launches_last_1h"]["value"] == 1
    assert f["launches_last_24h"]["value"] == 2
    assert f["previous_launches"]["data_class"] == "CONFIRMED"


def test_profile_outcomes_and_no_future_contamination(session):
    c = "CQ"
    _token(session, "QA", c, T0 - timedelta(hours=3))
    _event(session, "QA", "mig-qa", "MIGRATION", T0 - timedelta(hours=1))
    _token(session, "QB", c, T0 - timedelta(hours=2))
    _event(session, "QB", "mig-qb", "MIGRATION", T0 + timedelta(hours=2))  # future
    _snap(session, "QB", T0 - timedelta(hours=1, minutes=50), 1.0)
    _snap(session, "QB", T0 - timedelta(minutes=30), 1.0)
    session.commit()
    first = profile_as_of(session, c, T0)
    assert first["outcome_counts"].get("GRADUATED") == 1
    assert first["outcome_counts"].get("SURVIVED") == 1
    assert first["fields"]["graduation_rate"]["value"] == 0.5

    # Everything below happens AFTER T0 and must not change the profile.
    _token(session, "QC", c, T0 + timedelta(hours=1))
    _event(session, "QB", "mig-qb2", "MIGRATION", T0 + timedelta(hours=3))
    _snap(session, "QB", T0 + timedelta(minutes=30), 0.0)
    session.commit()
    second = profile_as_of(session, c, T0)
    values = lambda p: (p["outcome_counts"], p["prior_launch_count"],
                        {k: (v["value"], v["data_class"])
                         for k, v in p["fields"].items()})
    assert values(second) == values(first)


def test_profile_collapse_rug_survived_unknown_labels(session):
    c = "CR"
    _token(session, "RA", c, T0 - timedelta(hours=6))
    _snap(session, "RA", T0 - timedelta(hours=6, minutes=-10), 1.0)
    _snap(session, "RA", T0 - timedelta(hours=4), 2.0)
    _snap(session, "RA", T0 - timedelta(hours=1), 0.03)   # 1.5% of peak -> RUG
    _token(session, "RB", c, T0 - timedelta(hours=6))
    _snap(session, "RB", T0 - timedelta(hours=5, minutes=50), 1.0)
    _snap(session, "RB", T0 - timedelta(hours=1), 0.1)    # 10% of peak -> COLLAPSED
    _token(session, "RC", c, T0 - timedelta(hours=6))
    _snap(session, "RC", T0 - timedelta(hours=5, minutes=50), 1.0)
    _snap(session, "RC", T0 - timedelta(hours=1), 0.9)    # SURVIVED
    _token(session, "RD", c, T0 - timedelta(hours=6))
    _snap(session, "RD", T0 - timedelta(hours=1), 1.0)    # single snapshot -> UNKNOWN
    session.commit()
    prof = profile_as_of(session, c, T0)
    counts = prof["outcome_counts"]
    assert counts.get("RUG") == 1 and counts.get("COLLAPSED") == 1
    assert counts.get("SURVIVED") == 1 and counts.get("UNKNOWN") == 1
    assert prof["fields"]["rug_outcomes"]["value"]["count"] == 1
    assert prof["fields"]["rug_outcomes"]["data_class"] == "INFERRED"


def test_profile_sell_fields_are_unknown_never_zero(session):
    _token(session, "U1", "CU", T0 - timedelta(hours=1))
    session.commit()
    f = profile_as_of(session, "CU", T0)["fields"]
    for name in ("early_sell_rate", "median_time_to_first_sell",
                 "median_time_to_major_sell", "historical_selling_behaviour",
                 "repeated_coordinated_buying", "associated_fee_payers"):
        assert f[name]["value"] is None, name
        assert f[name]["data_class"] == "UNKNOWN", name


def test_profile_allocations_from_create_payloads(session):
    c = "CA"
    _token(session, "A1", c, T0 - timedelta(hours=3))
    _event(session, "A1", "c-a1", "CREATE", T0 - timedelta(hours=3),
           payload={"initialBuy": 50_000_000, "txType": "create"})
    _token(session, "A2", c, T0 - timedelta(hours=2))
    _event(session, "A2", "c-a2", "CREATE", T0 - timedelta(hours=2),
           payload={"initialBuy": 150_000_000, "txType": "create"})
    _token(session, "A3", c, T0 - timedelta(hours=1))
    _event(session, "A3", "c-a3", "CREATE", T0 - timedelta(hours=1),
           payload={"jsonrpc": "2.0", "method": "logsNotification"})  # no initialBuy
    session.commit()
    alloc = profile_as_of(session, c, T0)["fields"]["creator_token_allocations"]
    assert alloc["data_class"] == "OBSERVED"
    assert alloc["value"]["n_measured"] == 2
    assert alloc["value"]["median_initial_buy_pct"] == 10.0


# ---------------------------------------------------------- relationships

def test_relationship_builder_classification(session):
    _token(session, "TA", "WA", T0, uri="uri-x", name="Foo", symbol="FOO")
    _token(session, "TB", "WB", T0 + timedelta(hours=1), uri="uri-x",
           name="Foo", symbol="FOO")
    for i, w in enumerate(("WC", "WD", "WE")):
        _token(session, f"T{w}", w, T0 + timedelta(hours=2), uri="uri-y",
               name=f"N{i}", symbol=f"S{i}")
    _token(session, "TF", "WF", T0, uri="uri-f", name="Same", symbol="SAME")
    _token(session, "TG", "WG", T0, uri="uri-g", name="Same", symbol="SAME")
    for i in range(11):  # public template URI: >10 creators -> no pairs
        _token(session, f"TT{i}", f"WT{i}", T0, uri="uri-big",
               name="Big", symbol="BIG")
    session.commit()
    summary = build_metadata_relationships(session)
    rels = session.query(WalletRelationship).all()
    strong = [r for r in rels if r.classification == "STRONG INFERENCE"]
    weak = [r for r in rels if r.classification == "WEAK INFERENCE"]
    assert len(strong) == 1 and {strong[0].wallet_a, strong[0].wallet_b} == {"WA", "WB"}
    assert strong[0].relationship_type == "shared_metadata_identity"
    assert strong[0].first_observed_at is not None
    assert strong[0].last_observed_at is not None
    assert strong[0].evidence_source == "metadata_fingerprint"
    assert len(weak) == 3  # WC-WD, WC-WE, WD-WE
    assert all(r.relationship_type == "shared_metadata_uri" for r in weak)
    assert not [r for r in rels if "WF" in (r.wallet_a, r.wallet_b)
                or "WG" in (r.wallet_a, r.wallet_b)]  # name/symbol alone: no rows
    assert summary["uris_excluded_template"] == 1
    assert summary["strong"] == 1 and summary["weak"] == 3


def test_funding_relationships_carry_phase6_classes(session):
    session.add_all([
        FundingEvent(signature="f1", from_wallet="Src", to_wallet="W1",
                     amount_sol=1.0, source="test", observed_at=T0),
        FundingEvent(signature="f2", from_wallet="Src", to_wallet="W2",
                     amount_sol=1.0, source="test",
                     observed_at=T0 + timedelta(hours=1)),
        FundingEvent(signature="f3", from_wallet="Src", to_wallet="W1",
                     amount_sol=0.5, source="test",
                     observed_at=T0 + timedelta(hours=2)),
    ])
    session.commit()
    analyze_funding(session)
    rels = session.query(WalletRelationship).all()
    by_type = {r.relationship_type: r for r in rels}
    assert by_type["repeated_funding_sequence"].classification == "CONFIRMED LINK"
    assert by_type["direct_funding"].classification == "CONFIRMED LINK"
    shared = by_type["shared_funding_source"]
    assert shared.classification == "WEAK INFERENCE"  # common funding != ownership
    assert shared.first_observed_at is not None
    assert all(r.first_observed_at is not None for r in rels)


# -------------------------------------------------------------- features

def test_feature_engine_surfaces_survival_and_frequency(session):
    _token(session, "F1", "CF6", T0 - timedelta(hours=2))
    _token(session, "F2", "CF6", T0)
    session.commit()
    out = build_features(session, "F2", as_of=T0 + timedelta(minutes=1))
    feats = out["features"]
    assert "historical_survival_rate" in feats
    assert "deployer_launches_24h" in feats
    assert "deployer_launches_7d" in feats
    assert feats["deployer_launches_24h"] == 2
