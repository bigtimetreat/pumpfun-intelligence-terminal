"""Phase 3 auditor tests — missing data is UNKNOWN, never PASS."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    AuditResult, AuthoritySnapshot, Base, HolderSnapshot, LiquiditySnapshot, Token,
)
from auditor import mint_authority, token_safety

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def test_unknown_when_snapshots_missing(session):
    session.add(Token(mint="MX", creator_wallet="C1", creation_signature="sig-x", status="CREATED"))
    session.commit()
    res = token_safety.audit_token(session, "MX")
    statuses = {c["check_name"]: c["status"] for c in res["checks"]}
    assert statuses["mint_authority"] == "UNKNOWN"
    assert all(s == "UNKNOWN" for s in statuses.values())
    assert res["overall_classification"] == "INSUFFICIENT_DATA"
    assert session.query(AuditResult).count() == len(res["checks"])


def test_fail_when_mint_authority_active(session):
    session.add(Token(mint="MY", creator_wallet="C1", creation_signature="sig-y", status="CREATED"))
    session.add(AuthoritySnapshot(mint="MY", mint_authority="active", freeze_authority="revoked",
                                  snapshot_at=T0, source="test"))
    session.commit()
    single = mint_authority.check(session, "MY")
    assert single["status"] == "FAIL"
    res = token_safety.audit_token(session, "MY")
    assert res["overall_classification"] == "REJECTED"


def test_safe_for_research_when_all_pass(session):
    import json
    from backend.database.schema import BundleObservation
    session.add(Token(mint="MZ", creator_wallet="C1", creation_signature="sig-z", status="CREATED"))
    session.add(AuthoritySnapshot(mint="MZ", mint_authority="revoked", freeze_authority="revoked",
                                  snapshot_at=T0, source="test"))
    session.add(HolderSnapshot(mint="MZ", holder_count=100, top10_concentration_pct=10.0,
                               developer_holdings_pct=1.0, snapshot_at=T0,
                               raw_payload=json.dumps({"suspicious_delegate_count": 0})))
    session.add(LiquiditySnapshot(mint="MZ", liquidity_sol=50.0, locked_pct=100.0, burned_pct=0.0,
                                  pool_age_minutes=60.0, snapshot_at=T0, source="test"))
    session.add(BundleObservation(mint="MZ", slot=1, bundle_wallet_count=2,
                                  estimated_bundle_concentration=0.05, observed_at=T0))
    session.commit()
    res = token_safety.audit_token(session, "MZ")
    assert all(c["status"] == "PASS" for c in res["checks"]), res["checks"]
    assert res["overall_classification"] == "SAFE_FOR_RESEARCH"


def test_liquidity_observed_balance_only_is_not_pass(session):
    from auditor import liquidity_auditor
    session.add(LiquiditySnapshot(mint="ML", liquidity_sol=10.0, snapshot_at=T0, source="test"))
    session.commit()
    res = liquidity_auditor.check(session, "ML")
    assert res["status"] == "WARNING"  # merely observed balance, locked/burned unverified
