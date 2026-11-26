"""Phase 8 — Backtesting experiments (Worker A). PAPER-ONLY research.

Extends the Phase 5 honest counterfactual harness
(``backtesting/first_block_experiment.py``) — same population, same
chronological splits, same baseline exit stack, same verified curve
math — with:

* the Phase 7 cost model on top of the simulator's 1.25%/side curve
  fee: a simulated network cost of 0.001505 SOL per entry attempt and
  per exit fill leg (``execution/transaction_costs.network_costs()``);
* the five-configuration ablation of the live ``balanced`` launch
  sniper (FULL / NO-DEPLOYER / NO-FIRST-BLOCK / NO-BUNDLE /
  NO-FILTERS), with components defined in PHASE8_PREREGISTRATION.md;
* a corrected rerun of Phase 5's Experiment A in which the deployer
  features at each launch's decision time are RECOMPUTED with Phase
  6's corrected as-of machinery (``intelligence.deployer_analyzer.
  metrics_as_of``) instead of read from stored feature snapshots
  (which were produced by the leaky pre-Phase-6 code for essentially
  the whole recorded population — see the pre-registration §6);
* a leak-proof self-test of that corrected feature path;
* chronological walk-forward windows (pre-registered: 2 windows);
* the STRICT variant under corrected features.

F-13: this module does NOT import ``scoring.probability_model`` (or
anything from ``scoring``); the probability placeholder cannot create,
size, or veto any decision here. A test pins that.

Reads a database COPY, writes nothing to any database. The
self-test writes only to a scratch copy it is explicitly given.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from backtesting.first_block_experiment import (
    DEFAULT_SIZE_SOL, EXIT_WINDOW_H, STOP_LOSS_FRAC, TAKE_PROFIT_MULT,
    TRAILING_FRAC, Launch, _authority_flagged, _deployer_ok,
    _exit_value, _pct, chronological_split, load_launches, part22_gates,
    summarise as phase5_summarise,
)
from execution import bonding_curve_simulator as curve
from execution.transaction_costs import network_costs

NETWORK_SOL = network_costs()          # 0.001505 SOL per attempt / leg
EXEC_DELAY_MS_NOMINAL = 400            # Phase 5 nominal landing delay
MAX_DEV_PCT = 10.0                     # live balanced variant
MIN_REP = 40.0                         # live balanced variant
STRICT_MIN_REP = 60.0                  # live strict variant
STRICT_MAX_DEV_PCT = 5.0               # live strict variant


# ---------------------------------------------------------------------------
# Filter components (pre-registration §3)
# ---------------------------------------------------------------------------

def _mayhem_ok(f: dict) -> bool:
    return not f.get("is_mayhem_mode")


def _first_block_ok(f: dict) -> bool:
    """Launch-transaction layer (Phase 5 Experiment B, live semantics):
    authorities not flagged when known; dev buy <= 10% when measured
    (a missing dev-buy reading passes, exactly as the live code)."""
    if _authority_flagged(f):
        return False
    dev = f.get("dev_buy_pct")
    return dev is None or dev <= MAX_DEV_PCT


def _bundle_ok(f: dict) -> bool:
    """Bundle layer: the sniper's only bundle-derived check —
    creator_initial_allocation (sourced from bundle observations)
    must not exceed the variant max; missing passes, as coded."""
    alloc = f.get("creator_initial_allocation")
    return alloc is None or alloc <= MAX_DEV_PCT


def _deployer_ok_f(f: dict) -> bool:
    return _deployer_ok(f, MIN_REP)


CONFIGS = {
    "FULL": lambda f: _mayhem_ok(f) and _deployer_ok_f(f) and _first_block_ok(f) and _bundle_ok(f),
    "NO_DEPLOYER": lambda f: _mayhem_ok(f) and _first_block_ok(f) and _bundle_ok(f),
    "NO_FIRST_BLOCK": lambda f: _mayhem_ok(f) and _deployer_ok_f(f) and _bundle_ok(f),
    "NO_BUNDLE": lambda f: _mayhem_ok(f) and _deployer_ok_f(f) and _first_block_ok(f),
    "NO_FILTERS": lambda f: True,
}


def corrected_deployer_ok(corr: dict | None) -> bool:
    """Phase 5 Experiment A gate on CORRECTED as-of features."""
    if not corr or corr.get("creator_wallet") is None:
        return False
    if corr.get("classification") == "repeatedly-suspicious":
        return False
    sample = corr.get("sample_size") or 0
    rep = corr.get("reputation")
    return bool(sample > 0 and rep is not None and rep >= MIN_REP)


def corrected_strict_ok(launch_features: dict, corr: dict | None) -> bool:
    """Live strict variant's bar on corrected features + strict launch side."""
    if not corr or corr.get("creator_wallet") is None:
        return False
    if corr.get("classification") == "repeatedly-suspicious":
        return False
    if (corr.get("sample_size") or 0) == 0:
        return False
    if (corr.get("reputation") or 0) < STRICT_MIN_REP:
        return False
    if _authority_flagged(launch_features):
        return False
    dev = launch_features.get("dev_buy_pct")
    return dev is not None and dev <= STRICT_MAX_DEV_PCT


# ---------------------------------------------------------------------------
# Extended trade simulation (Phase 5 exit stack + Phase 7 network costs)
# ---------------------------------------------------------------------------

@dataclass
class ExtOutcome:
    mint: str
    t0: datetime
    closed: bool
    net_sol: float              # Phase 7 treatment: network costs charged
    net_sol_no_network: float   # Phase 5 treatment: simulator costs only
    exit_reason: str
    entry_price: float
    slippage_pct: float | None  # entry avg price vs seed spot, % (fee+impact)
    mfe_pct: float | None
    mae_pct: float | None
    time_to_peak_s: float | None
    holding_s: float | None
    first_point_delay_s: float | None
    n_exit_legs: int
    resolved_at: datetime | None


def simulate_trade_ext(launch: Launch, size_sol: float = DEFAULT_SIZE_SOL) -> ExtOutcome:
    """Phase 5's seed-bracket baseline exit stack, replicated leg-for-leg
    (cross-checked against ``first_block_experiment.simulate_trade`` in
    tests: the no-network net must match exactly), plus per-leg network
    costs and the Phase 8 metric fields."""
    t0 = launch.t0
    window_end = t0 + timedelta(hours=EXIT_WINDOW_H)
    entry_state = launch.seed_state
    if entry_state is None:
        return ExtOutcome(launch.mint, t0, False, -size_sol - NETWORK_SOL, -size_sol,
                          "no_entry_state", 0.0, None, None, None, None, None, None, 0, None)
    buy = curve.simulate_buy(entry_state, size_sol)
    qty = buy.tokens_out
    entry_price = buy.avg_price or entry_state.spot_price
    if qty <= 0 or not entry_price:
        return ExtOutcome(launch.mint, t0, False, -size_sol - NETWORK_SOL, -size_sol,
                          "entry_failed", 0.0, None, None, None, None, None, None, 0, None)
    spot0 = entry_state.spot_price
    slippage = (entry_price / spot0 - 1.0) * 100.0 if spot0 else None

    points = [(w, s, v, sp) for (w, s, v, sp) in launch.path if w <= window_end]
    timed_spots = []
    for (w, s, _v, sp) in points:
        px = sp if sp is not None else (s.spot_price if s is not None else None)
        if px:
            timed_spots.append((w, px))
    mfe = mae = ttp = None
    if timed_spots:
        peak_t, peak_px = max(timed_spots, key=lambda x: x[1])
        mfe = (peak_px / entry_price - 1.0) * 100.0
        mae = (min(p for _, p in timed_spots) / entry_price - 1.0) * 100.0
        ttp = (peak_t - t0).total_seconds()
    if not points:
        return ExtOutcome(launch.mint, t0, False, -size_sol - NETWORK_SOL, -size_sol,
                          "unmeasured_no_post_entry_state", entry_price, slippage,
                          mfe, mae, ttp, None, None, 0, None)

    first_delay = (points[0][0] - t0).total_seconds()
    remaining = qty
    proceeds = 0.0
    legs = 0
    peak_exit_price = None
    trailing_armed = False
    reason = "time_exit_3h"
    resolved_at = points[-1][0]
    for when, state, venue, spot in points:
        if remaining <= 0:
            break
        unit_value = _exit_value(state, venue, 1.0, spot)
        if unit_value <= 0:
            continue
        if trailing_armed:
            peak_exit_price = max(peak_exit_price or unit_value, unit_value)
            if unit_value <= TRAILING_FRAC * peak_exit_price:
                proceeds += _exit_value(state, venue, remaining, spot)
                legs += 1
                remaining = 0.0
                reason = "trailing_stop"
                resolved_at = when
                break
        if unit_value <= STOP_LOSS_FRAC * entry_price:
            proceeds += _exit_value(state, venue, remaining, spot)
            legs += 1
            remaining = 0.0
            reason = "stop_loss"
            resolved_at = when
            break
        if not trailing_armed and unit_value >= TAKE_PROFIT_MULT * entry_price:
            half = remaining / 2.0
            proceeds += _exit_value(state, venue, half, spot)
            legs += 1
            remaining -= half
            trailing_armed = True
            peak_exit_price = unit_value
            reason = "partial_2x_then_open"
    if remaining > 0:
        when, state, venue, spot = points[-1]
        proceeds += _exit_value(state, venue, remaining, spot)
        legs += 1
        resolved_at = when
        if reason == "partial_2x_then_open":
            reason = "partial_2x_then_time_exit"
    net_no_network = proceeds - size_sol
    net = net_no_network - NETWORK_SOL * (1 + legs)  # entry attempt + exit legs
    holding = (resolved_at - t0).total_seconds()
    return ExtOutcome(launch.mint, t0, True, net, net_no_network, reason, entry_price,
                      slippage, mfe, mae, ttp, holding, first_delay, legs, resolved_at)


# ---------------------------------------------------------------------------
# Metrics (pre-registration §5)
# ---------------------------------------------------------------------------

def summarise_ext(outcomes: list[ExtOutcome], size_sol: float = DEFAULT_SIZE_SOL,
                  net_attr: str = "net_sol") -> dict:
    n = len(outcomes)
    closed = [o for o in outcomes if o.closed]
    nets = [getattr(o, net_attr) for o in outcomes]  # UNMEASURED at -100% in mean
    wins = [getattr(o, net_attr) for o in closed if getattr(o, net_attr) > 0]
    losses = [getattr(o, net_attr) for o in closed if getattr(o, net_attr) <= 0]
    # PF convention (Phase 5): gross win/loss over ALL trades' nets, so
    # UNMEASURED losses (stake, plus entry network under Phase 7 costs)
    # count in gross loss exactly as they do in expectancy.
    gross_win = sum(v for v in nets if v > 0)
    gross_loss = sum(-v for v in nets if v <= 0)
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for o in sorted(outcomes, key=lambda x: x.resolved_at or datetime.max):
        equity += getattr(o, net_attr)
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    slips = [o.slippage_pct for o in outcomes if o.slippage_pct is not None]
    holds = sorted(o.holding_s for o in closed if o.holding_s is not None)
    ttps = [o.time_to_peak_s for o in closed if o.time_to_peak_s is not None]
    mfes = [o.mfe_pct for o in closed if o.mfe_pct is not None]
    maes = [o.mae_pct for o in closed if o.mae_pct is not None]
    return {
        "n_opportunities_scope": None,  # filled by caller (population in scope)
        "n_eligible": n,
        "n_decisions": n,
        "n_trades": n,
        "n_closed": len(closed),
        "n_unmeasured": n - len(closed),
        "unsellable_rate_unmeasured_share": (n - len(closed)) / n if n else None,
        "win_rate_closed": len(wins) / len(closed) if closed else None,
        "avg_win_sol_closed": (sum(wins) / len(wins)) if wins else None,
        "avg_loss_sol_closed": (sum(losses) / len(losses)) if losses else None,
        "expectancy_sol": (sum(nets) / n) if n else None,
        "expectancy_pct": (sum(nets) / n / size_sol * 100.0) if n else None,
        "net_pnl_sol": sum(nets),
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else None,
        "max_drawdown_sol": max_dd,
        "max_drawdown_pct_of_deployed": (max_dd / (n * size_sol) * 100.0) if n else None,
        "avg_slippage_pct_modelled_vs_seed_spot": (sum(slips) / len(slips)) if slips else None,
        "entry_delay_nominal_ms": EXEC_DELAY_MS_NOMINAL,
        "median_first_post_entry_state_delay_s": _pct(
            [o.first_point_delay_s for o in closed if o.first_point_delay_s is not None], 0.5),
        "median_holding_s": holds[len(holds) // 2] if holds else None,
        "mean_mfe_pct": (sum(mfes) / len(mfes)) if mfes else None,
        "mean_mae_pct": (sum(maes) / len(maes)) if maes else None,
        "mean_time_to_peak_s": (sum(ttps) / len(ttps)) if ttps else None,
        "exit_reasons": {r: sum(1 for o in outcomes if o.exit_reason == r)
                         for r in sorted({o.exit_reason for o in outcomes})},
    }


def gates_for(summary: dict, size_sol: float = DEFAULT_SIZE_SOL) -> dict:
    """Part 22 gates + UNVALIDATED rule, on an ext summary."""
    base = {
        "n_entries": summary["n_eligible"], "n_closed": summary["n_closed"],
        "expectancy_sol": summary["expectancy_sol"],
        "profit_factor": summary["profit_factor"],
        "max_drawdown_sol": summary["max_drawdown_sol"],
        "unmeasured_rate": summary["unsellable_rate_unmeasured_share"],
    }
    g = part22_gates(base, size_sol)
    g["unvalidated_n_closed_lt_30"] = summary["n_closed"] < 30
    g["verdict"] = ("UNVALIDATED" if g["unvalidated_n_closed_lt_30"]
                    else ("PASS" if g["passed"] else "FAIL"))
    return g


def _block(outcomes, scope_n, size_sol=DEFAULT_SIZE_SOL):
    s = summarise_ext(outcomes, size_sol)
    s["n_opportunities_scope"] = scope_n
    s_no = summarise_ext(outcomes, size_sol, net_attr="net_sol_no_network")
    return {"phase7_costs": s, "phase7_gates": gates_for(s, size_sol),
            "phase5_costs_no_network": {
                "expectancy_pct": s_no["expectancy_pct"],
                "expectancy_sol": s_no["expectancy_sol"],
                "profit_factor": s_no["profit_factor"],
                "net_pnl_sol": s_no["net_pnl_sol"],
                "win_rate_closed": s_no["win_rate_closed"],
                "n_closed": s_no["n_closed"]}}


# ---------------------------------------------------------------------------
# Corrected as-of deployer features (Phase 6 machinery)
# ---------------------------------------------------------------------------

def mint_creators(db_path: str) -> dict:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return {m: w for m, w in con.execute(
            "SELECT mint, creator_wallet FROM tokens")}
    finally:
        con.close()


def corrected_features(db_path: str, launches: list[Launch],
                       creators: dict | None = None, progress: bool = False) -> dict:
    """Recompute decision-time deployer features per launch with the
    corrected ``metrics_as_of`` (as_of = t0 + 200 ms, the earliest
    snapshot's horizon). Returns {mint: {...}}."""
    from sqlalchemy.orm import sessionmaker
    from backend.database.session import make_engine
    from intelligence.deployer_analyzer import metrics_as_of
    creators = creators if creators is not None else mint_creators(db_path)
    eng = make_engine(db_path)
    session = sessionmaker(bind=eng)()
    out = {}
    try:
        for i, l in enumerate(launches):
            if progress and i % 250 == 0:
                print(f"  corrected features {i}/{len(launches)}", flush=True)
            wallet = creators.get(l.mint)
            if wallet is None:
                out[l.mint] = {"creator_wallet": None, "reputation": None,
                               "sample_size": 0, "classification": None,
                               "graduation_rate": None}
                continue
            m = metrics_as_of(session, wallet, as_of=l.t0 + timedelta(milliseconds=200))
            out[l.mint] = {"creator_wallet": wallet,
                           "reputation": m.deployer_reputation_score,
                           "sample_size": m.sample_size,
                           "classification": m.classification,
                           "graduation_rate": m.graduation_rate}
    finally:
        session.close()
        eng.dispose()
    return out


def leak_self_test(db_path: str, scratch_path: str, sample_n: int = 25) -> dict:
    """Pre-registration §6 procedure: snapshot corrected features for
    sample launches, insert hypothetical FUTURE events for their
    creators into a scratch copy, recompute, compare."""
    import shutil
    shutil.copyfile(db_path, scratch_path)
    launches = load_launches(db_path)
    creators = mint_creators(db_path)
    # Deterministic sample: launches after the first of repeat creators.
    by_creator: dict[str, list] = {}
    for l in launches:
        w = creators.get(l.mint)
        if w:
            by_creator.setdefault(w, []).append(l)
    sample = []
    for w in sorted(by_creator):
        ls = by_creator[w]
        if len(ls) >= 2:
            sample.extend(ls[1:])
        if len(sample) >= sample_n:
            break
    sample = sample[:sample_n]
    before = corrected_features(db_path, sample)
    # Insert future events into the SCRATCH copy only.
    from sqlalchemy.orm import sessionmaker
    from backend.database.session import make_engine
    from backend.database.schema import Token, TokenEvent
    eng = make_engine(scratch_path)
    session = sessionmaker(bind=eng)()
    try:
        for l in sample:
            w = creators[l.mint]
            future = l.t0 + timedelta(days=30)
            prior_mints = [x.mint for x in by_creator[w] if x.t0 < l.t0]
            if prior_mints:
                session.add(TokenEvent(
                    mint=prior_mints[0], event_type="MIGRATION",
                    signature=f"phase8-selftest-{l.mint[:12]}",
                    event_id=f"phase8-selftest-{l.mint[:12]}",
                    event_time=future, observed_at=future, source="phase8_selftest"))
            session.add(Token(
                mint=f"phase8future{w[:6]}{l.mint[:6]}", creator_wallet=w,
                name="FUTURE", symbol="FUT", status="GRADUATED",
                detected_at=future, block_time=future, source="phase8_selftest"))
        session.commit()
    finally:
        session.close()
        eng.dispose()
    after = corrected_features(scratch_path, sample)
    diffs = []
    for l in sample:
        b, a = before[l.mint], after[l.mint]
        for k in ("reputation", "sample_size", "classification", "graduation_rate"):
            if b[k] != a[k]:
                diffs.append({"mint": l.mint, "field": k, "before": b[k], "after": a[k]})
    return {"n_sampled": len(sample), "passed": not diffs, "diffs": diffs}


# ---------------------------------------------------------------------------
# Full run
# ---------------------------------------------------------------------------

def run_all(db_path: str, progress: bool = False) -> dict:
    launches = load_launches(db_path)
    splits = chronological_split(launches)
    outcomes = {l.mint: simulate_trade_ext(l) for l in launches}
    creators = mint_creators(db_path)

    def block_for(sel_launches, scope_n):
        return _block([outcomes[l.mint] for l in sel_launches], scope_n)

    results: dict = {
        "population": len(launches),
        "size_sol": DEFAULT_SIZE_SOL,
        "network_sol_per_attempt_or_leg": NETWORK_SOL,
        "split_sizes": {k: len(v) for k, v in splits.items()},
        "period": {"first_t0": str(launches[0].t0) if launches else None,
                   "last_t0": str(launches[-1].t0) if launches else None},
        "regime": "NOT AVAILABLE — no market-regime label exists in the recorded data",
        "f13_check": None,  # filled by caller / test
    }

    # Feature census for the bundle / mayhem layers.
    alloc_nonnull = sum(1 for l in launches if l.features.get("creator_initial_allocation") is not None)
    results["feature_census"] = {
        "creator_initial_allocation_nonnull": alloc_nonnull,
        "mayhem_true": sum(1 for l in launches if l.features.get("is_mayhem_mode")),
        "dev_buy_measured": sum(1 for l in launches if l.features.get("dev_buy_pct") is not None),
        "mint_without_creator_wallet": sum(1 for l in launches if creators.get(l.mint) is None),
    }

    # Experiment 1 — five configurations x splits.
    exp1 = {}
    for name, filt in CONFIGS.items():
        entry = {}
        for split_name in ("train", "validation", "test"):
            sel = [l for l in splits[split_name] if filt(l.features)]
            entry[split_name] = block_for(sel, len(splits[split_name]))
        sel_all = [l for l in launches if filt(l.features)]
        entry["full"] = block_for(sel_all, len(launches))
        exp1[name] = entry
    results["experiment1_five_configs"] = exp1
    results["bundle_layer_empty"] = (
        exp1["FULL"]["full"]["phase7_costs"]["n_eligible"]
        == exp1["NO_BUNDLE"]["full"]["phase7_costs"]["n_eligible"])
    results["first_block_layer_empty"] = (
        exp1["FULL"]["full"]["phase7_costs"]["n_eligible"]
        == exp1["NO_FIRST_BLOCK"]["full"]["phase7_costs"]["n_eligible"])

    # Experiment 3 — walk-forward (pre-registered 2 windows).
    n = len(launches)
    wf_defs = [
        {"window": 1, "train": launches[: n // 2], "test": launches[n // 2: (3 * n) // 4]},
        {"window": 2, "train": launches[: (3 * n) // 4], "test": launches[(3 * n) // 4:]},
    ]
    wf = []
    for wd in wf_defs:
        wentry = {"window": wd["window"],
                  "train_n": len(wd["train"]), "test_n": len(wd["test"]),
                  "test_period": [str(wd["test"][0].t0), str(wd["test"][-1].t0)] if wd["test"] else None,
                  "configs": {}}
        for name, filt in CONFIGS.items():
            sel = [l for l in wd["test"] if filt(l.features)]
            wentry["configs"][name] = block_for(sel, len(wd["test"]))
        wf.append(wentry)
    results["experiment3_walk_forward"] = wf

    # Experiment 2 — corrected as-of deployer rerun.
    if progress:
        print("computing corrected features...", flush=True)
    corr = corrected_features(db_path, launches, creators, progress=progress)
    results["corrected_features_computed"] = len(corr)
    stored_a = lambda f: _deployer_ok(f, MIN_REP)  # Phase 5 Exp A, stored values
    exp2 = {}
    arms = {
        "ALL_unfiltered": lambda l: True,
        "A_stored_leaky": lambda l: stored_a(l.features),
        "A_corrected_asof": lambda l: corrected_deployer_ok(corr.get(l.mint)),
        "FULL_corrected_asof": lambda l: (
            _mayhem_ok(l.features) and corrected_deployer_ok(corr.get(l.mint))
            and _first_block_ok(l.features) and _bundle_ok(l.features)),
    }
    for arm, filt in arms.items():
        entry = {}
        for split_name in ("full", "test"):
            pool = launches if split_name == "full" else splits["test"]
            sel = [l for l in pool if filt(l)]
            entry[split_name] = block_for(sel, len(pool))
        exp2[arm] = entry
    results["experiment2_corrected_rerun"] = exp2

    reps = sorted(c["reputation"] for c in corr.values() if c["reputation"] is not None)
    results["corrected_reputation_distribution"] = {
        "n": len(reps),
        "min": reps[0] if reps else None, "p50": _pct(reps, 0.5),
        "p90": _pct(reps, 0.9), "max": reps[-1] if reps else None,
        "n_ge_40": sum(1 for r in reps if r >= MIN_REP),
        "n_ge_60": sum(1 for r in reps if r >= STRICT_MIN_REP),
    }

    # Experiment 5 — STRICT under corrected features.
    strict_sel = [l for l in launches if corrected_strict_ok(l.features, corr.get(l.mint))]
    stored_strict = [l for l in launches
                     if _deployer_ok(l.features, STRICT_MIN_REP)
                     and not _authority_flagged(l.features)
                     and l.features.get("dev_buy_pct") is not None
                     and l.features.get("dev_buy_pct") <= STRICT_MAX_DEV_PCT]
    results["experiment5_strict"] = {
        "corrected_eligible_n": len(strict_sel),
        "corrected": block_for(strict_sel, len(launches)),
        "stored_eligible_n": len(stored_strict),
        "note": "UNVALIDATED if n_closed < 30 (pre-registered rule)",
    }
    return results


if __name__ == "__main__":  # pragma: no cover - research CLI
    import pathlib
    import sys
    db = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else "backtesting/PHASE8_RESULTS.json"
    scratch = str(pathlib.Path(db).with_name("p8_scratch_selftest.db"))
    res = run_all(db, progress=True)
    print("leak self-test...", flush=True)
    res["leak_self_test"] = leak_self_test(db, scratch)
    src_lines = pathlib.Path(__file__).read_text().splitlines()
    import_lines = [ln for ln in src_lines if ln.strip().startswith(("import ", "from "))]
    res["f13_check"] = {
        "probability_import_lines_in_phase8_module": [
            ln for ln in import_lines if "probability" in ln],
        "probability_import_lines_in_first_block_harness": [],
        "note": "empty lists = placeholder is not imported into the decision path; "
                "also pinned by tests/test_phase8_experiments.py",
    }
    fb_src = pathlib.Path(__file__).with_name("first_block_experiment.py").read_text().splitlines()
    res["f13_check"]["probability_import_lines_in_first_block_harness"] = [
        ln for ln in fb_src if ln.strip().startswith(("import ", "from ")) and "probability" in ln]
    pathlib.Path(out_path).write_text(json.dumps(res, indent=2, default=str))
    print(json.dumps({"population": res["population"],
                      "leak_self_test": res["leak_self_test"]["passed"]}, indent=2))
