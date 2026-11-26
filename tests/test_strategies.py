"""Phase 4 strategy tests — seeded contexts, deterministic decisions."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import Base, StrategyDecision
from strategies.base_strategy import StrategyContext
from strategies.graduation_dip import GraduationDip
from strategies.hybrid_adaptive import HybridAdaptive
from strategies.launch_sniper import (ALLOWED_FEATURES, FORBIDDEN_FEATURES,
                                      LaunchSniper)
from strategies.momentum_confirmation import MomentumConfirmation
from strategies.wallet_following import WalletFollowing, rank_wallets

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def ctx(mint="S1", features=None, extra=None, audit=None, when=T0, available=None):
    return StrategyContext(mint=mint, decision_time=when, features=features or {},
                           feature_available_at=available or {}, audit=audit,
                           extra=extra or {})


# ---- Strategy A: launch sniper ---------------------------------------------

class TrackingDict(dict):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.accessed = set()

    def get(self, key, default=None):
        self.accessed.add(key)
        return super().get(key, default)

    def __contains__(self, key):
        self.accessed.add(key)
        return super().__contains__(key)


SNIPER_GOOD = {
    "mint_authority": "revoked", "freeze_authority": "revoked",
    "dev_buy_pct": 3.0, "creator_initial_allocation": 3.0,
    "deployer_reputation_score": 80.0, "creator_sample_size": 12,
    "creator_classification": "established",
    # Forbidden bait: terrible values that must never be read at 900ms.
    "top10_concentration_pct": 99.0, "unique_buyers": 0, "volume": 0.0,
    "buy_sell_imbalance": -1.0, "holder_count": 1,
}


def test_sniper_buys_on_slot0_facts(session):
    d = LaunchSniper().evaluate(ctx(features=dict(SNIPER_GOOD)), session=session,
                                horizon_ms=900, variant="balanced")
    assert d.decision == "BUY" and d.reason and d.variant == "balanced"
    assert d.metadata["horizon_ms"] == 900
    assert session.query(StrategyDecision).count() == 1


def test_sniper_whitelist_never_reads_forbidden_features():
    features = TrackingDict(SNIPER_GOOD)
    LaunchSniper().evaluate(ctx(features=features), horizon_ms=200, variant="balanced")
    assert features.accessed <= ALLOWED_FEATURES
    assert not (features.accessed & FORBIDDEN_FEATURES)


def test_sniper_rejects_active_authority_and_strict_unknown_creator(session):
    bad = dict(SNIPER_GOOD, mint_authority="active")
    d = LaunchSniper().evaluate(ctx(features=bad), session=session)
    assert d.decision == "REJECT" and "authority" in d.reason
    unknown = {"mint_authority": "revoked", "freeze_authority": "revoked", "dev_buy_pct": 1.0}
    d2 = LaunchSniper().evaluate(ctx(features=unknown), session=session, variant="strict")
    assert d2.decision == "REJECT" and "unknown creator" in d2.reason
    assert session.query(StrategyDecision).count() == 2  # rejects are persisted too


# ---- Strategy B: graduation dip ---------------------------------------------

DIP_GOOD = {
    "liquidity_locked_pct": 100.0, "liquidity_burned_pct": 0.0,
    "pool_age_minutes": 30.0, "developer_holdings_pct": 2.0,
    "top10_concentration_pct": 10.0, "largest_bundle_group_size": 3,
    "insider_concentration_pct": 5.0, "high_10m_price": 1.0,
    "current_price": 0.85, "unique_sell_buy_ratio_5m": 1.0,
    "sell_pressure_stabilising": True,
}


def test_graduation_dip_buys_valid_dip(session):
    d = GraduationDip().evaluate(ctx(features=dict(DIP_GOOD)), session=session)
    assert d.decision == "BUY" and d.reason


def test_graduation_dip_rejects_unknown_liquidity_security(session):
    feats = dict(DIP_GOOD, liquidity_locked_pct=None, liquidity_burned_pct=None)
    feats = {k: v for k, v in feats.items() if v is not None}
    d = GraduationDip().evaluate(ctx(features=feats), session=session)
    assert d.decision == "REJECT" and "UNKNOWN" in d.reason


def test_graduation_dip_rejects_crash_and_waits_without_stabilisation(session):
    crash = dict(DIP_GOOD, current_price=0.50)  # 50% decline: not a dip
    d = GraduationDip().evaluate(ctx(features=crash), session=session)
    assert d.decision == "REJECT"
    falling = dict(DIP_GOOD, sell_pressure_stabilising=False)
    d2 = GraduationDip().evaluate(ctx(features=falling), session=session)
    assert d2.decision == "WAIT" and "stabilising" in d2.reason


# ---- Strategy C: momentum confirmation ---------------------------------------

MOMENTUM_GOOD = {
    "unique_buyers_series": [10, 25, 45, 60], "volume_series": [1.0, 2.0, 3.0, 4.0],
    "buy_sell_imbalance_series": [0.1, 0.3, 0.5], "tx_count_series": [10, 12, 15],
    "price_swing_pct": 10.0, "insider_selling_trend": "declining",
}


def test_momentum_buys_on_confirmed_buying(session):
    d = MomentumConfirmation().evaluate(ctx(features=dict(MOMENTUM_GOOD)), session=session)
    assert d.decision == "BUY" and d.reason


def test_momentum_rejects_volume_without_buyer_diversity(session):
    wash = dict(MOMENTUM_GOOD, unique_buyers_series=[50, 50, 49, 50])
    d = MomentumConfirmation().evaluate(ctx(features=wash), session=session)
    assert d.decision == "REJECT" and "volume" in d.reason


# ---- Strategy D: hybrid adaptive ----------------------------------------------

def test_hybrid_enters_immediately_for_strong_creator(session):
    feats = {"mint_authority": "revoked", "freeze_authority": "revoked",
             "deployer_reputation_score": 85.0, "dev_buy_pct": 2.0}
    d = HybridAdaptive().evaluate(ctx(features=feats), session=session)
    assert d.decision == "BUY" and d.metadata["mode"] == "enter_immediately"


def test_hybrid_waits_for_weak_creator(session):
    feats = {"deployer_reputation_score": 20.0, "dev_buy_pct": 2.0}
    d = HybridAdaptive().evaluate(ctx(features=feats), session=session)
    assert d.decision == "WAIT" and d.metadata["mode"] == "wait_slots"


def test_hybrid_cannot_see_future_features(session):
    # A terrible top-10 value that only becomes available AFTER decision
    # time must be invisible: no reject may be based on it.
    feats = {"deployer_reputation_score": 85.0, "dev_buy_pct": 2.0,
             "top10_concentration_pct": 99.0}
    available = {"top10_concentration_pct": T0 + timedelta(minutes=10)}
    d = HybridAdaptive().evaluate(ctx(features=feats, available=available), session=session)
    assert d.decision == "BUY"


# ---- Strategy E: wallet following ----------------------------------------------

WALLET_GOOD = {"profit_factor": 2.0, "max_drawdown_pct": 20.0, "trade_count": 120,
               "unsellable_rate": 0.05, "win_rate": 0.45, "realized_pnl_sol": 30.0}


def _wallet_ctx(stats, side="BUY"):
    return ctx(extra={"followed_wallet_activity": {"wallet": "W1", "side": side, "mint": "S1"},
                      "wallet_stats": {"W1": stats}})


def test_wallet_following_buys_behind_qualified_wallet(session):
    d = WalletFollowing().evaluate(_wallet_ctx(dict(WALLET_GOOD)), session=session)
    assert d.decision == "BUY" and "risk-adjusted" in d.reason


def test_wallet_following_rejects_recent_pnl_without_risk_adjustment(session):
    lucky = {"profit_factor": 0.9, "max_drawdown_pct": 80.0, "trade_count": 400,
             "unsellable_rate": 0.5, "realized_pnl_sol": 999.0}  # huge recent PnL, bad risk stats
    d = WalletFollowing().evaluate(_wallet_ctx(lucky), session=session)
    assert d.decision == "REJECT" and "evidence bar" in d.reason


def test_wallet_following_no_qualified_wallet_no_trade(session):
    d = WalletFollowing().evaluate(_wallet_ctx({}), session=session)
    assert d.decision in ("WAIT", "REJECT") and "evidence bar" in d.reason
    ranked = rank_wallets({"A": dict(WALLET_GOOD), "B": dict(WALLET_GOOD, profit_factor=3.0)})
    assert ranked[0][0] == "B"
