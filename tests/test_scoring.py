"""Phase 3 scoring tests."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import Base, FeatureSnapshot, HolderSnapshot, Token
from scoring.calibration import reliability_bins
from scoring.feature_engine import build_features
from scoring.launch_score import launch_score
from scoring.probability_model import predict

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

FEATURES = {
    "deployer_reputation_score": 80.0, "mint_authority": "revoked",
    "top10_concentration_pct": 10.0, "insider_concentration": 0.05,
    "liquidity_locked_pct": 100.0, "liquidity_burned_pct": 0.0,
    "developer_holdings_pct": 2.0, "unique_buyers": 10,
    "buy_sell_imbalance": 0.5, "liquidity_sol": 50.0, "price_change": 0.1,
}


def test_launch_score_deterministic():
    a = launch_score(dict(FEATURES))
    b = launch_score(dict(FEATURES))
    assert a["launch_score"] == b["launch_score"]
    assert 0.0 <= a["launch_score"] <= 100.0
    assert set(a["benchmark"]) >= {"ALIVE", "ORGANIC", "FLUSH", "NOT_CHASING"}
    assert a["benchmark"]["ALIVE"] == "PASS"


def test_launch_score_missing_features_neutral_not_good():
    empty = launch_score({})
    assert empty["missing_features"]
    assert empty["launch_score"] == pytest.approx(50.0)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def test_feature_engine_point_in_time(session):
    session.add(Token(mint="MF", creator_wallet="CF", creation_signature="sig-f",
                      block_time=T0, status="CREATED"))
    session.add(HolderSnapshot(mint="MF", top10_concentration_pct=20.0,
                               developer_holdings_pct=3.0, snapshot_at=T0 + timedelta(hours=1)))
    session.add(HolderSnapshot(mint="MF", top10_concentration_pct=90.0,
                               developer_holdings_pct=40.0, snapshot_at=T0 + timedelta(days=5)))
    session.commit()
    out = build_features(session, "MF", as_of=T0 + timedelta(hours=2))
    assert out["features"]["top10_concentration_pct"] == 20.0  # future snapshot excluded
    assert "top10_concentration_pct" in out["feature_available_at"]
    assert session.query(FeatureSnapshot).count() == 1


def test_probability_model_insufficient_data(session):
    session.add(Token(mint="MP", creator_wallet="CP", creation_signature="sig-p", status="CREATED"))
    session.commit()
    res = predict(session, mint="MP")
    assert res["status"] == "INSUFFICIENT_DATA" and res["probability"] is None


def test_reliability_bins():
    bins = reliability_bins([0.1, 0.2, 0.9], [0, 0, 1], n_bins=10)
    assert bins and sum(b["count"] for b in bins) == 3
    assert reliability_bins([], []) == []
