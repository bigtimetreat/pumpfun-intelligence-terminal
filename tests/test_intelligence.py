"""Phase 3 intelligence tests — synthetic fixtures only."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    Base, BundleObservation, FundingEvent, Token, TokenEvent, Wallet, WalletRelationship,
)
from intelligence.bundle_detector import analyze_bundle
from intelligence.deployer_analyzer import compute_and_store, metrics_as_of
from intelligence.funding_analyzer import analyze_funding
from intelligence.insider_detector import insider_analysis
from intelligence.token_history import token_timeline
from intelligence.wallet_graph import WalletGraph

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _token(session, mint, creator, when, status="CREATED", slot=100):
    session.add(Token(mint=mint, creator_wallet=creator, name=mint, symbol="T",
                      creation_signature=f"sig-{mint}", slot=slot, block_time=when, status=status))


def test_deployer_metrics_and_point_in_time(session):
    # 4 launches before T0+1d: 2 graduated (MIGRATION events stored
    # before the as_of), 1 with a FAILED status, 1 created; 1 future
    # launch. Phase 6 semantics: as-of graduation is evidenced by the
    # MIGRATION event, NOT the token's current status (F-46 — the old
    # version of this test seeded statuses only and thereby encoded
    # the leak); a current FAILED status has no timestamp, so as-of
    # failure is 0 and the untimeable count is reported separately.
    _token(session, "M1", "CreatorA", T0, status="GRADUATED")
    _token(session, "M2", "CreatorA", T0 + timedelta(hours=1), status="PUMPSWAP_ACTIVE")
    _token(session, "M3", "CreatorA", T0 + timedelta(hours=2), status="FAILED_OR_UNAVAILABLE")
    _token(session, "M4", "CreatorA", T0 + timedelta(hours=3), status="CREATED")
    _token(session, "M5", "CreatorA", T0 + timedelta(days=10), status="GRADUATED")
    session.add_all([
        TokenEvent(event_id="mig1", mint="M1", signature="mig-sig-1",
                   event_type="MIGRATION", observed_at=T0 + timedelta(hours=5)),
        TokenEvent(event_id="mig2", mint="M2", signature="mig-sig-2",
                   event_type="MIGRATION", observed_at=T0 + timedelta(hours=6)),
    ])
    session.commit()

    m = metrics_as_of(session, "CreatorA", as_of=T0 + timedelta(days=1))
    assert m.total_launches == 4 and m.sample_size == 4
    assert m.graduation_rate == 0.5
    assert m.failed_fraction == 0.0
    assert m.survival_rate == 1.0
    assert m.extra["untimeable_failed_status"] == 1
    assert m.classification == "established-favourable"
    assert 0.0 <= m.deployer_reputation_score <= 100.0

    early = metrics_as_of(session, "CreatorA", as_of=T0 + timedelta(minutes=30))
    assert early.total_launches == 1 and early.classification == "new"

    stored = compute_and_store(session, "CreatorA", as_of=T0 + timedelta(days=1))
    assert stored.total_launches == 4
    from backend.database.schema import DeployerMetric
    assert session.query(DeployerMetric).count() == 1


def test_funding_and_wallet_graph(session):
    session.add_all([
        FundingEvent(signature="f1", from_wallet="Source1", to_wallet="W1", amount_sol=1.0, source="test"),
        FundingEvent(signature="f2", from_wallet="Source1", to_wallet="W2", amount_sol=1.0, source="test"),
        FundingEvent(signature="f3", from_wallet="Source1", to_wallet="W1", amount_sol=0.5, source="test"),
    ])
    session.commit()
    summary = analyze_funding(session)
    assert summary["shared_funding_source"] >= 1
    rels = session.query(WalletRelationship).all()
    assert rels and all(r.evidence_source for r in rels)
    shared = [r for r in rels if r.relationship_type == "shared_funding_source"]
    assert {shared[0].wallet_a, shared[0].wallet_b} == {"W1", "W2"}

    graph = WalletGraph.build_from_db(session, min_confidence=0.5)
    assert "W2" in graph.related_wallets("W1")  # potentially related via shared funding
    assert {"W1", "W2", "Source1"} <= set(graph.cluster_of("W1"))
    ev = graph.edge_evidence("W1", "W2")
    assert ev and "same person" not in str(ev.get("description", "")).lower().replace("not asserted", "")
    assert graph.clusters(min_confidence=0.99) == [] or all(
        len(c) >= 2 for c in graph.clusters(min_confidence=0.99))


def test_bundle_detector_observed_vs_inferred(session):
    _token(session, "MB", "CreatorB", T0, slot=500)
    payload = lambda w, a: json.dumps({"wallet": w, "allocation_pct": a})
    session.add_all([
        TokenEvent(event_id="e1", mint="MB", signature="s1", event_type="CREATE", slot=500,
                   event_time=T0, raw_payload=payload("CreatorB", 0.10)),
        TokenEvent(event_id="e2", mint="MB", signature="s2", event_type="BUY", slot=500,
                   event_time=T0, raw_payload=payload("Buyer1", 0.20)),
        TokenEvent(event_id="e3", mint="MB", signature="s3", event_type="BUY", slot=501,
                   event_time=T0, raw_payload=payload("Buyer2", 0.05)),
        TokenEvent(event_id="e4", mint="MB", signature="s4", event_type="BUY", slot=510,
                   event_time=T0, raw_payload=payload("LateBuyer", 0.30)),
    ])
    session.add(Wallet(address="Buyer1", is_fresh=1))
    session.commit()
    res = analyze_bundle(session, "MB")
    assert res["bundle_wallet_count"] == 2  # LateBuyer is outside creation+adjacent window
    assert res["estimated_bundle_concentration"] == 0.25
    assert res["creator_initial_allocation"] == 0.10
    assert res["fresh_wallet_percentage"] == pytest.approx(1 / 3, abs=1e-3)
    obs = session.query(BundleObservation).first()
    observed = json.loads(obs.observed_grouping)
    inferred = json.loads(obs.inferred_relationship)
    assert len(observed["transactions"]) == 3
    assert inferred["jito_bundle_assumed"] is False
    assert "NOT assumed" in obs.calculation_method

    insider = insider_analysis(session, "MB")
    assert insider["insider_concentration"] == 0.25


def test_token_history(session):
    _token(session, "MH", "CreatorC", T0)
    session.add(TokenEvent(event_id="h1", mint="MH", signature="hs1", event_type="CREATE",
                           slot=100, event_time=T0))
    session.commit()
    hist = token_timeline(session, "MH")
    assert hist["found"] and len(hist["timeline"]) == 2
