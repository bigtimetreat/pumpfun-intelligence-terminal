"""Phase 7 (Worker B) regression tests — execution & exits.

Covers COMPREHENSIVE_AUDIT findings F-07, F-08, F-09, F-10, F-15,
F-19/F-32, F-33, F-34, F-35 and F-63. Deterministic synthetic fixtures
only; temp DBs only; PAPER ONLY.
"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    Base, PaperPosition, PaperTrade, TradeJournal,
)
from execution import bonding_curve_simulator as curve
from execution.fill_engine import Order, StaticStateProvider
from execution.paper_executor import PaperExecutor, PositionState
from execution.transaction_costs import network_costs
from risk.exit_manager import ExitManager, confirm_partial_exit, exit_params_from_limits
from risk.portfolio_limits import PortfolioLimits, load_limits

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
NET = network_costs()


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def _buy(ex, mint, strategy="launch_sniper", variant=None, size=0.5, when=T0):
    return ex.execute(Order(strategy=strategy, mint=mint, side="BUY",
                            size_sol=size, decision_time=when, variant=variant))


def _spot_state(spot, real=793_100_000.0):
    vtok = 1_073_000_000.0
    return curve.CurveState(virtual_sol=spot * vtok, virtual_tokens=vtok,
                            real_tokens_remaining=real)


# ---- F-07: partial-exit PnL includes every leg ------------------------------

def test_partial_exit_pnl_includes_all_legs(session):
    provider = StaticStateProvider()
    provider.set_state("P7", curve.launch_state())
    ex = PaperExecutor(session, provider)
    buy = _buy(ex, "P7", strategy="graduation_dip")
    assert buy.status == "FILLED"
    pos = ex.open_position("graduation_dip", "P7")
    original_basis = 0.5 + NET
    assert pos.original_cost_basis_sol == pytest.approx(original_basis)

    # Price doubles; sell half (partial leg at a profit).
    provider.set_state("P7", _spot_state(pos.entry_price * 2.0))
    leg1 = ex.execute(Order(strategy="graduation_dip", mint="P7", side="SELL",
                            token_quantity=pos.quantity / 2,
                            decision_time=T0 + timedelta(minutes=10)))
    assert leg1.status == "FILLED" and leg1.sol_received > 0
    assert ex.open_position("graduation_dip", "P7") is not None
    mid_balance = ex.balance("graduation_dip")

    # Sell the rest at the same level; the trade now closes.
    pos = ex.open_position("graduation_dip", "P7")
    leg2 = ex.execute(Order(strategy="graduation_dip", mint="P7", side="SELL",
                            token_quantity=pos.quantity,
                            decision_time=T0 + timedelta(minutes=20)))
    assert leg2.status == "FILLED"
    assert ex.open_position("graduation_dip", "P7") is None

    trade = session.query(PaperTrade).one()
    expected = leg1.sol_received + leg2.sol_received - original_basis
    assert trade.status == "CLOSED"
    # Trade PnL = sum of both legs' (proceeds - basis share).
    assert trade.net_pnl_sol == pytest.approx(expected, abs=1e-9)
    # And it equals the ledger delta the position produced.
    assert ex.balance("graduation_dip") == pytest.approx(10.0 + expected, abs=1e-9)
    assert mid_balance == pytest.approx(10.0 - original_basis + leg1.sol_received,
                                        abs=1e-9)


# ---- F-08: sold_half flag only after a confirmed fill ------------------------

def test_sold_half_flag_only_after_confirmed_fill(session):
    mgr = ExitManager(variant="creator_baseline")
    pos = PositionState(strategy="s", mint="M", quantity=1000.0, entry_price=100.0,
                        cost_basis_sol=0.5, opened_at=T0, peak_price=100.0)
    d = mgr.evaluate(pos, 210.0, T0)
    assert d.action == "SELL_PARTIAL" and d.rule == "sell_half_at_2x"
    assert pos.sold_half_at_2x is False  # evaluate() must not mutate it

    # Execution fails: flag stays unset and the sale is offered again.
    assert confirm_partial_exit(pos, d, SimpleNamespace(status="FAILED")) is False
    assert pos.sold_half_at_2x is False
    d2 = mgr.evaluate(pos, 210.0, T0)
    assert d2.action == "SELL_PARTIAL" and d2.rule == "sell_half_at_2x"

    # Execution succeeds: flag sets and trailing logic arms.
    assert confirm_partial_exit(pos, d2, SimpleNamespace(status="FILLED")) is True
    assert pos.sold_half_at_2x is True
    mgr.evaluate(pos, 300.0, T0)  # peak -> 300
    d3 = mgr.evaluate(pos, 170.0, T0)  # -43% from peak
    assert d3.action == "SELL_ALL" and d3.rule == "trailing_stop_after_2x"


def test_partial_exit_confirm_persists_flag(session):
    provider = StaticStateProvider()
    provider.set_state("CF", curve.launch_state())
    ex = PaperExecutor(session, provider)
    assert _buy(ex, "CF", strategy="graduation_dip").status == "FILLED"
    pos = ex.open_position("graduation_dip", "CF")
    provider.set_state("CF", _spot_state(pos.entry_price * 2.2))
    mgr = ExitManager(variant="creator_baseline")
    decision = mgr.evaluate(pos, pos.entry_price * 2.2, T0 + timedelta(minutes=5))
    assert decision.action == "SELL_PARTIAL"
    result = mgr.execute_exit(ex, pos, decision, T0 + timedelta(minutes=5))
    assert result.status == "FILLED"
    assert ex.confirm_partial_exit(pos, decision, result) is True
    row = session.query(PaperPosition).one()
    assert row.sold_half_at_2x == 1
    assert row.quantity == pytest.approx(pos.quantity)


# ---- F-10: bankroll rebuilt on restart ---------------------------------------

def test_ledger_rebuilt_on_restart_reconciles(session):
    provider = StaticStateProvider()
    for mint in ("RA", "RB", "RC"):
        provider.set_state(mint, curve.launch_state())
    ex = PaperExecutor(session, provider)
    # A: full round trip (closed). B: buy + partial sell (open).
    # C: buy only (open).
    assert _buy(ex, "RA", strategy="graduation_dip").status == "FILLED"
    pos_a = ex.open_position("graduation_dip", "RA")
    assert ex.execute(Order(strategy="graduation_dip", mint="RA", side="SELL",
                            token_quantity=pos_a.quantity,
                            decision_time=T0 + timedelta(minutes=5))).status == "FILLED"
    assert _buy(ex, "RB", strategy="graduation_dip",
                when=T0 + timedelta(minutes=10)).status == "FILLED"
    pos_b = ex.open_position("graduation_dip", "RB")
    assert ex.execute(Order(strategy="graduation_dip", mint="RB", side="SELL",
                            token_quantity=pos_b.quantity * 0.4,
                            decision_time=T0 + timedelta(minutes=15))).status == "FILLED"
    assert _buy(ex, "RC", strategy="graduation_dip",
                when=T0 + timedelta(minutes=20)).status == "FILLED"
    before = ex.balance("graduation_dip")

    # "Restart": a fresh executor on the same DB, in-memory ledger empty.
    ex2 = PaperExecutor(session, provider)
    assert ex2.balance("graduation_dip") == pytest.approx(10.0)
    summary = ex2.rebuild_ledger()
    assert ex2.balance("graduation_dip") == pytest.approx(
        before, abs=summary["tolerance_sol"])
    # The tolerance is stated and sourced: exact reconstruction up to
    # float summation order (network cost is a deterministic constant).
    assert summary["tolerance_sol"] == 1e-6
    assert summary["fills_replayed"] == 5  # 3 buys + 1 full sell + 1 partial sell


# ---- F-63: variant-independent portfolios ------------------------------------

def test_variant_portfolios_are_independent(session):
    provider = StaticStateProvider()
    provider.set_state("VM", curve.launch_state())
    ex = PaperExecutor(session, provider)
    # Two variants can hold the SAME mint simultaneously.
    b = _buy(ex, "VM", variant="balanced")
    s = _buy(ex, "VM", variant="strict")
    assert b.status == "FILLED" and s.status == "FILLED"
    assert ex.open_position("launch_sniper", "VM", variant="balanced") is not None
    assert ex.open_position("launch_sniper", "VM", variant="strict") is not None
    # A duplicate within one variant is still rejected.
    dup = _buy(ex, "VM", variant="balanced", when=T0 + timedelta(minutes=1))
    assert dup.status == "REJECTED" and dup.reason == "duplicate_position_open"
    # Independent bankrolls: each variant spent from its own 10 SOL.
    assert ex.balance("launch_sniper", variant="balanced") == pytest.approx(10 - 0.5 - NET)
    assert ex.balance("launch_sniper", variant="strict") == pytest.approx(10 - 0.5 - NET)
    assert ex.balance("launch_sniper", variant="dev_buy_zero") == pytest.approx(10.0)
    # Independent caps: 5 balanced positions do not consume strict's cap.
    for i in range(4):
        mint = f"VB{i}"
        provider.set_state(mint, curve.launch_state())
        assert _buy(ex, mint, variant="balanced",
                    when=T0 + timedelta(minutes=2 + i)).status == "FILLED"
    balanced_positions = ex.positions_for("launch_sniper:balanced")
    strict_positions = ex.positions_for("launch_sniper:strict")
    assert len(balanced_positions) == 5 and len(strict_positions) == 1
    lim = PortfolioLimits()
    blocked = lim.check_entry(session, "launch_sniper", "NEW", 0.1,
                              balanced_positions, T0, variant="balanced")
    allowed = lim.check_entry(session, "launch_sniper", "NEW", 0.1,
                              strict_positions, T0, variant="strict")
    assert not blocked.allowed and any("concurrent" in r for r in blocked.reasons)
    assert allowed.allowed


def test_legacy_migration_reconciles(session):
    """Pre-variant rows: journal-attributed fills go to their variant
    portfolio, unattributed fills to launch_sniper:legacy, and the sum
    of portfolio deltas equals the pre-migration single-ledger delta."""
    provider = StaticStateProvider()
    for mint in ("LA", "LB"):
        provider.set_state(mint, curve.launch_state())
    ex = PaperExecutor(session, provider)
    # LA: no variant anywhere (pre-Phase-7 style) -> legacy portfolio.
    assert _buy(ex, "LA").status == "FILLED"
    pos_a = ex.open_position("launch_sniper", "LA")
    assert ex.execute(Order(strategy="launch_sniper", mint="LA", side="SELL",
                            token_quantity=pos_a.quantity,
                            decision_time=T0 + timedelta(minutes=5))).status == "FILLED"
    # LB: bought without variant plumbing, but the runner's entry
    # journal recorded variant=balanced for its trade -> attributed.
    assert _buy(ex, "LB", when=T0 + timedelta(minutes=10)).status == "FILLED"
    trade_b = session.query(PaperTrade).filter_by(mint="LB").one()
    session.add(TradeJournal(
        trade_id=trade_b.id, strategy="launch_sniper", mint="LB",
        entry_context=json.dumps({"variant": "balanced", "simulated": True}),
        outcome_notes=json.dumps({"simulated": True}),
        journaled_at=T0 + timedelta(minutes=10)))
    session.commit()
    pre_delta = ex.balance("launch_sniper") - 10.0

    ex2 = PaperExecutor(session, provider)
    summary = ex2.rebuild_ledger()
    post_delta = sum(d for d in summary["portfolios"].values())
    assert post_delta == pytest.approx(pre_delta, abs=summary["tolerance_sol"])
    assert set(summary["portfolios"]) == {"launch_sniper:legacy",
                                          "launch_sniper:balanced"}
    assert ex2.balance("launch_sniper", variant="legacy") == pytest.approx(
        10.0 + summary["portfolios"]["launch_sniper:legacy"])
    # The journal attribution was backfilled onto the trade row.
    session.expire_all()
    assert session.query(PaperTrade).filter_by(mint="LB").one().variant == "balanced"


# ---- F-35: exit bookkeeping survives restart ---------------------------------

def _make_trader(tmp_path, name="t.db"):
    from ingestion.provider_manager import build_session_factory
    from runner.paper_trader import PaperTrader
    sf = build_session_factory(tmp_path / name)
    return sf, PaperTrader(
        session_factory=sf, enable_ingestion=False, enable_dexscreener=False,
        export_dir=tmp_path / "exports",
        controls_path=tmp_path / "emergency_halt.json")


def test_exit_bookkeeping_survives_restart(tmp_path):
    sf, trader = _make_trader(tmp_path)
    mint = "BookMint111111111111111111111111111111111111"
    trader.provider.seed_create(mint)
    now = datetime.now(timezone.utc)
    result = trader.executor.execute(Order(
        strategy="momentum_confirmation", mint=mint, side="BUY",
        decision_time=now, size_sol=0.05, assumed_latency_ms=0.0))
    assert result.status in ("FILLED", "PARTIAL")
    pos = trader.executor.open_position("momentum_confirmation", mint)
    pos.peak_price = pos.entry_price * 3.0
    pos.sold_half_at_2x = True
    trader.executor.sync_position_bookkeeping(pos)
    expected_basis = pos.cost_basis_sol

    _, trader2 = _make_trader(tmp_path)
    trader2._restore_positions()
    restored = trader2.executor.open_position("momentum_confirmation", mint)
    assert restored is not None
    assert restored.peak_price == pytest.approx(pos.entry_price * 3.0)
    assert restored.sold_half_at_2x is True
    assert restored.cost_basis_sol == pytest.approx(expected_basis)


# ---- F-33: exit triggers use estimated exit price, not spot ------------------

def test_exit_triggers_use_estimated_exit_price(tmp_path):
    sf, trader = _make_trader(tmp_path)
    now = datetime.now(timezone.utc)
    launch_spot = curve.launch_state().spot_price
    qty = 500_000_000.0  # huge vs curve depth: exit price << spot
    exit_price = curve.sol_out_for_tokens(curve.launch_state(), qty) / qty
    assert exit_price < launch_spot * 0.75  # fixture sanity

    # TP case: spot is 2.1x entry (would trigger on spot), estimated
    # exit is only ~1.41x entry -> NO exit may fire.
    mint_tp = "TPMint11111111111111111111111111111111111111"
    trader.provider.seed_create(mint_tp)
    pos_tp = PositionState(
        strategy="launch_sniper", mint=mint_tp, quantity=qty,
        entry_price=launch_spot / 2.1, cost_basis_sol=0.5, opened_at=now,
        peak_price=launch_spot / 2.1)
    trader.executor.positions[(pos_tp.portfolio_key, mint_tp)] = pos_tp
    trader._manage_exits(mint_tp, now)
    assert trader.executor.open_position("launch_sniper", mint_tp) is pos_tp

    # SL case: spot is only -20% (no stop on spot), estimated exit is
    # ~-46% -> the stop-loss DOES fire on exit value.
    mint_sl = "SLMint11111111111111111111111111111111111111"
    trader.provider.seed_create(mint_sl)
    pos_sl = PositionState(
        strategy="launch_sniper", mint=mint_sl, quantity=qty,
        entry_price=launch_spot / 0.8, cost_basis_sol=0.5, opened_at=now,
        peak_price=launch_spot / 0.8)
    trader.executor.positions[(pos_sl.portfolio_key, mint_sl)] = pos_sl
    trader._manage_exits(mint_sl, now)
    assert trader.executor.open_position("launch_sniper", mint_sl) is None


# ---- F-34: sweep covers young positions; staleness is recorded ---------------

def test_exit_sweep_covers_young_position_and_flags_stale(tmp_path):
    sf, trader = _make_trader(tmp_path)
    now = datetime.now(timezone.utc)

    # Young position, mint never observed: sweep must still evaluate
    # it and the staleness must be a persisted, queryable fact.
    mint = "YoungMint11111111111111111111111111111111111"
    trader.provider.seed_create(mint)
    result = trader.executor.execute(Order(
        strategy="launch_sniper", mint=mint, side="BUY",
        decision_time=now, size_sol=0.05, assumed_latency_ms=0.0))
    assert result.status in ("FILLED", "PARTIAL")
    trader._sweep_time_exits()
    session = sf()
    try:
        row = session.query(PaperPosition).filter_by(mint=mint).one()
        assert row.exit_stale == 1
        assert row.exit_stale_at is not None
    finally:
        session.close()
    assert ("launch_sniper", mint) in trader._exit_stale
    assert trader.status_snapshot()["exit_stale_positions"]

    # Young position whose price crashed: the old sweep skipped it
    # entirely (< 3h old); now the stop-loss fires in the sweep.
    mint2 = "YoungCrash1111111111111111111111111111111111"
    trader.provider.seed_create(mint2)
    result2 = trader.executor.execute(Order(
        strategy="launch_sniper", mint=mint2, side="BUY",
        decision_time=now, size_sol=0.05, assumed_latency_ms=0.0))
    assert result2.status in ("FILLED", "PARTIAL")
    trader.provider.set_state(mint2, _spot_state(curve.launch_state().spot_price * 0.4))
    trader._sweep_time_exits()
    assert trader.executor.open_position("launch_sniper", mint2) is None


# ---- F-09 / F-19 / F-32 / F-15: honest status surfacing -----------------------

def test_status_snapshot_reports_unavailable_and_off_models(tmp_path):
    sf, trader = _make_trader(tmp_path)
    snap = trader.status_snapshot()
    # F-09: all three signal exits are DATA UNAVAILABLE, with reasons.
    assert set(snap["exit_signals"]) == {"dev_selling", "insider_selling",
                                         "liquidity_deterioration"}
    for info in snap["exit_signals"].values():
        assert info["status"] == "DATA UNAVAILABLE" and info["note"]
    # F-19/F-32: failure model OFF at rate 0; landing repricing NO-OP
    # because the live provider supplies no intervening trades.
    assert snap["execution"]["failure_model"] == "OFF"
    assert snap["execution"]["simulated_failure_rate"] == 0.0
    assert snap["execution"]["landing_repricing"].startswith("NO-OP")
    assert snap["execution"]["intervening_trades_source"] is False
    # F-15: the runner's ExitManager carries the YAML values.
    assert snap["exit_manager"]["stop_loss_pct"] == pytest.approx(-25.0)
    assert snap["exit_manager"]["trailing_stop_pct"] == pytest.approx(40.0)
    assert snap["exit_manager"]["time_exit_hours"] == pytest.approx(3.0)


def test_execution_status_reflects_actual_config(session):
    # A provider WITH intervening trades makes repricing ACTIVE, and a
    # non-zero failure rate reads ON — the status is driven by the
    # actual config/capability, not a constant claim.
    ex = PaperExecutor(session, StaticStateProvider(), simulated_failure_rate=0.5)
    status = ex.execution_status()
    assert status["failure_model"] == "ON"
    assert status["landing_repricing"] == "ACTIVE"
    assert status["intervening_trades_source"] is True


def test_exit_params_from_limits_yaml():
    # Dynamic exits (DYNAMIC_EXIT_DESIGN.md §3): the YAML now also
    # carries exit_variant + the dynamic_exit block, so the translated
    # params include them (previously this asserted exactly the three
    # pre-dynamic keys). With the new keys absent, translation is
    # byte-for-byte the old behaviour — see tests/test_dynamic_exits.py.
    # The dynamic values below are the FROZEN configuration selected
    # by the design §2 freeze rule (dynamic_arm10_gb20_lower, frozen
    # 2026-11-27; DYNAMIC_EXIT_RESULTS.md), not the design centre.
    params = exit_params_from_limits(load_limits())
    assert params == {
        "stop_loss_pct": -25.0, "trailing_stop_pct": 40.0,
        "time_exit_hours": 3.0,
        "variant": "dynamic",
        "arm_pct": 10.0, "trail_giveback_points": 20.0,
        "breakeven_lock_pct": 3.5,
        "tp_ladder": ((10.0, 40.0), (60.0, 25.0), (180.0, 15.0),
                      (None, 10.0)),
        "harvest_fraction": 0.5, "spike_min_gain_pct": 15.0,
        "spike_collapse_dd_pct": 12.0, "spike_window_seconds": 180.0,
        "stagnation_minutes": 45.0, "stagnation_max_gain_pct": 2.0,
        "max_hold_hours": 6.0,
    }
    mgr = ExitManager(**params)
    assert mgr.stop_loss_pct == -25.0 and mgr.trailing_stop_pct == 40.0
    assert mgr.time_exit_hours == 3.0
    assert mgr.variant == "dynamic"
