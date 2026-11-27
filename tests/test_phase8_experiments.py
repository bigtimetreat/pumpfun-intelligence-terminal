"""Phase 8 experiment-harness tests — synthetic fixtures only.

Pins: (1) the extended simulator reproduces Phase 5's simulator nets
exactly before network costs, and charges exactly 0.001505 SOL per
entry attempt + per exit leg on top; (2) the five ablation configs
decompose as pre-registered, with the bundle layer inert when the
allocation is unmeasured; (3) UNMEASURED handling; (4) the UNVALIDATED
rule; (5) F-13 — no probability-model import in the decision path;
(6) corrected-gate semantics on plain dicts (no DB needed).
"""
import pathlib
from datetime import datetime, timedelta

from backtesting.first_block_experiment import Launch, simulate_trade
from backtesting.phase8_experiments import (
    CONFIGS, NETWORK_SOL, corrected_deployer_ok, corrected_strict_ok,
    gates_for, simulate_trade_ext, summarise_ext,
)
from execution import bonding_curve_simulator as curve

T0 = datetime(2026, 1, 1, 12, 0, 0)
SIZE = 0.0472


def _launch(path_states, features=None):
    path = [(T0 + timedelta(seconds=s), st, "curve", st.spot_price)
            for s, st in path_states]
    return Launch(mint="MINT", t0=T0, features=features or {},
                  feature_built_at=T0, seed_state=curve.launch_state(),
                  seed_source="create_launch_constants", path=path)


def _state_at_price(multiple):
    base = curve.launch_state()
    k = base.k
    vsol = base.virtual_sol * (multiple ** 0.5)
    return curve.CurveState(virtual_sol=vsol, virtual_tokens=k / vsol,
                            real_tokens_remaining=base.real_tokens_remaining)


def test_network_constant_is_phase7_value():
    assert NETWORK_SOL == 0.001505


def test_ext_matches_phase5_net_before_network_costs():
    for states in ([(3600, curve.launch_state())],
                   [(60, _state_at_price(0.5)), (3600, _state_at_price(0.5))],
                   [(60, _state_at_price(2.5)), (120, _state_at_price(3.0)),
                    (180, _state_at_price(1.5))]):
        launch = _launch(states)
        p5 = simulate_trade(launch, SIZE)
        ext = simulate_trade_ext(launch, SIZE)
        assert ext.closed == p5.closed
        assert abs(ext.net_sol_no_network - p5.net_sol) < 1e-12
        # Phase 7 treatment = Phase 5 net - entry network - per-leg exit network.
        assert abs(ext.net_sol - (p5.net_sol - NETWORK_SOL * (1 + ext.n_exit_legs))) < 1e-12
        assert ext.exit_reason == p5.exit_reason


def test_partial_exit_charges_two_exit_legs():
    ext = simulate_trade_ext(_launch([(60, _state_at_price(2.5)),
                                      (120, _state_at_price(3.0)),
                                      (180, _state_at_price(1.5))]), SIZE)
    assert ext.exit_reason == "trailing_stop"
    assert ext.n_exit_legs == 2  # partial 2x leg + trailing leg


def test_unmeasured_counts_full_loss_plus_entry_network():
    ext = simulate_trade_ext(_launch([]), SIZE)
    assert not ext.closed
    assert ext.net_sol_no_network == -SIZE
    assert ext.net_sol == -SIZE - NETWORK_SOL
    s = summarise_ext([ext], SIZE)
    assert s["unsellable_rate_unmeasured_share"] == 1.0
    assert s["n_closed"] == 0


def _good_features(**over):
    f = {"creator_classification": "established-favourable",
         "creator_sample_size": 5, "deployer_reputation_score": 55.0,
         "dev_buy_pct": 2.0, "creator_initial_allocation": None}
    f.update(over)
    return f


def test_config_decomposition():
    good = _good_features()
    assert all(filt(good) for filt in CONFIGS.values())
    # Deployer fails -> only NO_DEPLOYER and NO_FILTERS pass.
    bad_rep = _good_features(deployer_reputation_score=30.0)
    assert not CONFIGS["FULL"](bad_rep) and CONFIGS["NO_DEPLOYER"](bad_rep)
    assert not CONFIGS["NO_FIRST_BLOCK"](bad_rep) and not CONFIGS["NO_BUNDLE"](bad_rep)
    # First-block fails (dev buy too big) -> only NO_FIRST_BLOCK / NO_FILTERS pass.
    big_dev = _good_features(dev_buy_pct=50.0)
    assert not CONFIGS["FULL"](big_dev) and CONFIGS["NO_FIRST_BLOCK"](big_dev)
    assert not CONFIGS["NO_DEPLOYER"](big_dev) and not CONFIGS["NO_BUNDLE"](big_dev)
    # Bundle layer: measured oversize allocation blocks FULL but not NO_BUNDLE.
    big_alloc = _good_features(creator_initial_allocation=50.0)
    assert not CONFIGS["FULL"](big_alloc) and CONFIGS["NO_BUNDLE"](big_alloc)
    # Unmeasured allocation passes everywhere (live semantics; Phase 5/8 census: always None).
    assert CONFIGS["FULL"](_good_features(creator_initial_allocation=None))


def test_unvalidated_rule_below_30_closed():
    outs = [simulate_trade_ext(_launch([(3600, curve.launch_state())]), SIZE)
            for _ in range(10)]
    g = gates_for(summarise_ext(outs, SIZE), SIZE)
    assert g["unvalidated_n_closed_lt_30"] and g["verdict"] == "UNVALIDATED"


def test_corrected_gates_on_dicts():
    corr = {"creator_wallet": "W", "reputation": 55.0, "sample_size": 3,
            "classification": "established-favourable", "graduation_rate": 0.0}
    assert corrected_deployer_ok(corr)
    assert not corrected_deployer_ok({**corr, "reputation": 39.0})
    assert not corrected_deployer_ok({**corr, "creator_wallet": None})
    assert not corrected_deployer_ok(None)
    strict_corr = {**corr, "reputation": 65.0}
    assert corrected_strict_ok({"dev_buy_pct": 3.0}, strict_corr)
    assert not corrected_strict_ok({"dev_buy_pct": None}, strict_corr)  # strict: unknown fails
    assert not corrected_strict_ok({"dev_buy_pct": 3.0}, corr)  # rep 55 < 60


def test_f13_no_probability_import_in_decision_path():
    for name in ("phase8_experiments.py", "first_block_experiment.py"):
        src = (pathlib.Path(__file__).parent.parent / "backtesting" / name).read_text()
        imports = [ln for ln in src.splitlines()
                   if ln.strip().startswith(("import ", "from "))]
        assert not any("probability" in ln for ln in imports), name
