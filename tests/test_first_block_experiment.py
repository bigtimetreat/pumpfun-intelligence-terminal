"""Phase 5 first-block experiment harness tests — synthetic fixtures.

Covers the harness's own guarantees: entry priced by the verified
curve math (never a displayed mark), the baseline exit stack
(stop-loss / 2x partial / trailing / time exit), UNMEASURED handling
for tokens with no recorded post-entry state, and the filter
semantics that separate a *measured* zero dev buy from an *unknown*
one (the live dev_buy_zero variant admits unknown; the research
cohort must not).
"""
import sqlite3
from datetime import datetime, timedelta

from backtesting.first_block_experiment import (
    FILTERS, Launch, load_launches, part22_gates, simulate_trade, summarise,
)
from execution import bonding_curve_simulator as curve

T0 = datetime(2026, 1, 1, 12, 0, 0)
SIZE = 0.0472


def _launch(path_states, features=None):
    """path_states: list of (seconds_after_t0, CurveState)."""
    path = [(T0 + timedelta(seconds=s), st, "curve", st.spot_price)
            for s, st in path_states]
    return Launch(mint="MINT", t0=T0, features=features or {},
                  feature_built_at=T0, seed_state=curve.launch_state(),
                  seed_source="create_launch_constants", path=path)


def _state_at_price(multiple: float) -> curve.CurveState:
    """A curve state whose spot is `multiple` x the launch spot,
    built by moving virtual SOL along the same constant product."""
    base = curve.launch_state()
    k = base.k
    vsol = base.virtual_sol * (multiple ** 0.5)
    return curve.CurveState(virtual_sol=vsol, virtual_tokens=k / vsol,
                            real_tokens_remaining=base.real_tokens_remaining)


def test_entry_uses_curve_math_not_marks():
    out = simulate_trade(_launch([(3600, curve.launch_state())]), SIZE)
    assert out.closed and out.entry_price > curve.launch_state().spot_price
    # Round trip into an unchanged curve loses fees + impact, never 0.
    assert -SIZE < out.net_sol < 0


def test_stop_loss_fires_on_crash():
    out = simulate_trade(_launch([(60, _state_at_price(0.5)),
                                  (3600, _state_at_price(0.5))]), SIZE)
    assert out.closed and out.exit_reason == "stop_loss"
    assert out.net_sol < -0.20 * SIZE  # worse than -20% after the -25% stop


def test_take_profit_partial_then_trailing():
    out = simulate_trade(_launch([(60, _state_at_price(2.5)),
                                  (120, _state_at_price(3.0)),
                                  (180, _state_at_price(1.5))]), SIZE)
    assert out.closed and out.exit_reason == "trailing_stop"
    assert out.net_sol > 0  # banked half at >=2x, remainder trailed out


def test_no_post_entry_state_is_unmeasured_at_zero():
    out = simulate_trade(_launch([]), SIZE)
    assert not out.closed and out.net_sol == -SIZE
    assert out.exit_reason == "unmeasured_no_post_entry_state"


def test_measured_zero_dev_buy_is_not_unknown():
    measured_zero = {"dev_buy_pct": 0.0}
    unknown = {"dev_buy_pct": None}
    missing = {}
    for feats in (unknown, missing):
        assert not FILTERS["DBZ_measured_zero"](feats)
        assert FILTERS["DBZ_live_admission"](feats)  # live variant admits it
    assert FILTERS["DBZ_measured_zero"](measured_zero)


def test_deployer_gate_requires_known_creator():
    unknown = {"creator_sample_size": 0, "deployer_reputation_score": None,
               "creator_classification": "new"}
    assert not FILTERS["A_deployer_only"](unknown)
    known_good = {"creator_sample_size": 5, "deployer_reputation_score": 55.0,
                  "creator_classification": "established-good"}
    assert FILTERS["A_deployer_only"](known_good)
    assert not FILTERS["C_combined"](known_good)  # launch side unmeasured


def test_gates_require_thirty_closed_and_positive_expectancy():
    from backtesting.first_block_experiment import Outcome
    few = [Outcome("M", True, 0.01, "time_exit_3h", 1.0, None, None,
                   False, 10.0, T0) for _ in range(10)]
    s = summarise(few, SIZE)
    assert not part22_gates(s, SIZE)["passed"]  # n_closed < 30


def test_load_launches_from_sqlite_copy(tmp_path):
    db = tmp_path / "mini.db"
    con = sqlite3.connect(db)
    con.executescript("""
    CREATE TABLE token_events (mint TEXT, event_type TEXT, observed_at TEXT);
    CREATE TABLE tokens (mint TEXT, detected_at TEXT);
    CREATE TABLE feature_snapshots (id INTEGER PRIMARY KEY, mint TEXT,
        features_json TEXT, created_at TEXT);
    CREATE TABLE market_state_snapshots (id INTEGER PRIMARY KEY, mint TEXT,
        venue TEXT, virtual_sol REAL, virtual_tokens REAL,
        real_tokens_remaining REAL, spot_price_sol REAL, seed_source TEXT,
        created_at TEXT);
    CREATE TABLE market_observations (mint TEXT, estimated_exit_price REAL,
        mark_price REAL, observed_at TEXT);
    """)
    con.execute("INSERT INTO token_events VALUES ('M1','CREATE','2026-01-01 12:00:00')")
    con.execute("INSERT INTO tokens VALUES ('M1','2026-01-01 12:00:00')")
    con.execute("INSERT INTO feature_snapshots VALUES (1,'M1',"
                "'{\"features\": {\"dev_buy_pct\": 0.0}}','2026-01-01 12:00:01')")
    st = curve.launch_state()
    con.execute("INSERT INTO market_state_snapshots VALUES (1,'M1','curve',?,?,?,?,'create_launch_constants','2026-01-01 12:00:01')",
                (st.virtual_sol, st.virtual_tokens, st.real_tokens_remaining, st.spot_price))
    con.execute("INSERT INTO market_state_snapshots VALUES (2,'M1','curve',?,?,?,?,'observation_absorbed','2026-01-01 12:10:00')",
                (st.virtual_sol, st.virtual_tokens, st.real_tokens_remaining, st.spot_price))
    con.commit(); con.close()
    launches = load_launches(str(db))
    assert len(launches) == 1
    assert launches[0].seed_source == "create_launch_constants"
    assert len(launches[0].path) == 1  # seed row excluded from exit path
    assert launches[0].features["dev_buy_pct"] == 0.0
