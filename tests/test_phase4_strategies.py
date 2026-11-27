"""Phase 4 strategy-audit tests.

Covers:
- data-availability probes (strategies/availability.py) against empty
  and seeded stores, including probe flips when data appears;
- the DATA SOURCE UNAVAILABLE gate in graduation_dip,
  momentum_confirmation and wallet_following (and its absence when no
  availability info is injected — pre-Phase-4 behaviour preserved);
- F-14: the sniper's suspicious-creator REJECT now matches the
  classification vocabulary classify_creator() actually emits
  ("repeatedly-suspicious"); the old comparison value ("suspicious")
  was dead code;
- F-11 integration: feature_engine exposes largest_bundle_group_size;
- F-12 integration (partial): the runner surfaces DexScreener
  transaction-count series from Phase 3 market_observations columns;
- F-17: strategies/status.py reports real status + decision counts.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    Base, BundleObservation, DeployerMetric, LiquiditySnapshot,
    MarketObservation, StrategyDecision, Token, TokenEvent,
)
from ingestion.provider_manager import build_session_factory
from runner.paper_trader import PaperTrader
from scoring.feature_engine import build_features
from strategies.availability import (
    DATA_SOURCE_UNAVAILABLE, EVALUATING, strategy_availability,
)
from strategies.base_strategy import StrategyContext
from strategies.graduation_dip import GraduationDip
from strategies.launch_sniper import LaunchSniper
from strategies.momentum_confirmation import MomentumConfirmation
from strategies.status import strategy_statuses
from strategies.wallet_following import WalletFollowing

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def ctx(mint="S1", features=None, extra=None, audit=None, when=T0):
    return StrategyContext(mint=mint, decision_time=when,
                           features=features or {}, extra=extra or {},
                           audit=audit)


def dsu_extra(session):
    return {"data_availability": strategy_availability(session)}


def _event(session, event_type, mint="M1", sig="sig1", payload="{}"):
    session.add(TokenEvent(event_id=f"ev-{sig}", mint=mint, signature=sig,
                           event_type=event_type, raw_payload=payload,
                           event_time=T0, observed_at=T0))
    session.commit()


# ---- availability probes ---------------------------------------------------

def test_availability_empty_store(session):
    avail = strategy_availability(session)
    # Nothing observed at all: every strategy lacks something.
    assert avail["wallet_following"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert len(avail["wallet_following"]["missing"]) == 2
    assert avail["momentum_confirmation"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert avail["graduation_dip"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert len(avail["graduation_dip"]["missing"]) == 2
    assert avail["launch_sniper"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert avail["hybrid_adaptive"]["status"] == DATA_SOURCE_UNAVAILABLE


def test_availability_probes_flip_as_data_appears(session):
    _event(session, "CREATE")
    session.add(DeployerMetric(creator_wallet="W1", as_of=T0))
    session.commit()
    avail = strategy_availability(session)
    assert avail["launch_sniper"]["status"] == EVALUATING
    assert avail["hybrid_adaptive"]["status"] == EVALUATING
    # Dip still missing both inputs; momentum still missing the trade stream.
    assert avail["graduation_dip"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert avail["momentum_confirmation"]["status"] == DATA_SOURCE_UNAVAILABLE

    # A lock/burn observation clears only dip's liquidity input.
    session.add(LiquiditySnapshot(mint="M1", locked_pct=100.0,
                                  snapshot_at=T0, source="test"))
    session.commit()
    avail = strategy_availability(session)
    assert avail["graduation_dip"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert len(avail["graduation_dip"]["missing"]) == 1
    assert "per-trade" in avail["graduation_dip"]["missing"][0]

    # A real trade event clears the trade-stream input everywhere —
    # except wallet stats, which still have no producer.
    _event(session, "BUY", sig="sig2", payload='{"side": "buy", "wallet": "W9"}')
    avail = strategy_availability(session)
    assert avail["graduation_dip"]["status"] == EVALUATING
    assert avail["momentum_confirmation"]["status"] == EVALUATING
    assert avail["wallet_following"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert len(avail["wallet_following"]["missing"]) == 1
    assert "risk-adjusted stats" in avail["wallet_following"]["missing"][0]


# ---- DATA SOURCE UNAVAILABLE gates ------------------------------------------

DIP_GOOD = {
    "liquidity_locked_pct": 100.0, "liquidity_burned_pct": 0.0,
    "pool_age_minutes": 30.0, "developer_holdings_pct": 2.0,
    "top10_concentration_pct": 10.0, "largest_bundle_group_size": 3,
    "insider_concentration_pct": 5.0, "high_10m_price": 1.0,
    "current_price": 0.85, "unique_sell_buy_ratio_5m": 1.0,
    "sell_pressure_stabilising": True,
}


def test_graduation_dip_reports_data_unavailable(session):
    d = GraduationDip().evaluate(
        ctx(features=dict(DIP_GOOD), extra=dsu_extra(session)),
        session=session)
    assert d.decision == "WAIT"
    assert d.reason.startswith("DATA SOURCE UNAVAILABLE")
    assert d.metadata["data_status"] == "DATA_SOURCE_UNAVAILABLE"
    row = session.query(StrategyDecision).one()
    assert "DATA SOURCE UNAVAILABLE" in row.reason


def test_graduation_dip_unchanged_without_availability_info(session):
    d = GraduationDip().evaluate(ctx(features=dict(DIP_GOOD)), session=session)
    assert d.decision == "BUY"


def test_momentum_reports_data_unavailable(session):
    good = {"unique_buyers_series": [10, 25, 45],
            "volume_series": [100.0, 200.0, 300.0],
            "buy_sell_imbalance_series": [0.1, 0.3, 0.5],
            "tx_count_series": [50, 60, 70], "price_swing_pct": 5.0,
            "insider_selling_trend": "declining"}
    d = MomentumConfirmation().evaluate(
        ctx(features=good, extra=dsu_extra(session)), session=session)
    assert d.decision == "WAIT"
    assert d.reason.startswith("DATA SOURCE UNAVAILABLE")


def test_wallet_following_reports_data_unavailable(session):
    extra = dsu_extra(session)
    extra["followed_wallet_activity"] = {"wallet": "W9", "side": "BUY",
                                          "mint": "S1"}
    extra["wallet_stats"] = {"W9": {"profit_factor": 2.0,
                                     "max_drawdown_pct": 10.0,
                                     "trade_count": 100,
                                     "unsellable_rate": 0.0}}
    d = WalletFollowing().evaluate(ctx(extra=extra), session=session)
    assert d.decision == "WAIT"
    assert d.reason.startswith("DATA SOURCE UNAVAILABLE")


def test_wallet_following_unchanged_without_availability_info(session):
    extra = {"followed_wallet_activity": {"wallet": "W9", "side": "BUY",
                                          "mint": "S1"},
             "wallet_stats": {"W9": {"profit_factor": 2.0,
                                     "max_drawdown_pct": 10.0,
                                     "trade_count": 100,
                                     "unsellable_rate": 0.0}}}
    d = WalletFollowing().evaluate(ctx(extra=extra), session=session)
    assert d.decision == "BUY"


# ---- F-14: sniper suspicious classification ---------------------------------

SNIPER_GOOD = {
    "mint_authority": "revoked", "freeze_authority": "revoked",
    "dev_buy_pct": 3.0, "creator_initial_allocation": 3.0,
    "deployer_reputation_score": 80.0, "creator_sample_size": 12,
}


def test_sniper_rejects_repeatedly_suspicious_creator(session):
    feats = dict(SNIPER_GOOD, creator_classification="repeatedly-suspicious")
    d = LaunchSniper().evaluate(ctx(features=feats), session=session,
                                horizon_ms=900, variant="balanced")
    assert d.decision == "REJECT"
    assert "repeatedly-suspicious" in d.reason


def test_sniper_old_dead_value_no_longer_compared(session):
    # "suspicious" is a value classify_creator() never emits; the fixed
    # comparison must not fire on it (documents the vocabulary alignment).
    feats = dict(SNIPER_GOOD, creator_classification="suspicious")
    d = LaunchSniper().evaluate(ctx(features=feats), session=session,
                                horizon_ms=900, variant="balanced")
    assert d.decision == "BUY"


# ---- feature integration fixes ----------------------------------------------

def test_feature_engine_exposes_largest_bundle_group_size(session):
    session.add(Token(mint="M1", creator_wallet="W1"))
    session.add(BundleObservation(mint="M1", bundle_wallet_count=7,
                                  observed_at=T0))
    session.commit()
    built = build_features(session, "M1", as_of=T0, commit=False)
    assert built["features"]["bundle_wallet_count"] == 7
    assert built["features"]["largest_bundle_group_size"] == 7


def _trader(tmp_path):
    sf = build_session_factory(tmp_path / "runner.db")
    return PaperTrader(session_factory=sf, enable_ingestion=False,
                       enable_dexscreener=False,
                       export_dir=tmp_path / "exports",
                       controls_path=tmp_path / "halt.json"), sf


def test_runner_surfaces_txn_count_series(tmp_path):
    trader, sf = _trader(tmp_path)
    session = sf()
    try:
        for i, (b, s) in enumerate([(10, 5), (20, 5), (30, 10)]):
            session.add(MarketObservation(
                mint="M1", mark_price=1.0e-7, volume=100.0,
                txns_h1_buys=b, txns_h1_sells=s,
                observed_at=T0 + timedelta(minutes=i), source="test"))
        session.commit()
        features = {}
        trader._augment_features(session, "M1", features,
                                 T0 + timedelta(minutes=5))
    finally:
        session.close()
    assert features["tx_count_series"] == [15, 25, 40]
    assert features["buy_sell_imbalance_series"] == [
        round(5 / 15, 4), round(15 / 25, 4), round(20 / 40, 4)]


def test_runner_injects_data_availability(tmp_path):
    trader, sf = _trader(tmp_path)
    session = sf()
    try:
        context = trader._build_context(session, "M1", T0)
    finally:
        session.close()
    avail = context.extra["data_availability"]
    assert avail["wallet_following"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert avail["momentum_confirmation"]["status"] == DATA_SOURCE_UNAVAILABLE


# ---- F-17: real strategy status ----------------------------------------------

def test_strategy_statuses_are_real(session):
    _event(session, "CREATE")
    session.add(DeployerMetric(creator_wallet="W1", as_of=T0))
    session.add(StrategyDecision(strategy="launch_sniper", mint="M1",
                                 decision="BUY", reason="x", confidence=0.5,
                                 decided_at=T0))
    session.add(StrategyDecision(strategy="launch_sniper", mint="M2",
                                 decision="REJECT", reason="y",
                                 confidence=0.0, decided_at=T0))
    session.commit()
    statuses = {s["id"]: s for s in strategy_statuses(session)}
    assert len(statuses) == 5
    assert statuses["launch_sniper"]["status"] == EVALUATING
    assert statuses["launch_sniper"]["decisions_total"] == 2
    assert statuses["launch_sniper"]["buy_decisions_total"] == 1
    assert statuses["launch_sniper"]["last_decision_at"] is not None
    assert statuses["wallet_following"]["status"] == DATA_SOURCE_UNAVAILABLE
    assert statuses["wallet_following"]["missing_data"]
    assert all(s["status"] != "not_started" for s in statuses.values())
