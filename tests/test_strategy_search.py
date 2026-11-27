"""Strategy-search harness tests (pre-registration §8).

The load-bearing test: the search engine's (seed entry, baseline exit)
cell must reproduce phase8_experiments.simulate_trade_ext
trade-for-trade on real recorded launches. If that pin breaks, no
search output is trustworthy.
"""
import pathlib
from datetime import datetime, timedelta

import pytest

from backtesting import strategy_search as ss

P8_COPY = pathlib.Path(
    "/home/hatch/workspace/pumpfun-phases/phase8-work/p8_copy.db")


def test_no_probability_import():
    src = (pathlib.Path(ss.__file__).read_text()).splitlines()
    bad = [ln for ln in src if ln.strip().startswith(("import ", "from "))
           and "probabilit" in ln]
    assert bad == []


def test_chronological_segments_sizes():
    launches = [ss.SLaunch(mint=str(i), t0=datetime(2026, 1, 1) + timedelta(minutes=i),
                           features={}, seed_state=None, seed_source=None,
                           seed_spot=None, points=[], migration_at=None)
                for i in range(100)]
    seg = ss.chronological_segments(launches)
    assert len(seg["screen"]) == 40
    assert len(seg["validate"]) == 30
    assert len(seg["holdout"]) == 30
    assert seg["screen"][-1].t0 < seg["validate"][0].t0 < seg["holdout"][0].t0


@pytest.mark.skipif(not P8_COPY.exists(), reason="phase8 research copy absent")
def test_baseline_matches_phase8_trade_for_trade():
    from backtesting.first_block_experiment import load_launches
    from backtesting.phase8_experiments import simulate_trade_ext
    db = str(P8_COPY)
    launches5 = load_launches(db)
    # filters OFF: this test pins ENGINE equivalence on identical inputs;
    # the data-admission filters are tested separately.
    search = {l.mint: l for l in ss.load_search_launches(
        db, apply_basis_filter=False, apply_tick_filter=False)}
    # deterministic sample across the whole population
    sample = launches5[:: max(1, len(launches5) // 200)][:200]
    assert len(sample) >= 100
    mismatches = []
    for l5 in sample:
        ref = simulate_trade_ext(l5)
        mine = ss.simulate_baseline(search[l5.mint])
        if (ref.closed != mine.closed or abs(ref.net_sol - mine.net_sol) > 1e-12
                or ref.exit_reason != mine.exit_reason):
            mismatches.append((l5.mint, ref.net_sol, mine.net_sol,
                               ref.exit_reason, mine.exit_reason))
    assert mismatches == []


def _mk_points(spots, start=datetime(2026, 1, 1, 0, 0, 0), step_s=60):
    pts = []
    for i, sp in enumerate(spots):
        pts.append(ss.Point(when=start + timedelta(seconds=step_s * (i + 1)),
                            kind="spot", state=None, spot=sp, liq=None,
                            state5=None, venue5="curve", spot5=sp))
    return pts


def _mk_launch(spots, seed_spot=100.0):
    return ss.SLaunch(mint="m", t0=datetime(2026, 1, 1, 0, 0, 0), features={},
                      seed_state=None, seed_source=None, seed_spot=seed_spot,
                      points=_mk_points(spots), migration_at=None)


def test_find_dip_first_crossing_only():
    # peak 100 (seed) -> 90 is only -10%; dip 20% first hit at 79
    sl = _mk_launch([90.0, 85.0, 79.0, 50.0])
    assert ss.find_dip(sl, 0.20, 120) == 2
    assert ss.find_dip(sl, 0.60, 120) is None


def test_find_momentum_sustain():
    sl = _mk_launch([101.0, 104.0, 106.0, 103.0, 120.0])
    # +5% threshold = 105: first sustained run of 1 at index 2
    assert ss.find_momentum(sl, 0.05, 1, 180) == 2
    # sustain 2 never happens (106 then 103 breaks the run; 120 alone)
    assert ss.find_momentum(sl, 0.05, 2, 180) is None


def test_find_reversion_requires_stabilisation():
    # drop >= 20% at index 1 (79), stabilisation at index 2 (80 >= 79)
    sl = _mk_launch([95.0, 79.0, 80.0, 70.0])
    assert ss.find_reversion(sl, 0.20, 120) == 2
    # still falling: no stabilisation
    sl2 = _mk_launch([95.0, 79.0, 78.0, 77.0])
    assert ss.find_reversion(sl2, 0.20, 120) is None


def test_search_gates_unvalidated_and_pass():
    base = {"n_eligible": 100, "n_closed": 29, "expectancy_sol": 0.01,
            "profit_factor": 2.0, "max_drawdown_sol": 0.1,
            "unsellable_rate_combined": 0.0}
    g = ss.search_gates(base)
    assert g["verdict"] == "UNVALIDATED"
    base["n_closed"] = 30
    g = ss.search_gates(base)
    assert g["verdict"] == "PASS"
    base["profit_factor"] = 1.1
    g = ss.search_gates(base)
    assert g["verdict"] == "FAIL"


def test_family_a_ladder_rungs_present():
    for t in (0, 30, 35, 40, 45, 50, 55, 60, 65, 70):
        assert f"ladder_corr_{t}" in ss.FAMILY_A
        assert f"ladder_stored_{t}" in ss.FAMILY_A


SEARCH_COPY = pathlib.Path(
    "/home/hatch/workspace/pumpfun-phases/search-work/search_copy.db")
BOGUS_MINT = "x5SM7LzFq8YwJQEf4ANeKActiAnRN3GZAJLHv7Kpump"


@pytest.mark.skipif(not SEARCH_COPY.exists(), reason="search research copy absent")
def test_basis_filter_drops_foreign_basis_states():
    db = str(SEARCH_COPY)
    raw = {l.mint: l for l in ss.load_search_launches(
        db, apply_basis_filter=False, apply_tick_filter=False)}
    clean = {l.mint: l for l in ss.load_search_launches(
        db, apply_basis_filter=True, apply_tick_filter=False)}
    l_raw, l_clean = raw[BOGUS_MINT], clean[BOGUS_MINT]
    # the mint's recorded path contains exactly one foreign-basis state
    # (virtual_tokens - real_tokens_remaining != the token's invariant)
    assert l_clean.n_dropped_basis == 1
    assert len(l_clean.points) == len(l_raw.points) - 1
    assert all(p.spot / l_clean.seed_spot > 0.2 for p in l_clean.points if p.spot)


TICK_MINT = "DYfRZ3PNEioppxYkYMWRHYuMuEaTYZq8wLbZr7rYpump"


@pytest.mark.skipif(not SEARCH_COPY.exists(), reason="search research copy absent")
def test_tick_filter_drops_the_one_isolated_bad_tick():
    db = str(SEARCH_COPY)
    raw = {l.mint: l for l in ss.load_search_launches(
        db, apply_basis_filter=True, apply_tick_filter=False)}
    clean = {l.mint: l for l in ss.load_search_launches(db)}
    l_raw, l_clean = raw[TICK_MINT], clean[TICK_MINT]
    # one pumpswap point at 2.014e-11 sits between points at 2.851e-08;
    # it is the only point in the whole copy the rule removes
    assert l_clean.n_dropped_tick == 1
    assert len(l_clean.points) == len(l_raw.points) - 1
    assert sum(l.n_dropped_tick for l in clean.values()) == 1
    assert all(p.spot / l_clean.seed_spot > 0.1 for p in l_clean.points if p.spot)


def test_entry_finders_registered():
    for name in ("delay_300s", "dip_20pct_60m", "mom_10pct_z2_60m",
                 "rev_30pct_60m", "grad_event", "grad_pumpswap"):
        assert name in ss.ENTRY_FINDERS
