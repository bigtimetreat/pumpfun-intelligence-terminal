"""Dynamic exit rules — DYNAMIC_EXIT_DESIGN.md §1-§3 regression tests.

Deterministic synthetic fixtures only; temp DBs only; PAPER ONLY.
The dynamic variant is decision-only inside evaluate() (F-08
discipline): peak_price / peak_at are the only mutations, and the
``harvested`` flag is set ONLY by the confirm step after a
FILLED/PARTIAL harvest execution.
"""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import Base, PaperPosition
from execution import bonding_curve_simulator as curve
from execution.fill_engine import Order, StaticStateProvider
from execution.paper_executor import PaperExecutor, PositionState
from intelligence.common import naive
from risk.exit_manager import (
    ExitManager, confirm_partial_exit, exit_params_from_limits,
)
from risk.portfolio_limits import load_limits

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def _pos(entry=100.0, opened=T0, peak=None, **kw):
    return PositionState(strategy="s", mint="M", quantity=1000.0,
                         entry_price=entry, cost_basis_sol=0.5,
                         opened_at=opened,
                         peak_price=entry if peak is None else peak, **kw)


def _mgr(**kw):
    return ExitManager(variant="dynamic", **kw)


# ---- hard stop (rule 2) -------------------------------------------------------

def test_dynamic_stop_loss_rule_name():
    mgr = _mgr()
    pos = _pos()
    d = mgr.evaluate(pos, 74.0, T0)  # -26%
    assert d.action == "SELL_ALL" and d.rule == "dynamic_stop_loss"


def test_gap_through_stop_lands_on_hard_stop():
    # Price jumps from above the trail line to below the hard stop in
    # ONE evaluation: the stop-loss decision (rule order) is what
    # fires, at the gapped price — a stop is not a guaranteed price.
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 130.0, T0 + timedelta(minutes=1))  # peak +30, armed
    d = mgr.evaluate(pos, 70.0, T0 + timedelta(minutes=2))  # -30%
    assert d.action == "SELL_ALL" and d.rule == "dynamic_stop_loss"


# ---- armed trailing stop + breakeven lock (rule 5) ----------------------------

def test_trailing_does_not_fire_before_arm():
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 110.0, T0 + timedelta(minutes=1))  # peak +10 < arm 15
    d = mgr.evaluate(pos, 100.0, T0 + timedelta(minutes=2))
    assert d.action == "NONE"  # not armed: no trailing exit


def test_trailing_fires_after_arm_at_the_line():
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 120.0, T0 + timedelta(minutes=1))  # peak +20, line +8
    d = mgr.evaluate(pos, 107.0, T0 + timedelta(minutes=2))  # +7 <= +8
    assert d.action == "SELL_ALL" and d.rule == "dynamic_trailing_stop"


def test_breakeven_lock_floors_the_trail_line():
    # Peak barely above arm: raw giveback line would be +3, the lock
    # floors it at +3.5 — the trailing decision triggers AT +3.5%,
    # never by waiting below whole-trade breakeven.
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 115.4, T0 + timedelta(seconds=30))  # peak +15.4
    d = mgr.evaluate(pos, 103.6, T0 + timedelta(seconds=60))  # +3.6 > line
    assert d.action == "NONE"
    # +3.45: below the +3.5 lock line but above the raw giveback line
    # (+15.4 - 12 = +3.4), so this exit exists only because of the
    # lock floor.
    d = mgr.evaluate(pos, 103.45, T0 + timedelta(seconds=90))
    assert d.action == "SELL_ALL" and d.rule == "dynamic_trailing_stop"


# ---- time-decaying take-profit ladder + harvest (rule 4) ----------------------

def test_tp_ladder_decays_with_age():
    mgr = _mgr()
    # +30% at 30 min: rung is +40 -> no TP exit.
    young = _pos()
    d = mgr.evaluate(young, 130.0, T0 + timedelta(minutes=30))
    assert d.action == "NONE"
    # The same +30% at 120 min: rung has decayed to +25 -> harvest.
    older = _pos()
    d = mgr.evaluate(older, 130.0, T0 + timedelta(minutes=120))
    assert d.action == "SELL_PARTIAL" and d.rule == "dynamic_partial_harvest"
    # +20% only reaches the floor rung (+15) after 180 min.
    mid = _pos()
    assert mgr.evaluate(mid, 120.0, T0 + timedelta(minutes=120)).action == "NONE"
    late = _pos()
    d = mgr.evaluate(late, 120.0, T0 + timedelta(minutes=200))
    assert d.action == "SELL_PARTIAL" and d.rule == "dynamic_partial_harvest"


def test_partial_harvest_flag_only_via_confirm():
    mgr = _mgr()
    pos = _pos()
    d = mgr.evaluate(pos, 170.0, T0 + timedelta(minutes=5))  # +70 >= +60 rung
    assert d.action == "SELL_PARTIAL"
    assert d.fraction == pytest.approx(0.5)
    assert d.rule == "dynamic_partial_harvest"
    assert pos.harvested is False  # evaluate() must NOT set the flag

    # Failed execution: flag stays unset, harvest is offered again.
    assert confirm_partial_exit(pos, d, SimpleNamespace(status="FAILED")) is False
    assert pos.harvested is False
    d2 = mgr.evaluate(pos, 170.0, T0 + timedelta(minutes=6))
    assert d2.action == "SELL_PARTIAL" and d2.rule == "dynamic_partial_harvest"

    # Confirmed fill: flag sets; the next TP touch exits in full.
    assert confirm_partial_exit(pos, d2, SimpleNamespace(status="PARTIAL")) is True
    assert pos.harvested is True
    d3 = mgr.evaluate(pos, 170.0, T0 + timedelta(minutes=7))
    assert d3.action == "SELL_ALL" and d3.rule == "dynamic_take_profit"


def test_harvest_executes_and_persists_via_executor(session):
    provider = StaticStateProvider()
    provider.set_state("DH", curve.launch_state())
    ex = PaperExecutor(session, provider)
    buy = ex.execute(Order(strategy="graduation_dip", mint="DH", side="BUY",
                           size_sol=0.5, decision_time=T0))
    assert buy.status == "FILLED"
    pos = ex.open_position("graduation_dip", "DH")
    vtok = 1_073_000_000.0
    spot = pos.entry_price * 1.7
    provider.set_state("DH", curve.CurveState(
        virtual_sol=spot * vtok, virtual_tokens=vtok,
        real_tokens_remaining=793_100_000.0))
    mgr = _mgr()
    decision = mgr.evaluate(pos, pos.entry_price * 1.7,
                            T0 + timedelta(minutes=5))
    assert decision.rule == "dynamic_partial_harvest"
    result = mgr.execute_exit(ex, pos, decision, T0 + timedelta(minutes=5))
    assert result.status in ("FILLED", "PARTIAL")
    assert ex.confirm_partial_exit(pos, decision, result) is True
    assert pos.harvested is True
    row = session.query(PaperPosition).one()
    assert row.dynamic_harvested == 1


# ---- spike-collapse (rule 3) ----------------------------------------------------

def test_spike_collapse_fires_within_window():
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 130.0, T0 + timedelta(seconds=60))  # peak +30
    d = mgr.evaluate(pos, 114.0, T0 + timedelta(seconds=120))  # -12.3% off peak
    assert d.action == "SELL_ALL" and d.rule == "dynamic_spike_collapse"


def test_spike_collapse_does_not_fire_after_window():
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 130.0, T0 + timedelta(seconds=60))  # peak +30
    # 181 s after the peak: spike rule is dead; the armed trailing
    # stop (line +18, price +14) is what fires instead.
    d = mgr.evaluate(pos, 114.0, T0 + timedelta(seconds=241))
    assert d.rule == "dynamic_trailing_stop"


def test_spike_collapse_needs_min_peak_gain():
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 114.0, T0 + timedelta(seconds=60))  # peak +14 < +15
    d = mgr.evaluate(pos, 100.0, T0 + timedelta(seconds=120))  # -12.3% off peak
    assert d.action == "NONE"


# ---- stagnation (rule 6) --------------------------------------------------------

def test_stagnation_fires_without_new_peak():
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 101.0, T0)  # peak +1 at T0
    d = mgr.evaluate(pos, 101.0, T0 + timedelta(minutes=45))
    assert d.action == "SELL_ALL" and d.rule == "dynamic_stagnation"


def test_stagnation_reset_by_new_peak():
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 101.0, T0)
    mgr.evaluate(pos, 102.0, T0 + timedelta(minutes=44))  # new peak at +44
    d = mgr.evaluate(pos, 101.5, T0 + timedelta(minutes=45))
    assert d.action == "NONE"


def test_stagnation_needs_gain_below_threshold():
    mgr = _mgr()
    pos = _pos()
    mgr.evaluate(pos, 103.0, T0)  # peak +3 at T0
    d = mgr.evaluate(pos, 102.5, T0 + timedelta(minutes=45))  # +2.5 >= +2
    assert d.action == "NONE"


# ---- max hold (rule 7) ------------------------------------------------------------

def test_max_hold_fires_at_six_hours():
    mgr = _mgr()
    pos = _pos()
    d = mgr.evaluate(pos, 110.0, T0 + timedelta(hours=6))
    assert d.action == "SELL_ALL" and d.rule == "dynamic_max_hold"
    young = _pos()
    d = mgr.evaluate(young, 110.0, T0 + timedelta(hours=5, minutes=59))
    assert d.action == "NONE"


# ---- peak_at initialisation (design §1 / §3 restore rule) -------------------------

def test_peak_at_init_peak_at_or_below_entry_uses_opened_at():
    mgr = _mgr()
    pos = _pos()  # peak_price == entry, peak_at None
    assert pos.peak_at is None
    mgr.evaluate(pos, 100.0, T0 + timedelta(minutes=10))
    assert naive(pos.peak_at) == naive(T0)


def test_peak_at_init_peak_above_entry_uses_first_evaluation():
    mgr = _mgr()
    # Duck-typed legacy position: no peak_at / harvested attributes.
    pos = SimpleNamespace(strategy="s", mint="M", quantity=1000.0,
                          entry_price=100.0, cost_basis_sol=0.5,
                          opened_at=T0, peak_price=150.0,
                          sold_half_at_2x=False)
    now = T0 + timedelta(minutes=10)
    d = mgr.evaluate(pos, 170.0, now)
    assert naive(pos.peak_at) == naive(now)
    # The TP branch read `harvested` via getattr without crashing and
    # evaluate() did not create/set it.
    assert d.rule == "dynamic_partial_harvest"
    assert getattr(pos, "harvested", False) is False


# ---- decision-only discipline ------------------------------------------------------

def test_evaluate_mutates_only_peak_fields():
    mgr = _mgr()
    pos = _pos()
    before = asdict(pos)
    d = mgr.evaluate(pos, 170.0, T0 + timedelta(minutes=5))
    assert d.rule == "dynamic_partial_harvest"
    after = asdict(pos)
    changed = {k for k in before if before[k] != after[k]}
    assert changed <= {"peak_price", "peak_at"}
    assert pos.harvested is False and pos.sold_half_at_2x is False


# ---- config translation (F-15) --------------------------------------------------------

def test_exit_params_without_new_keys_is_old_behaviour():
    assert exit_params_from_limits({}) == {}
    assert exit_params_from_limits(None) == {}
    old = {"stop_loss_pct": 25, "trailing_stop_after_2x_pct": 40,
           "time_exit_hours": 3}
    assert exit_params_from_limits(old) == {
        "stop_loss_pct": -25.0, "trailing_stop_pct": 40.0,
        "time_exit_hours": 3.0}


def test_exit_params_with_dynamic_keys():
    limits = {"exit_variant": "dynamic",
              "dynamic_exit": {"arm_pct": 20, "tp_ladder": [[10, 40.0],
                                                            [None, 10.0]]}}
    params = exit_params_from_limits(limits)
    assert params["variant"] == "dynamic"
    assert params["arm_pct"] == 20.0
    assert params["tp_ladder"] == ((10.0, 40.0), (None, 10.0))
    mgr = ExitManager(**params)
    assert mgr.variant == "dynamic" and mgr.arm_pct == 20.0


def test_yaml_loads_dynamic_frozen_values():
    # The shipped YAML carries the FROZEN configuration selected by
    # the DYNAMIC_EXIT_DESIGN.md §2 freeze rule on stream-validation
    # results (dynamic_arm10_gb20_lower, frozen 2026-11-27; see
    # DYNAMIC_EXIT_RESULTS.md). The design-centre values (arm 15,
    # giveback 12, centre ladder) remain the ExitManager constructor
    # defaults and are what the rule tests in this file exercise via
    # bare ExitManager(variant="dynamic") construction.
    limits = load_limits()
    assert limits["exit_variant"] == "dynamic"
    dyn = limits["dynamic_exit"]
    assert dyn["arm_pct"] == 10 and dyn["trail_giveback_points"] == 20
    assert dyn["breakeven_lock_pct"] == 3.5
    assert dyn["tp_ladder"] == [[10, 40.0], [60, 25.0], [180, 15.0],
                                [None, 10.0]]
    assert dyn["harvest_fraction"] == 0.5
    assert dyn["spike_min_gain_pct"] == 15
    assert dyn["spike_collapse_dd_pct"] == 12
    assert dyn["spike_window_seconds"] == 180
    assert dyn["stagnation_minutes"] == 45
    assert dyn["stagnation_max_gain_pct"] == 2
    assert dyn["max_hold_hours"] == 6
    mgr = ExitManager(**exit_params_from_limits(limits))
    assert mgr.variant == "dynamic" and mgr.arm_pct == 10.0
    assert mgr.tp_ladder == ((10.0, 40.0), (60.0, 25.0), (180.0, 15.0),
                             (None, 10.0))


def test_kill_switch_creator_baseline_disables_dynamic_rules():
    limits = {**load_limits(), "exit_variant": "creator_baseline"}
    mgr = ExitManager(**exit_params_from_limits(limits))
    assert mgr.variant == "creator_baseline"
    pos = _pos()
    mgr.evaluate(pos, 101.0, T0)
    # Under dynamic rules this is a stagnation exit; creator_baseline
    # has no such rule (its time exit needs 3h) -> NONE.
    d = mgr.evaluate(pos, 101.0, T0 + timedelta(minutes=45))
    assert d.action == "NONE"


# ---- persistence round-trip -----------------------------------------------------------

def test_sync_position_bookkeeping_persists_dynamic_fields(session):
    row = PaperPosition(strategy="s", mint="M", status="OPEN",
                        quantity=1000.0, entry_price=100.0, opened_at=T0,
                        peak_price=100.0, sold_half_at_2x=0,
                        cost_basis_sol=0.5)
    session.add(row)
    session.commit()
    ex = PaperExecutor(session, StaticStateProvider())
    pos = _pos(db_position_id=row.id)
    pos.peak_price = 130.0
    pos.peak_at = T0 + timedelta(minutes=5)
    pos.harvested = True
    ex.sync_position_bookkeeping(pos)
    session.expire_all()
    row = session.query(PaperPosition).one()
    assert naive(row.peak_at) == naive(T0 + timedelta(minutes=5))
    assert row.dynamic_harvested == 1
    assert row.peak_price == pytest.approx(130.0)


def _make_trader(tmp_path, name="t.db"):
    from ingestion.provider_manager import build_session_factory
    from runner.paper_trader import PaperTrader
    sf = build_session_factory(tmp_path / name)
    return sf, PaperTrader(
        session_factory=sf, enable_ingestion=False, enable_dexscreener=False,
        export_dir=tmp_path / "exports",
        controls_path=tmp_path / "emergency_halt.json")


def test_restore_dynamic_bookkeeping_and_fallbacks(tmp_path):
    sf, trader = _make_trader(tmp_path)
    s = sf()
    try:
        # (a) Stored peak_at / harvested read back verbatim.
        s.add(PaperPosition(
            strategy="momentum_confirmation", mint="DynStored", status="OPEN",
            quantity=1000.0, entry_price=100.0, opened_at=T0,
            peak_price=150.0, sold_half_at_2x=0, cost_basis_sol=0.5,
            peak_at=T0 + timedelta(minutes=7), dynamic_harvested=1))
        # (b) NULL peak_at with peak <= entry -> opened_at; NULL
        # dynamic_harvested -> False.
        s.add(PaperPosition(
            strategy="momentum_confirmation", mint="DynNullLow", status="OPEN",
            quantity=1000.0, entry_price=100.0, opened_at=T0,
            peak_price=100.0, sold_half_at_2x=0, cost_basis_sol=0.5))
        # (c) NULL peak_at with peak > entry -> restore time.
        s.add(PaperPosition(
            strategy="momentum_confirmation", mint="DynNullHigh", status="OPEN",
            quantity=1000.0, entry_price=100.0, opened_at=T0,
            peak_price=150.0, sold_half_at_2x=0, cost_basis_sol=0.5))
        s.commit()
    finally:
        s.close()

    restore_start = datetime.now(timezone.utc)
    trader._restore_positions()
    stored = trader.executor.open_position("momentum_confirmation", "DynStored")
    assert naive(stored.peak_at) == naive(T0 + timedelta(minutes=7))
    assert stored.harvested is True
    low = trader.executor.open_position("momentum_confirmation", "DynNullLow")
    assert naive(low.peak_at) == naive(T0)
    assert low.harvested is False
    high = trader.executor.open_position("momentum_confirmation", "DynNullHigh")
    assert naive(high.peak_at) >= naive(restore_start)
    assert high.harvested is False


def test_status_snapshot_reports_dynamic_parameters(tmp_path):
    sf, trader = _make_trader(tmp_path)
    snap = trader.status_snapshot()
    assert snap["exit_manager"]["variant"] == "dynamic"
    dyn = snap["exit_manager"]["dynamic"]
    # Frozen configuration (design §2 freeze; DYNAMIC_EXIT_RESULTS.md),
    # as loaded from the shipped YAML by _make_trader.
    assert dyn["arm_pct"] == 10.0 and dyn["trail_giveback_points"] == 20.0
    assert dyn["breakeven_lock_pct"] == 3.5
    assert dyn["tp_ladder"] == [[10.0, 40.0], [60.0, 25.0], [180.0, 15.0],
                                [None, 10.0]]
    assert dyn["max_hold_hours"] == 6.0
    # Existing keys are not renamed/removed.
    assert snap["exit_manager"]["stop_loss_pct"] == pytest.approx(-25.0)


# ---- parity: benchmark / creator_baseline decisions unchanged -------------------------

def test_creator_baseline_decision_sequence_unchanged():
    mgr = ExitManager(variant="creator_baseline")
    pos = _pos()
    d = mgr.evaluate(pos, 210.0, T0)
    assert (d.action, d.rule) == ("SELL_PARTIAL", "sell_half_at_2x")
    assert confirm_partial_exit(pos, d, SimpleNamespace(status="FILLED"))
    mgr.evaluate(pos, 300.0, T0)  # peak -> 300
    d = mgr.evaluate(pos, 170.0, T0)  # -43% from peak
    assert (d.action, d.rule) == ("SELL_ALL", "trailing_stop_after_2x")
    bench = ExitManager(variant="benchmark")
    pos2 = _pos()
    assert bench.evaluate(pos2, 210.0, T0).rule == "fixed_take_profit"
    assert bench.evaluate(pos2, 69.0, T0).rule == "stop_loss"
