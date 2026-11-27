"""Phase 4/5 risk tests — hard limits, exits, emergency controls."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import Base, PaperTrade
from execution import bonding_curve_simulator as curve
from execution.fill_engine import Order, StaticStateProvider
from execution.paper_executor import PaperExecutor, PositionState
from risk.emergency_controls import EmergencyControls
from risk.exit_manager import ExitManager
from risk.portfolio_limits import PortfolioLimits
from risk.position_sizing import position_size

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.fixture()
def limits(tmp_path):
    controls = EmergencyControls(path=tmp_path / "halt.json")
    return PortfolioLimits(controls=controls), controls


def _pos(cost=0.5, qty=1_000_000.0, entry=1e-7, opened=T0, strategy="s", mint="M"):
    return PositionState(strategy=strategy, mint=mint, quantity=qty, entry_price=entry,
                         cost_basis_sol=cost, opened_at=opened, peak_price=entry)


# ---- position sizing ---------------------------------------------------------

def test_position_size_caps():
    assert position_size(1000.0, 10.0) == pytest.approx(0.5)      # hard cap binds
    assert position_size(2.0, 10.0) == pytest.approx(0.2)          # 10% of exit liquidity
    assert position_size(1000.0, 4.0) == pytest.approx(0.2)        # 5% of bankroll
    assert position_size(0.0, 10.0) == 0.0                         # no exit liquidity, no entry


# ---- portfolio limits ----------------------------------------------------------

def test_daily_loss_halt_blocks_entries(session, limits):
    lim, _ = limits
    session.add(PaperTrade(strategy="launch_sniper", mint="X", status="CLOSED",
                           entry_price=1.0, exit_price=0.5, net_pnl_sol=-1.2,
                           opened_at=T0 - timedelta(hours=2), closed_at=T0))
    session.commit()
    check = lim.check_entry(session, "launch_sniper", "Y", 0.5, [], T0)
    assert not check.allowed and any("daily" in r for r in check.reasons)
    ok = lim.check_entry(session, "momentum_confirmation", "Y", 0.5, [], T0)
    assert ok.allowed  # losses are per-strategy


def test_concurrent_and_exposure_limits(limits):
    lim, _ = limits
    five = [_pos() for _ in range(5)]
    check = lim.check_entry(None, "s", "M", 0.5, five, T0)
    assert not check.allowed and any("concurrent" in r for r in check.reasons)
    check2 = lim.check_entry(None, "s", "M", 0.5, [_pos(cost=2.2)], T0)
    assert not check2.allowed and any("exposure" in r for r in check2.reasons)
    check3 = lim.check_entry(None, "s", "M", 0.6, [], T0)
    assert not check3.allowed and any("max_position_size" in r for r in check3.reasons)


def test_stale_data_blocks_entries(limits):
    lim, _ = limits
    check = lim.check_entry(None, "s", "M", 0.5, [], T0, market_data_age_seconds=10_000)
    assert not check.allowed and any("stale" in r for r in check.reasons)
    assert lim.check_entry(None, "s", "M", 0.5, [], T0, market_data_age_seconds=5).allowed


def test_emergency_account_loss_threshold(limits):
    lim, _ = limits
    check = lim.check_entry(None, "s", "M", 0.5, [], T0, account_pnl_sol=-3.5)
    assert not check.allowed and any("emergency_account_loss" in r for r in check.reasons)


# ---- emergency controls ---------------------------------------------------------

def test_emergency_controls_global_and_per_strategy(tmp_path):
    c = EmergencyControls(path=tmp_path / "halt.json")
    assert c.entries_allowed("launch_sniper")[0]
    c.set_strategy_halt("launch_sniper", True, "test")
    assert not c.entries_allowed("launch_sniper")[0]
    assert c.entries_allowed("momentum_confirmation")[0]
    c.set_global_halt(True, "test global")
    assert not c.entries_allowed("momentum_confirmation")[0]
    assert EmergencyControls(path=tmp_path / "halt.json").is_globally_halted()  # persists


def test_limits_respect_emergency_halt(session, limits):
    lim, controls = limits
    controls.set_global_halt(True, "operator stop")
    check = lim.check_entry(session, "launch_sniper", "M", 0.5, [], T0)
    assert not check.allowed and any("global_emergency_halt" in r for r in check.reasons)


# ---- exit manager -----------------------------------------------------------------

def test_benchmark_fixed_tp_and_sl():
    mgr = ExitManager(variant="benchmark")
    pos = _pos(entry=100.0)
    assert mgr.evaluate(pos, 69.0, T0).rule == "stop_loss"          # -31%
    assert mgr.evaluate(pos, 210.0, T0).rule == "fixed_take_profit"  # +110%
    assert mgr.evaluate(pos, 120.0, T0).action == "NONE"


def test_creator_baseline_two_x_then_trailing():
    # Phase 7 (F-08): evaluate() no longer sets sold_half_at_2x — the
    # flag is set by the confirm step after the partial exit fills.
    from types import SimpleNamespace

    from risk.exit_manager import confirm_partial_exit
    mgr = ExitManager(variant="creator_baseline")
    pos = _pos(entry=100.0)
    d = mgr.evaluate(pos, 200.0, T0)
    assert d.action == "SELL_PARTIAL" and d.fraction == pytest.approx(0.5)
    assert pos.sold_half_at_2x is False  # not set by evaluate()
    assert confirm_partial_exit(pos, d, SimpleNamespace(status="FILLED"))
    assert pos.sold_half_at_2x is True
    mgr.evaluate(pos, 300.0, T0)  # peak updates to 300
    d2 = mgr.evaluate(pos, 170.0, T0)  # -43% from peak
    assert d2.action == "SELL_ALL" and d2.rule == "trailing_stop_after_2x"


def test_creator_baseline_stop_and_time_exit():
    mgr = ExitManager(variant="creator_baseline")
    pos = _pos(entry=100.0)
    assert mgr.evaluate(pos, 74.0, T0).rule == "stop_loss"  # -26%
    old = _pos(entry=100.0, opened=T0 - timedelta(hours=4))
    d = mgr.evaluate(old, 102.0, T0)  # 4h old, only +2%
    assert d.action == "SELL_ALL" and d.rule == "time_exit"


def test_signal_driven_exits_override_price_rules():
    mgr = ExitManager(variant="creator_baseline")
    pos = _pos(entry=100.0)
    for signal, rule in (("dev_selling", "dev_selling_exit"),
                         ("insider_selling", "insider_selling_exit"),
                         ("liquidity_deterioration", "liquidity_deterioration_exit")):
        d = mgr.evaluate(pos, 150.0, T0, signals={signal: True})
        assert d.action == "SELL_ALL" and d.rule == rule


def test_exit_executes_through_fill_engine_at_landing_state(session):
    provider = StaticStateProvider()
    provider.set_state("MX", curve.launch_state())
    ex = PaperExecutor(session, provider)
    buy = ex.execute(Order(strategy="graduation_dip", mint="MX", side="BUY",
                           size_sol=0.5, decision_time=T0))
    assert buy.status == "FILLED"
    pos = ex.open_position("graduation_dip", "MX")
    # Price crashes before the exit lands: the stop is NOT a guaranteed price.
    crashed = curve.CurveState(virtual_sol=31.0, virtual_tokens=1_040_000_000.0,
                               real_tokens_remaining=760_000_000.0)
    provider.set_state("MX", crashed)
    mgr = ExitManager(variant="creator_baseline")
    decision = mgr.evaluate(pos, crashed.spot_price, T0 + timedelta(minutes=30),
                            signals={"dev_selling": True})
    assert decision.action == "SELL_ALL"
    result = mgr.execute_exit(ex, pos, decision, T0 + timedelta(minutes=30))
    assert result.status == "FILLED"
    assert ex.open_position("graduation_dip", "MX") is None
    trade = session.query(PaperTrade).one()
    assert trade.status == "CLOSED" and trade.net_pnl_sol < 0
