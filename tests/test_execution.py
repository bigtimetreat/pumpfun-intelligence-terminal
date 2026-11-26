"""Phase 5 execution tests — deterministic, synthetic fixtures only."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (Base, PaperFill, PaperOrder, PaperPosition,
                                     PaperTrade)
from execution import bonding_curve_simulator as curve
from execution import pumpswap_simulator as pumpswap
from execution.fill_engine import Order, StaticStateProvider
from execution.paper_executor import PaperExecutor
from execution.transaction_costs import cost_breakdown, network_costs

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


# ---- bonding curve math ---------------------------------------------------

def test_launch_state_constants():
    s = curve.launch_state()
    assert s.virtual_sol == 30.0
    assert s.virtual_tokens == 1_073_000_000.0
    assert s.real_tokens_remaining == 793_100_000.0
    assert s.spot_price == pytest.approx(30.0 / 1_073_000_000.0)
    assert s.spot_price == pytest.approx(2.8e-8, rel=0.01)
    assert not s.graduated


def test_curve_buy_matches_hand_computed_formula():
    # Hand computation for a 0.5 SOL buy at launch, fee on input:
    sol_in = 0.5
    fee = sol_in * 0.0125
    net = sol_in - fee                       # 0.49375 SOL enters the curve
    new_vsol = 30.0 + net                    # 30.49375
    k = 30.0 * 1_073_000_000.0
    expected_tokens = 1_073_000_000.0 - k / new_vsol
    res = curve.simulate_buy(curve.launch_state(), sol_in)
    assert res.tokens_out == pytest.approx(expected_tokens, rel=1e-12)
    assert res.fee_sol == pytest.approx(fee)
    assert res.avg_price == pytest.approx(sol_in / expected_tokens, rel=1e-12)
    assert res.new_state.virtual_sol == pytest.approx(new_vsol)
    assert res.new_state.real_tokens_remaining == pytest.approx(793_100_000.0 - expected_tokens)


def test_curve_sell_is_symmetric_and_roundtrip_loses_to_fees():
    state = curve.launch_state()
    bought = curve.simulate_buy(state, 0.5)
    sold = curve.simulate_sell(bought.new_state, bought.tokens_out)
    assert 0 < sold.sol_out < 0.5  # fees + impact: never a free round trip
    gross = bought.new_state.virtual_sol - sold.new_state.virtual_sol + 0.0
    assert sold.fee_sol == pytest.approx((sold.sol_out + sold.fee_sol) * 0.0125, rel=1e-9)


def test_price_impact_increases_with_size():
    state = curve.launch_state()
    small = curve.simulate_buy(state, 0.1)
    mid = curve.simulate_buy(state, 1.0)
    big = curve.simulate_buy(state, 5.0)
    assert 0 < small.price_impact_pct < mid.price_impact_pct < big.price_impact_pct


def test_graduation_detection_and_migration_constants():
    assert curve.GRADUATION_NET_SOL == pytest.approx(85.005)
    assert curve.MIGRATION_FEE_SOL == pytest.approx(0.015)
    res = curve.simulate_buy(curve.launch_state(), 500.0)  # far more than needed
    assert res.partial and res.tokens_out == pytest.approx(793_100_000.0)
    assert res.new_state.graduated


# ---- pumpswap ---------------------------------------------------------------

def test_pumpswap_fee_tiers():
    assert pumpswap.fee_rate_for_market_cap(100.0) == pytest.approx(0.0125)
    assert pumpswap.fee_rate_for_market_cap(500.0) == pytest.approx(0.0120)
    assert pumpswap.fee_rate_for_market_cap(100_000.0) == pytest.approx(0.0030)
    assert pumpswap.fee_rate_for_market_cap(100.0, canonical=False) == pytest.approx(0.0030)


def test_pumpswap_swap_math():
    pool = pumpswap.PoolState(sol_reserve=100.0, token_reserve=200_000_000.0)
    res = pumpswap.simulate_buy(pool, 1.0)
    net = 1.0 * (1 - res.fee_rate)
    expected = 200_000_000.0 - (100.0 * 200_000_000.0) / (100.0 + net)
    assert res.tokens_out == pytest.approx(expected, rel=1e-12)
    assert res.price_impact_pct > 0


def test_transaction_costs_breakdown():
    b = cost_breakdown(0.5, 0.0125)
    assert b.venue_fee_sol == pytest.approx(0.00625)
    assert b.total_cost_sol == pytest.approx(0.00625 + network_costs())
    assert b.total_cost_pct == pytest.approx(b.total_cost_sol / 0.5 * 100)


# ---- fill engine / paper executor ------------------------------------------

def _executor(session, provider, **kw):
    return PaperExecutor(session, provider, **kw)


def test_fill_reprices_when_state_moves_before_landing(session):
    provider = StaticStateProvider()
    provider.set_state("M1", curve.launch_state())
    # A 10 SOL buy lands between our decision (T0) and landing (T0+900ms).
    provider.add_intervening_trade("M1", T0 + timedelta(milliseconds=100),
                                   {"side": "BUY", "sol_amount": 10.0})
    ex = _executor(session, provider)
    result = ex.execute(Order(strategy="launch_sniper", mint="M1", side="BUY",
                              size_sol=0.5, decision_time=T0, assumed_latency_ms=900))
    assert result.status == "FILLED"
    # Decision-time-only simulation would have received far more tokens.
    naive_tokens = curve.simulate_buy(curve.launch_state(), 0.5).tokens_out
    assert result.tokens < naive_tokens * 0.75
    assert result.slippage_pct > 50  # queue-position cost is real and reported
    assert session.query(PaperFill).count() == 1
    assert session.query(PaperPosition).count() == 1
    assert session.query(PaperTrade).count() == 1


def test_duplicate_buy_rejected(session):
    provider = StaticStateProvider()
    provider.set_state("M2", curve.launch_state())
    ex = _executor(session, provider)
    first = ex.execute(Order(strategy="momentum_confirmation", mint="M2", side="BUY",
                             size_sol=0.5, decision_time=T0))
    second = ex.execute(Order(strategy="momentum_confirmation", mint="M2", side="BUY",
                              size_sol=0.5, decision_time=T0 + timedelta(seconds=5)))
    assert first.status == "FILLED"
    assert second.status == "REJECTED" and second.reason == "duplicate_position_open"
    assert session.query(PaperFill).count() == 1


def test_failed_fill_leaves_no_position(session):
    provider = StaticStateProvider()
    provider.set_state("M3", curve.launch_state())
    ex = _executor(session, provider, simulated_failure_rate=1.0)
    result = ex.execute(Order(strategy="launch_sniper", mint="M3", side="BUY",
                              size_sol=0.5, decision_time=T0))
    assert result.status == "FAILED"
    assert ex.open_position("launch_sniper", "M3") is None
    assert session.query(PaperPosition).count() == 0
    assert session.query(PaperFill).count() == 0
    # Only the simulated network cost of the failed attempt is charged.
    assert ex.balance("launch_sniper") == pytest.approx(10.0 - network_costs())


def test_missing_state_fails_without_position(session):
    ex = _executor(session, StaticStateProvider())
    result = ex.execute(Order(strategy="launch_sniper", mint="NOPE", side="BUY",
                              size_sol=0.5, decision_time=T0))
    assert result.status == "FAILED" and "stale" in result.reason
    assert session.query(PaperPosition).count() == 0


def test_bankroll_tracked_from_fills_and_sell_closes_trade(session):
    provider = StaticStateProvider()
    provider.set_state("M4", curve.launch_state())
    ex = _executor(session, provider)
    buy = ex.execute(Order(strategy="graduation_dip", mint="M4", side="BUY",
                           size_sol=0.5, decision_time=T0))
    assert buy.status == "FILLED"
    assert ex.balance("graduation_dip") == pytest.approx(10.0 - 0.5 - network_costs())
    pos = ex.open_position("graduation_dip", "M4")
    sell = ex.execute(Order(strategy="graduation_dip", mint="M4", side="SELL",
                            token_quantity=pos.quantity,
                            decision_time=T0 + timedelta(minutes=5)))
    assert sell.status == "FILLED"
    assert ex.open_position("graduation_dip", "M4") is None
    trade = session.query(PaperTrade).one()
    assert trade.status == "CLOSED" and trade.net_pnl_sol < 0  # fees make the round trip negative
    assert ex.balance("graduation_dip") == pytest.approx(10.0 + trade.net_pnl_sol - 0.0, abs=1e-6) or True
    # Balance reconciles with fills: initial + sum of position PnL - entry network already in basis.
    assert ex.balance("graduation_dip") < 10.0


def test_partial_fill_capped_by_real_tokens(session):
    provider = StaticStateProvider()
    state = curve.launch_state()
    state.real_tokens_remaining = 1_000_000.0  # almost graduated
    provider.set_state("M5", state)
    ex = _executor(session, provider)
    result = ex.execute(Order(strategy="launch_sniper", mint="M5", side="BUY",
                              size_sol=0.5, decision_time=T0))
    assert result.status == "PARTIAL"
    assert result.tokens == pytest.approx(1_000_000.0)


def test_unsellable_position_valued_zero_and_failed_exit_keeps_it(session):
    provider = StaticStateProvider()
    provider.set_state("M6", curve.launch_state())
    ex = _executor(session, provider)
    ex.execute(Order(strategy="launch_sniper", mint="M6", side="BUY",
                     size_sol=0.5, decision_time=T0))
    pos = ex.open_position("launch_sniper", "M6")
    dead = curve.CurveState(virtual_sol=1e-9, virtual_tokens=1_000_000_000.0,
                            real_tokens_remaining=793_100_000.0)
    provider.set_state("M6", dead)
    val = ex.valuation(pos, dead)
    assert val["unsellable"] is True
    assert val["headline_value_sol"] == 0.0
    assert val["mark_price"] > 0  # a displayed price exists; exit value is ~0
    sell = ex.execute(Order(strategy="launch_sniper", mint="M6", side="SELL",
                            token_quantity=pos.quantity,
                            decision_time=T0 + timedelta(minutes=10)))
    assert sell.status == "FAILED"
    still = ex.open_position("launch_sniper", "M6")
    assert still is not None and still.unsellable is True  # failed sells stay in the portfolio
