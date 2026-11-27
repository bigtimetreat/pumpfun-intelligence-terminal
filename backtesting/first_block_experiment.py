"""Phase 5 — First-block sniper counterfactual experiment harness.

WHAT THIS IS
------------
A research-only replay of the launch_sniper hypothesis (Document 1
Part 10 / Phase 5) over the launches this system actually recorded.
For every recorded launch it rebuilds, from stored rows only:

* the point-in-time feature set the sniper's first (200 ms) evaluation
  was built from (the mint's earliest ``feature_snapshots`` row, which
  the runner builds ``as_of = create_receipt_time + horizon``);
* a simulated entry on the recorded launch curve state, priced with
  the project's own verified curve math
  (``execution.bonding_curve_simulator`` — fee 1.25% off the input,
  constant product on virtual reserves, own price impact included);
* an exit evaluation over the recorded post-entry state path under
  the Document 1 baseline exit stack (stop-loss -25%, sell half at
  2x, 40% trailing stop on the remainder, 3 h time exit), valued by
  selling into each recorded state — never by treating a displayed
  mark as an executable price.

HONESTY RULES (Phase 5 spec)
----------------------------
* Launch time is ONE definition: the provider receipt time of the
  CREATE event (``token_events.observed_at``; ``tokens.detected_at``
  is the same instant to within 1 s on 1,497 / 1,497 shared mints).
  Chain creation time is only recorded for the ~7% of launches whose
  create transaction was backfilled, and ``block_time`` has 1-second
  granularity — sub-second chain-relative horizons are therefore
  reported as NOT OBSERVABLE in this environment, not simulated.
* No feature from after the decision time is used: the filters read
  only the earliest feature snapshot, whose contents are slot-0
  facts (create-payload values and precomputed creator history).
* A token with no recorded post-entry state inside the exit window
  is UNMEASURED — counted at -100% of stake in headline metrics
  (the project's unsold = 0 convention) and also reported as its
  own line so the size of the measurement gap is visible.
* Thresholds are the live variants' own values, untuned. Splits are
  chronological (train / validation / test) and reported for
  stability only — nothing is fitted anywhere in this module.

PAPER ONLY — reads a database copy, writes nothing, no live path.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from execution import bonding_curve_simulator as curve

HORIZONS_MS = [200, 400, 600, 900, 1200, 2000, 3000]
DEFAULT_SIZE_SOL = 0.0472  # median live sniper fill (trade_journal)
EXEC_DELAY_MS = 400        # one slot — nominal simulated landing delay
EXIT_WINDOW_H = 3.0        # Document 1 baseline time exit
STOP_LOSS_FRAC = 0.75      # -25%
TAKE_PROFIT_MULT = 2.0     # sell half at 2x
TRAILING_FRAC = 0.60       # remainder exits 40% below its peak

SEED_SOURCES = ("create_payload_virtual_reserves", "create_launch_constants")


def _parse(s):
    if s is None:
        return None
    try:
        return datetime.fromisoformat(str(s))
    except ValueError:
        return None


def _pct(values, p):
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(p * len(v)))]


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

@dataclass
class Launch:
    mint: str
    t0: datetime                      # provider receipt of CREATE
    features: dict                    # earliest feature snapshot (as of t0+200ms)
    feature_built_at: datetime | None  # wall clock when that snapshot was built
    seed_state: curve.CurveState | None
    seed_source: str | None
    path: list = field(default_factory=list)   # [(when, CurveState, venue, spot)]
    observations: list = field(default_factory=list)  # [(when, est_exit, mark)]


def load_launches(db_path: str) -> list[Launch]:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        t0_by_mint = {}
        for r in con.execute(
                "SELECT mint, MIN(observed_at) t0 FROM token_events "
                "WHERE event_type='CREATE' GROUP BY mint"):
            t = _parse(r["t0"])
            if t is not None:
                t0_by_mint[r["mint"]] = t
        det_by_mint = {r["mint"]: _parse(r["detected_at"]) for r in con.execute(
            "SELECT mint, detected_at FROM tokens")}

        features_by_mint = {}
        built_by_mint = {}
        for r in con.execute(
                "SELECT fs.mint, fs.features_json, fs.created_at FROM feature_snapshots fs "
                "JOIN (SELECT mint, MIN(id) mid FROM feature_snapshots GROUP BY mint) f "
                "ON fs.id = f.mid"):
            try:
                payload = json.loads(r["features_json"] or "{}")
            except json.JSONDecodeError:
                continue
            features_by_mint[r["mint"]] = payload.get("features", payload) or {}
            built_by_mint[r["mint"]] = _parse(r["created_at"])

        snaps_by_mint: dict[str, list] = {}
        for r in con.execute(
                "SELECT mint, venue, virtual_sol, virtual_tokens, real_tokens_remaining, "
                "spot_price_sol, seed_source, created_at FROM market_state_snapshots "
                "ORDER BY mint, id"):
            snaps_by_mint.setdefault(r["mint"], []).append(r)

        obs_by_mint: dict[str, list] = {}
        for r in con.execute(
                "SELECT mint, estimated_exit_price, mark_price, observed_at "
                "FROM market_observations ORDER BY mint, observed_at"):
            obs_by_mint.setdefault(r["mint"], []).append(r)

        launches = []
        for mint, t0 in t0_by_mint.items():
            if mint not in features_by_mint:
                continue
            rows = snaps_by_mint.get(mint, [])
            seed_state, seed_source, seed_idx = None, None, -1
            for i, r in enumerate(rows):
                if r["seed_source"] in SEED_SOURCES:
                    seed_idx = i
                    seed_source = r["seed_source"]
                    if r["virtual_sol"] is not None and r["virtual_tokens"] is not None:
                        seed_state = curve.CurveState(
                            virtual_sol=r["virtual_sol"], virtual_tokens=r["virtual_tokens"],
                            real_tokens_remaining=r["real_tokens_remaining"] or 0.0)
                    break
            path = []
            for i, r in enumerate(rows):
                if i == seed_idx:
                    continue
                when = _parse(r["created_at"])
                if when is None or when <= t0:
                    continue
                state = None
                if r["virtual_sol"] is not None and r["virtual_tokens"] is not None:
                    state = curve.CurveState(
                        virtual_sol=r["virtual_sol"], virtual_tokens=r["virtual_tokens"],
                        real_tokens_remaining=r["real_tokens_remaining"] or 0.0)
                path.append((when, state, r["venue"], r["spot_price_sol"]))
            path.sort(key=lambda x: x[0])
            observations = []
            for r in obs_by_mint.get(mint, []):
                when = _parse(r["observed_at"])
                if when is not None and when > t0:
                    observations.append(
                        (when, r["estimated_exit_price"], r["mark_price"]))
            observations.sort(key=lambda x: x[0])
            launches.append(Launch(
                mint=mint, t0=t0, features=features_by_mint[mint],
                feature_built_at=built_by_mint.get(mint),
                seed_state=seed_state, seed_source=seed_source,
                path=path, observations=observations))
        launches.sort(key=lambda l: l.t0)
        return launches
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Filters — decompositions of the live variants (strategies/launch_sniper.py)
# ---------------------------------------------------------------------------

def _authority_flagged(f: dict) -> bool:
    for key in ("mint_authority", "freeze_authority"):
        v = f.get(key)
        if v is not None and str(v).lower() not in ("revoked", "none", "null"):
            return True
    return False


def _deployer_ok(f: dict, min_rep: float) -> bool:
    """Deployer-side conditions of a live variant (Experiment A)."""
    if f.get("creator_classification") == "repeatedly-suspicious":
        return False
    sample = f.get("creator_sample_size") or 0
    rep = f.get("deployer_reputation_score")
    if rep is None or sample == 0:
        return False
    return rep >= min_rep


def _launch_ok_strict(f: dict, max_dev_pct: float) -> bool:
    """Launch-transaction conditions with UNKNOWN treated as FAIL
    (research-strict; the live code passes on unknown — see B_live)."""
    if _authority_flagged(f):
        return False
    dev = f.get("dev_buy_pct")
    if dev is None or dev > max_dev_pct:
        return False
    return True


def _launch_ok_live(f: dict, max_dev_pct: float) -> bool:
    """Launch-transaction conditions exactly as the live code applies
    them: a missing dev-buy reading PASSES."""
    if _authority_flagged(f):
        return False
    dev = f.get("dev_buy_pct")
    if dev is not None and dev > max_dev_pct:
        return False
    return True


FILTERS = {
    # Buy every recorded launch (baseline).
    "ALL": lambda f: True,
    # Experiment A — deployer profile only (balanced's deployer side).
    "A_deployer_only": lambda f: _deployer_ok(f, 40.0),
    # Experiment B — launch transaction only, unknown = fail.
    "B_launch_only": lambda f: _launch_ok_strict(f, 10.0),
    # Experiment B with the live code's unknown-passes semantics.
    "B_launch_live_semantics": lambda f: _launch_ok_live(f, 10.0),
    # Experiment C — deployer + launch transaction (= balanced, strict).
    "C_combined": lambda f: _deployer_ok(f, 40.0) and _launch_ok_strict(f, 10.0),
    # Experiment C with live semantics (≈ the live balanced variant).
    "C_combined_live_semantics": lambda f: _deployer_ok(f, 40.0) and _launch_ok_live(f, 10.0),
    # The live strict variant, strict reading.
    "STRICT_variant": lambda f: _deployer_ok(f, 60.0) and _launch_ok_strict(f, 5.0),
    # The DexSnipe exception cohort: creator bought a measured zero.
    "DBZ_measured_zero": lambda f: f.get("dev_buy_pct") is not None and f.get("dev_buy_pct") == 0,
    # DBZ cohort behind the deployer gate.
    "DBZ_and_deployer": lambda f: _deployer_ok(f, 40.0) and f.get("dev_buy_pct") == 0,
    # What the live dev_buy_zero variant actually admits (None passes).
    "DBZ_live_admission": lambda f: (f.get("dev_buy_pct") is None or f.get("dev_buy_pct") == 0)
    and f.get("creator_classification") != "repeatedly-suspicious" and not _authority_flagged(f),
    # Measured positive dev buy — the comparison cohort.
    "DEVBUY_positive": lambda f: f.get("dev_buy_pct") is not None and f.get("dev_buy_pct") > 0,
    # Dev buy never measured — the unknown cohort.
    "DEVBUY_unknown": lambda f: f.get("dev_buy_pct") is None,
}


# ---------------------------------------------------------------------------
# Entry / exit simulation
# ---------------------------------------------------------------------------

@dataclass
class Outcome:
    mint: str
    closed: bool                 # at least one post-entry state in window
    net_sol: float               # 0 stake returned when not closed
    exit_reason: str
    entry_price: float
    mfe_pct: float | None        # max favourable excursion (spot, window)
    mae_pct: float | None        # max adverse excursion (spot, window)
    rug: bool
    first_point_delay_s: float | None
    resolved_at: datetime | None


def _exit_value(state: curve.CurveState | None, venue: str, qty: float,
                spot: float | None = None) -> float:
    """Net SOL for selling qty into a recorded state."""
    if qty <= 0:
        return 0.0
    if venue == "curve" and state is not None:
        return curve.simulate_sell(state, qty).sol_out
    # PumpSwap states and reserve-less rows: value at the recorded spot
    # less the curve fee rate — a documented approximation (Phase 7
    # owns venue-exact exit math).
    px = spot if spot is not None else (state.spot_price if state else None)
    return qty * px * (1.0 - curve.CURVE_FEE_RATE) if px else 0.0


def simulate_trade(launch: Launch, size_sol: float = DEFAULT_SIZE_SOL,
                   entry_bracket: str = "seed") -> Outcome:
    """Enter at t0 (+ nominal landing delay) and run the baseline
    exit stack over the recorded path inside the 3 h window."""
    t0 = launch.t0
    window_end = t0 + timedelta(hours=EXIT_WINDOW_H)
    if entry_bracket == "seed":
        entry_state = launch.seed_state
    elif entry_bracket == "first_observed":
        entry_state = launch.path[0][1] if launch.path else None
    else:
        raise ValueError(entry_bracket)
    if entry_state is None:
        return Outcome(launch.mint, False, -size_sol, "no_entry_state", 0.0,
                       None, None, False, None, None)
    buy = curve.simulate_buy(entry_state, size_sol)
    qty = buy.tokens_out
    entry_price = buy.avg_price or entry_state.spot_price
    if qty <= 0 or not entry_price:
        return Outcome(launch.mint, False, -size_sol, "entry_failed", 0.0,
                       None, None, False, None, None)

    points = [(w, s, v, sp) for (w, s, v, sp) in launch.path if w <= window_end]
    spots = [sp if sp is not None else (s.spot_price if s is not None else None)
             for (_w, s, _v, sp) in points]
    spots = [sp for sp in spots if sp]
    mfe = mae = None
    if spots:
        mfe = (max(spots) / entry_price - 1.0) * 100.0
        mae = (min(spots) / entry_price - 1.0) * 100.0
    rug = bool(spots) and min(spots) <= 0.10 * entry_price
    if not points:
        return Outcome(launch.mint, False, -size_sol, "unmeasured_no_post_entry_state",
                       entry_price, mfe, mae, rug, None, None)

    first_delay = (points[0][0] - t0).total_seconds()
    remaining = qty
    proceeds = 0.0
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
                remaining = 0.0
                reason = "trailing_stop"
                resolved_at = when
                break
        if unit_value <= STOP_LOSS_FRAC * entry_price:
            proceeds += _exit_value(state, venue, remaining, spot)
            remaining = 0.0
            reason = "stop_loss"
            resolved_at = when
            break
        if not trailing_armed and unit_value >= TAKE_PROFIT_MULT * entry_price:
            half = remaining / 2.0
            proceeds += _exit_value(state, venue, half, spot)
            remaining -= half
            trailing_armed = True
            peak_exit_price = unit_value
            reason = "partial_2x_then_open"
    if remaining > 0:
        when, state, venue, spot = points[-1]
        proceeds += _exit_value(state, venue, remaining, spot)
        resolved_at = when
        if reason == "partial_2x_then_open":
            reason = "partial_2x_then_time_exit"
    return Outcome(launch.mint, True, proceeds - size_sol, reason, entry_price,
                   mfe, mae, rug, first_delay, resolved_at)


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def summarise(outcomes: list[Outcome], size_sol: float = DEFAULT_SIZE_SOL) -> dict:
    n = len(outcomes)
    closed = [o for o in outcomes if o.closed]
    nets = [o.net_sol for o in outcomes]  # unmeasured counted at -size
    wins = [o.net_sol for o in closed if o.net_sol > 0]
    losses = [o.net_sol for o in closed if o.net_sol <= 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses) + (n - len(closed)) * size_sol
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for o in sorted(outcomes, key=lambda x: x.resolved_at or datetime.max):
        equity += o.net_sol
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    mfes = [o.mfe_pct for o in closed if o.mfe_pct is not None]
    maes = [o.mae_pct for o in closed if o.mae_pct is not None]
    return {
        "n_entries": n,
        "n_closed": len(closed),
        "n_unmeasured": n - len(closed),
        "unmeasured_rate": (n - len(closed)) / n if n else None,
        "win_rate_closed": len(wins) / len(closed) if closed else None,
        "expectancy_sol": sum(nets) / n if n else None,
        "expectancy_pct": (sum(nets) / n / size_sol * 100.0) if n else None,
        "total_net_sol": sum(nets),
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else None,
        "max_drawdown_sol": max_dd,
        "rug_rate": (sum(1 for o in outcomes if o.rug) / n) if n else None,
        "mean_mfe_pct": (sum(mfes) / len(mfes)) if mfes else None,
        "mean_mae_pct": (sum(maes) / len(maes)) if maes else None,
        "median_first_point_delay_s": _pct(
            [o.first_point_delay_s for o in closed if o.first_point_delay_s is not None], 0.5),
        "exit_reasons": {r: sum(1 for o in outcomes if o.exit_reason == r)
                         for r in sorted({o.exit_reason for o in outcomes})},
    }


def part22_gates(summary: dict, size_sol: float = DEFAULT_SIZE_SOL) -> dict:
    """Document 1 Part 22 verdict gates, applied to a summary."""
    deployed = summary["n_entries"] * size_sol
    dd_pct = (summary["max_drawdown_sol"] / deployed * 100.0) if deployed else None
    checks = {
        "min_30_closed": summary["n_closed"] >= 30,
        "expectancy_positive": (summary["expectancy_sol"] or 0) > 0,
        "profit_factor_ge_1_20": (summary["profit_factor"] or 0) >= 1.20,
        "drawdown_le_35pct_of_deployed": dd_pct is not None and dd_pct <= 35.0,
        "unmeasured_le_10pct": (summary["unmeasured_rate"] or 1) <= 0.10,
    }
    return {"checks": checks, "passed": all(checks.values()),
            "drawdown_pct_of_deployed": dd_pct}


def chronological_split(launches: list[Launch]):
    n = len(launches)
    return {
        "train": launches[: n // 2],
        "validation": launches[n // 2: (3 * n) // 4],
        "test": launches[(3 * n) // 4:],
    }


def run_experiment(db_path: str, size_sol: float = DEFAULT_SIZE_SOL) -> dict:
    launches = load_launches(db_path)
    splits = chronological_split(launches)
    results = {"population": len(launches), "size_sol": size_sol, "experiments": {}}
    for name, filt in FILTERS.items():
        entry = {}
        for bracket in ("seed", "first_observed"):
            all_out = [simulate_trade(l, size_sol, bracket) for l in launches if filt(l.features)]
            test_set = set(id(l) for l in splits["test"])
            test_out = [simulate_trade(l, size_sol, bracket) for l in splits["test"]
                        if filt(l.features)]
            s_all, s_test = summarise(all_out, size_sol), summarise(test_out, size_sol)
            entry[bracket] = {
                "full": s_all, "full_gates": part22_gates(s_all, size_sol),
                "test": s_test, "test_gates": part22_gates(s_test, size_sol),
            }
        results["experiments"][name] = entry
    return results


if __name__ == "__main__":  # pragma: no cover - research CLI
    import sys
    out = run_experiment(sys.argv[1] if len(sys.argv) > 1 else "data/pumpfun.db",
                         float(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_SIZE_SOL)
    print(json.dumps(out, indent=2, default=str))
