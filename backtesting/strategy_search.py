"""Exhaustive Strategy Search — pre-registered harness. PAPER-ONLY research.

Implements backtesting/SEARCH_PREREGISTRATION.md exactly:

* population = launches (CREATE event + earliest feature snapshot) from
  a read-only DB copy, chronological splits SCREEN 40% / VALIDATE 30% /
  HOLDOUT 30% (holdout evaluated once, at the end, for the frozen
  shortlist only);
* Phase 7 cost model (curve fee 1.25%/side inside the simulators,
  network 0.001505 SOL per entry attempt and per exit fill leg,
  UNMEASURED at -100%, dust legs valued at 0);
* decision-time features only: stored slot-0 create-payload facts plus
  creator history recomputed with Phase 6's corrected as-of machinery
  (cached JSON produced by the extraction step; stored snapshot
  creator-history values are used ONLY in the labelled stored ladder);
* families A (launch filters), B (path entries), C (entry x exit
  crossing), D (sizing sensitivity, screen+validate only), E
  (post-cutover curve_state_updates sub-study, exploratory).

F-13: this module does NOT import scoring.probability_model (or
anything from scoring). A test pins that.

Reads a database copy and a corrected-features cache; writes only the
results JSON / shortlist file paths it is handed. No live path.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from backtesting.first_block_experiment import (
    DEFAULT_SIZE_SOL, Launch, _pct, load_launches)
from backtesting.phase8_experiments import NETWORK_SOL, simulate_trade_ext
from execution import bonding_curve_simulator as curve
from execution import pumpswap_simulator as pumpswap

EXIT_WINDOW_H = 3.0
DUST = 1e-6
SEED_SOURCES = ("create_payload_virtual_reserves", "create_launch_constants")


def _parse(s):
    if s is None:
        return None
    try:
        return datetime.fromisoformat(str(s))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Loading — unified points carrying BOTH valuation views of each snapshot
# row: the Phase 5/8 view (state5, venue5, spot5) used by the baseline
# exit (continuity with Phases 5/8, cross-checked trade-for-trade
# against simulate_trade_ext) and the Phase 7 view (kind, state, spot,
# liq) used by every other exit spec (venue-exact pumpswap math).
# ---------------------------------------------------------------------------

@dataclass
class Point:
    when: datetime
    kind: str                 # 'curve' | 'pumpswap' | 'spot' | 'none'
    state: object             # CurveState | PoolState | None (Phase 7 view)
    spot: float | None        # Phase 7 view spot (falls back to state spot)
    liq: float | None
    state5: object            # CurveState | None (Phase 5 view)
    venue5: str
    spot5: float | None


@dataclass
class SLaunch:
    mint: str
    t0: datetime
    features: dict            # earliest feature snapshot (stored)
    seed_state: object        # CurveState | None
    seed_source: str | None
    seed_spot: float | None
    points: list              # [Point], when > t0, chronological
    migration_at: datetime | None
    n_dropped_basis: int = 0  # points dropped by the basis filter
    n_dropped_tick: int = 0   # points dropped by the isolated-tick filter


BASIS_TOL_FRAC = 0.01  # of seed virtual_tokens; deviations are bimodal
                       # (~0 vs ~175% of seed vtok — census in the
                       # pre-registration amendment)


def _basis_consistent(state5, seed_state) -> bool:
    """Protocol invariant: virtual_tokens - real_tokens_remaining is a
    per-token constant fixed at creation. A curve state violating the
    token's own invariant is on a foreign reserve basis (the F-64
    garbage-state family) and is not an observation of this curve."""
    if state5 is None or seed_state is None:
        return True  # untestable -> keep
    off = seed_state.virtual_tokens - seed_state.real_tokens_remaining
    dev = abs((state5.virtual_tokens - state5.real_tokens_remaining) - off)
    return dev <= BASIS_TOL_FRAC * seed_state.virtual_tokens


def _drop_isolated_ticks(points: list) -> tuple[list, int]:
    """Isolated bad-tick filter (pre-registration Amendment 2): drop a
    spot-bearing point when BOTH chronological neighbours agree with
    each other within 2x yet each disagrees with the point by >10x in
    the same direction. Symmetric (spikes and dips); a genuine level
    shift survives because the following point confirms it. Census on
    the search copy: exactly 1 of 14,603 points qualifies."""
    spotted = [(i, p) for i, p in enumerate(points) if p.spot]
    drop_idx = set()
    for j in range(1, len(spotted) - 1):
        _, prev = spotted[j - 1]
        i_cur, cur = spotted[j]
        _, nxt = spotted[j + 1]
        if not (0.5 <= prev.spot / nxt.spot <= 2.0):
            continue
        r_prev, r_next = cur.spot / prev.spot, cur.spot / nxt.spot
        if (r_prev > 10 and r_next > 10) or (r_prev < 0.1 and r_next < 0.1):
            drop_idx.add(i_cur)
    if not drop_idx:
        return points, 0
    return [p for i, p in enumerate(points) if i not in drop_idx], len(drop_idx)


def load_search_launches(db_path: str, apply_basis_filter: bool = True,
                         apply_tick_filter: bool = True) -> list[SLaunch]:
    launches5 = {l.mint: l for l in load_launches(db_path)}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        mig = {}
        for r in con.execute(
                "SELECT mint, MIN(observed_at) t FROM token_events "
                "WHERE event_type='MIGRATION' GROUP BY mint"):
            t = _parse(r["t"])
            if t is not None:
                mig[r["mint"]] = t
        rows_by_mint: dict[str, list] = {}
        for r in con.execute(
                "SELECT mint, venue, virtual_sol, virtual_tokens, "
                "real_tokens_remaining, sol_reserve, token_reserve, "
                "spot_price_sol, seed_source, created_at "
                "FROM market_state_snapshots ORDER BY mint, id"):
            rows_by_mint.setdefault(r["mint"], []).append(r)
    finally:
        con.close()
    out = []
    for mint, l5 in launches5.items():
        rows = rows_by_mint.get(mint, [])
        seed_idx = next((i for i, r in enumerate(rows)
                         if r["seed_source"] in SEED_SOURCES), -1)
        points = []
        for i, r in enumerate(rows):
            if i == seed_idx:
                continue
            when = _parse(r["created_at"])
            if when is None or when <= l5.t0:
                continue
            state5 = None
            if r["virtual_sol"] is not None and r["virtual_tokens"] is not None:
                state5 = curve.CurveState(
                    virtual_sol=r["virtual_sol"], virtual_tokens=r["virtual_tokens"],
                    real_tokens_remaining=r["real_tokens_remaining"] or 0.0)
            if r["venue"] == "pumpswap" and r["sol_reserve"] and r["token_reserve"]:
                st = pumpswap.PoolState(sol_reserve=r["sol_reserve"],
                                        token_reserve=r["token_reserve"])
                kind, state, spot, liq = "pumpswap", st, st.spot_price, r["sol_reserve"]
            elif state5 is not None:
                kind, state = "curve", state5
                spot = r["spot_price_sol"] or state5.spot_price
                liq = r["virtual_sol"]
            elif r["spot_price_sol"]:
                kind, state, spot, liq = "spot", None, r["spot_price_sol"], r["virtual_sol"]
            else:
                kind, state, spot, liq = "none", None, None, r["virtual_sol"]
            points.append(Point(when=when, kind=kind, state=state, spot=spot,
                                liq=liq, state5=state5, venue5=r["venue"],
                                spot5=r["spot_price_sol"]))
        points.sort(key=lambda p: p.when)
        n_dropped = 0
        if apply_basis_filter and l5.seed_state is not None:
            kept = []
            for p in points:
                if p.venue5 == "curve" and not _basis_consistent(p.state5, l5.seed_state):
                    n_dropped += 1
                    continue
                kept.append(p)
            points = kept
        n_tick = 0
        if apply_tick_filter:
            points, n_tick = _drop_isolated_ticks(points)
        out.append(SLaunch(
            mint=mint, t0=l5.t0, features=l5.features,
            seed_state=l5.seed_state, seed_source=l5.seed_source,
            seed_spot=(l5.seed_state.spot_price if l5.seed_state else None),
            points=points, migration_at=mig.get(mint),
            n_dropped_basis=n_dropped, n_dropped_tick=n_tick))
    out.sort(key=lambda l: l.t0)
    return out


def chronological_segments(launches: list[SLaunch]) -> dict:
    n = len(launches)
    a, b = int(0.40 * n), int(0.70 * n)
    return {"screen": launches[:a], "validate": launches[a:b],
            "holdout": launches[b:]}


# ---------------------------------------------------------------------------
# Outcomes / metrics (field-compatible with phase8 summarise_ext)
# ---------------------------------------------------------------------------

@dataclass
class SOutcome:
    mint: str
    t0: datetime
    closed: bool
    net_sol: float
    net_sol_no_network: float
    exit_reason: str
    entry_price: float
    slippage_pct: float | None = None
    mfe_pct: float | None = None
    mae_pct: float | None = None
    time_to_peak_s: float | None = None
    holding_s: float | None = None
    first_point_delay_s: float | None = None
    n_exit_legs: int = 0
    resolved_at: datetime | None = None
    unsellable_leg: bool = False
    entry_time: datetime | None = None


def summarise_search(outcomes: list[SOutcome], size_sol: float = DEFAULT_SIZE_SOL) -> dict:
    """phase8.summarise_ext fields + the search's combined unsellable rate."""
    from backtesting.phase8_experiments import summarise_ext
    s = summarise_ext(outcomes, size_sol)
    n = len(outcomes)
    n_dust = sum(1 for o in outcomes if o.closed and o.unsellable_leg)
    s["n_closed_with_dust_leg"] = n_dust
    s["unsellable_rate_combined"] = ((n - s["n_closed"] + n_dust) / n) if n else None
    return s


def search_gates(summary: dict, size_sol: float = DEFAULT_SIZE_SOL) -> dict:
    """Part 22 gates with the pre-registered combined unsellable rate,
    plus the UNVALIDATED rule."""
    n = summary["n_eligible"]
    deployed = n * size_sol
    dd_pct = (summary["max_drawdown_sol"] / deployed * 100.0) if deployed else None
    checks = {
        "min_30_closed": summary["n_closed"] >= 30,
        "expectancy_positive": (summary["expectancy_sol"] or 0) > 0,
        "profit_factor_ge_1_20": (summary["profit_factor"] or 0) >= 1.20,
        "drawdown_le_35pct_of_deployed": dd_pct is not None and dd_pct <= 35.0,
        "unsellable_le_10pct": (summary["unsellable_rate_combined"] is not None
                                and summary["unsellable_rate_combined"] <= 0.10),
    }
    unvalidated = summary["n_closed"] < 30
    return {"checks": checks, "passed": all(checks.values()),
            "drawdown_pct_of_deployed": dd_pct,
            "unvalidated_n_closed_lt_30": unvalidated,
            "verdict": ("UNVALIDATED" if unvalidated
                        else ("PASS" if all(checks.values()) else "FAIL"))}


def _path_stats(points, entry_price, entry_time):
    """MFE / MAE / time-to-peak over exit points (spots vs entry price)."""
    timed = [(p.when, p.spot) for p in points if p.spot]
    if not timed or not entry_price:
        return None, None, None
    peak_t, peak_px = max(timed, key=lambda x: x[1])
    mfe = (peak_px / entry_price - 1.0) * 100.0
    mae = (min(px for _, px in timed) / entry_price - 1.0) * 100.0
    return mfe, mae, (peak_t - entry_time).total_seconds()


# ---------------------------------------------------------------------------
# Baseline exit — Phase 8-exact replication on the Phase 5 view.
# simulate_trade_ext remains the reference implementation; the unit
# test pins this engine's (seed entry, baseline exit) cell to it
# trade-for-trade.
# ---------------------------------------------------------------------------

def _exit_value5(state, venue, qty, spot):
    if qty <= 0:
        return 0.0
    if venue == "curve" and state is not None:
        return curve.simulate_sell(state, qty).sol_out
    px = spot if spot is not None else (state.spot_price if state else None)
    return qty * px * (1.0 - curve.CURVE_FEE_RATE) if px else 0.0


def simulate_baseline(sl: SLaunch, size_sol: float = DEFAULT_SIZE_SOL,
                      entry_point_idx: int | None = None,
                      entry_time: datetime | None = None) -> SOutcome:
    """Document 1 baseline stack (SL -25%, sell half at 2x, 40% trailing
    on the remainder, 3 h time exit) with Phase 7 costs, Phase 5/8
    valuation. entry_point_idx=None -> seed entry at t0; otherwise the
    entry buys into points[entry_point_idx] (Phase 7 entry pricing on
    the Phase 7 view) and the stack runs over the following points in
    Phase 5/8 valuation — the stack logic is identical either way."""
    t0 = sl.t0
    if entry_point_idx is None:
        entry_state = sl.seed_state
        if entry_state is None:
            return SOutcome(sl.mint, t0, False, -size_sol - NETWORK_SOL, -size_sol,
                            "no_entry_state", 0.0)
        buy = curve.simulate_buy(entry_state, size_sol)
        qty = buy.tokens_out
        entry_price = buy.avg_price or entry_state.spot_price
        if qty <= 0 or not entry_price:
            return SOutcome(sl.mint, t0, False, -size_sol - NETWORK_SOL, -size_sol,
                            "entry_failed", 0.0)
        spot0 = entry_state.spot_price
        slippage = (entry_price / spot0 - 1.0) * 100.0 if spot0 else None
        etime = t0
        window_end = t0 + timedelta(hours=EXIT_WINDOW_H)
        points = [p for p in sl.points if p.when <= window_end]
        first_delay = (points[0].when - t0).total_seconds() if points else None
    else:
        pt = sl.points[entry_point_idx]
        etime = entry_time or pt.when
        if pt.kind == "curve":
            buy = curve.simulate_buy(pt.state, size_sol)
            qty, entry_price = buy.tokens_out, buy.avg_price
        elif pt.kind == "pumpswap":
            buy = pumpswap.simulate_buy(pt.state, size_sol)
            qty, entry_price = buy.tokens_out, buy.avg_price
        elif pt.spot:
            qty = size_sol * (1.0 - curve.CURVE_FEE_RATE) / pt.spot
            entry_price = size_sol / qty
        else:
            return SOutcome(sl.mint, t0, False, -size_sol - NETWORK_SOL, -size_sol,
                            "entry_state_unvalued", 0.0, entry_time=etime)
        if qty <= 0 or not entry_price:
            return SOutcome(sl.mint, t0, False, -size_sol - NETWORK_SOL, -size_sol,
                            "entry_failed", 0.0, entry_time=etime)
        slippage = None
        window_end = etime + timedelta(hours=EXIT_WINDOW_H)
        points = [p for p in sl.points[entry_point_idx + 1:] if p.when <= window_end]
        first_delay = (points[0].when - etime).total_seconds() if points else None

    mfe, mae, ttp = _path_stats(points, entry_price, etime)
    if not points:
        return SOutcome(sl.mint, t0, False, -size_sol - NETWORK_SOL, -size_sol,
                        "unmeasured_no_post_entry_state", entry_price, slippage,
                        mfe, mae, ttp, None, first_delay, 0, None, False, etime)
    remaining = qty
    proceeds = 0.0
    legs = 0
    dust = False
    peak_exit_price = None
    trailing_armed = False
    reason = "time_exit_3h"
    resolved_at = points[-1].when
    for p in points:
        if remaining <= 0:
            break
        unit_value = _exit_value5(p.state5, p.venue5, 1.0, p.spot5)
        if unit_value <= 0:
            continue
        if trailing_armed:
            peak_exit_price = max(peak_exit_price or unit_value, unit_value)
            if unit_value <= 0.60 * peak_exit_price:
                v = _exit_value5(p.state5, p.venue5, remaining, p.spot5)
                if v <= DUST:
                    dust = True
                proceeds += v
                legs += 1
                remaining = 0.0
                reason = "trailing_stop"
                resolved_at = p.when
                break
        if unit_value <= 0.75 * entry_price:
            v = _exit_value5(p.state5, p.venue5, remaining, p.spot5)
            if v <= DUST:
                dust = True
            proceeds += v
            legs += 1
            remaining = 0.0
            reason = "stop_loss"
            resolved_at = p.when
            break
        if not trailing_armed and unit_value >= 2.0 * entry_price:
            half = remaining / 2.0
            v = _exit_value5(p.state5, p.venue5, half, p.spot5)
            if v <= DUST:
                dust = True
            proceeds += v
            legs += 1
            remaining -= half
            trailing_armed = True
            peak_exit_price = unit_value
            reason = "partial_2x_then_open"
    if remaining > 0:
        p = points[-1]
        v = _exit_value5(p.state5, p.venue5, remaining, p.spot5)
        if v <= DUST:
            dust = True
        proceeds += v
        legs += 1
        resolved_at = p.when
        if reason == "partial_2x_then_open":
            reason = "partial_2x_then_time_exit"
    net_no_network = proceeds - size_sol
    net = net_no_network - NETWORK_SOL * (1 + legs)
    return SOutcome(sl.mint, t0, True, net, net_no_network, reason, entry_price,
                    slippage, mfe, mae, ttp, (resolved_at - etime).total_seconds(),
                    first_delay, legs, resolved_at, dust, etime)


def baseline_reference_outcome(launch5: Launch, size_sol: float = DEFAULT_SIZE_SOL):
    """The Phase 8 reference itself (used by the cross-check test)."""
    return simulate_trade_ext(launch5, size_sol)


# ---------------------------------------------------------------------------
# General exit engine — Phase 7 valuation (venue-exact pumpswap math).
# Used for every non-baseline exit spec, on seed entries and path
# entries alike. Conventions mirror research/phase7/exit_research.py:
# entry network charged once; each SUCCESSFUL exit leg charged once;
# a dust leg (<= 1e-6 SOL) is valued at 0, charges no network, and
# flags the trade unsellable.
# ---------------------------------------------------------------------------

def _exit_value7(p: Point, qty: float) -> float:
    if qty <= 0:
        return 0.0
    if p.kind == "curve":
        return curve.simulate_sell(p.state, qty).sol_out
    if p.kind == "pumpswap":
        return pumpswap.simulate_sell(p.state, qty).sol_out
    return qty * p.spot * (1.0 - curve.CURVE_FEE_RATE) if p.spot else 0.0


class _Pos:
    def __init__(self, sl: SLaunch, entry_idx: int | None, size_sol: float):
        self.sl = sl
        self.size = size_sol
        self.ok = False
        self.unmeasured_reason = "unmeasured_no_post_entry_state"
        if entry_idx is None:  # seed entry
            st = sl.seed_state
            if st is None:
                self.unmeasured_reason = "no_entry_state"
                return
            buy = curve.simulate_buy(st, size_sol)
            self.qty, self.entry_price = buy.tokens_out, buy.avg_price
            self.entry_time = sl.t0
            self.entry_liq = st.virtual_sol
            cand = sl.points
        else:
            pt = sl.points[entry_idx]
            self.entry_time = pt.when
            self.entry_liq = pt.liq
            if pt.kind == "curve":
                buy = curve.simulate_buy(pt.state, size_sol)
                self.qty, self.entry_price = buy.tokens_out, buy.avg_price
            elif pt.kind == "pumpswap":
                buy = pumpswap.simulate_buy(pt.state, size_sol)
                self.qty, self.entry_price = buy.tokens_out, buy.avg_price
            elif pt.spot:
                self.qty = size_sol * (1.0 - curve.CURVE_FEE_RATE) / pt.spot
                self.entry_price = size_sol / self.qty
            else:
                self.unmeasured_reason = "entry_state_unvalued"
                return
            cand = sl.points[entry_idx + 1:]
        if not self.entry_price or self.qty <= 0:
            self.unmeasured_reason = "entry_failed"
            return
        window_end = self.entry_time + timedelta(hours=EXIT_WINDOW_H)
        self.points = [p for p in cand if p.when <= window_end]
        if not self.points:
            return
        self.ok = True
        self.remaining = self.qty
        self.proceeds = 0.0     # net of per-leg network (successful legs)
        self.legs = 0
        self.dust = False

    def unit(self, p: Point) -> float:
        return _exit_value7(p, 1.0)

    def sell(self, p: Point, qty: float) -> None:
        gross = _exit_value7(p, qty)
        if gross <= DUST:
            self.dust = True
            self.remaining -= qty
            return
        self.proceeds += gross - NETWORK_SOL
        self.legs += 1
        self.remaining -= qty

    def to_outcome(self, reason: str, resolved_at) -> SOutcome:
        mfe, mae, ttp = _path_stats(self.points, self.entry_price, self.entry_time)
        net = self.proceeds - self.size - NETWORK_SOL
        net_no_network = net + NETWORK_SOL * (1 + self.legs)
        first_delay = (self.points[0].when - self.entry_time).total_seconds()
        return SOutcome(self.sl.mint, self.sl.t0, True, net, net_no_network,
                        reason, self.entry_price, None, mfe, mae, ttp,
                        (resolved_at - self.entry_time).total_seconds(),
                        first_delay, self.legs, resolved_at, self.dust,
                        self.entry_time)

    def unmeasured(self) -> SOutcome:
        return SOutcome(self.sl.mint, self.sl.t0, False,
                        -self.size - NETWORK_SOL, -self.size,
                        self.unmeasured_reason, 0.0, entry_time=self.entry_time
                        if hasattr(self, "entry_time") else None)


def _run_exit(sl: SLaunch, entry_idx: int | None, exit_spec: dict,
              size_sol: float) -> SOutcome:
    pos = _Pos(sl, entry_idx, size_sol)
    if not pos.ok:
        return pos.unmeasured()
    kind = exit_spec["kind"]
    pts = pos.points
    ep = pos.entry_price

    def finish(reason, p):
        return pos.to_outcome(reason, p.when)

    def liquidate(reason="end_of_data"):
        if pos.remaining > 0:
            pos.sell(pts[-1], pos.remaining)
        return finish(reason, pts[-1])

    if kind == "A":  # fixed TP / SL, full exit (Phase 7 model_A order: TP, SL)
        tp, slf = exit_spec.get("tp"), exit_spec.get("sl")
        for p in pts:
            u = pos.unit(p)
            if u <= 0:
                continue
            if tp is not None and u >= ep * (1 + tp):
                pos.sell(p, pos.remaining)
                return finish("take_profit", p)
            if slf is not None and u <= ep * (1 - slf):
                pos.sell(p, pos.remaining)
                return finish("stop_loss", p)
        return liquidate()
    if kind == "B_trail":
        trail, arm2x = exit_spec["trail"], exit_spec["arm_at_2x"]
        armed = not arm2x
        peak = ep
        for p in pts:
            u = pos.unit(p)
            if u <= 0:
                continue
            if arm2x and u >= 2.0 * ep:
                armed = True
            if armed:
                peak = max(peak, u)
                if u <= peak * (1 - trail):
                    pos.sell(p, pos.remaining)
                    return finish("trailing_stop", p)
        return liquidate()
    if kind == "C_time":
        target = pos.entry_time + timedelta(seconds=exit_spec["seconds"])
        for p in pts:
            if p.when >= target:
                pos.sell(p, pos.remaining)
                return finish("time_exit", p)
        return liquidate()
    if kind == "D_liq":
        drop, from_peak = exit_spec["drop"], exit_spec["from_peak"]
        base = pos.entry_liq
        peak = pos.entry_liq
        for p in pts:
            if p.liq is None:
                continue
            peak = max(peak, p.liq) if peak is not None else p.liq
            ref = peak if from_peak else base
            if ref and p.liq <= ref * (1 - drop):
                pos.sell(p, pos.remaining)
                return finish("liquidity_deterioration", p)
        return liquidate()
    if kind == "F_comb":
        slf, tp, trail = exit_spec["sl"], exit_spec["tp"], exit_spec["trail"]
        target = pos.entry_time + timedelta(seconds=exit_spec["cap_s"])
        peak = ep
        for p in pts:
            u = pos.unit(p)
            if u > 0:
                peak = max(peak, u)
                if u <= ep * (1 - slf):
                    pos.sell(p, pos.remaining)
                    return finish("stop_loss", p)
                if u <= peak * (1 - trail):
                    pos.sell(p, pos.remaining)
                    return finish("trailing_stop", p)
                if u >= ep * (1 + tp):
                    pos.sell(p, pos.remaining)
                    return finish("take_profit", p)
            if p.when >= target:
                pos.sell(p, pos.remaining)
                return finish("time_cap", p)
        return liquidate()
    if kind in ("QUICK", "QUICK_SL"):
        target = pos.entry_time + timedelta(seconds=1800)
        for p in pts:
            u = pos.unit(p)
            if u > 0:
                if u >= 1.10 * ep:
                    pos.sell(p, pos.remaining)
                    return finish("take_profit", p)
                if kind == "QUICK_SL" and u <= 0.75 * ep:
                    pos.sell(p, pos.remaining)
                    return finish("stop_loss", p)
            if p.when >= target:
                pos.sell(p, pos.remaining)
                return finish("time_exit", p)
        return liquidate()
    raise ValueError(f"unknown exit kind {kind}")


EXIT_SPECS: dict[str, dict] = {
    "baseline": {"kind": "baseline"},
    "A_TP10": {"kind": "A", "tp": 0.10, "sl": None},
    "A_TP25_SL40": {"kind": "A", "tp": 0.25, "sl": 0.40},
    "A_TP50_SL25": {"kind": "A", "tp": 0.50, "sl": 0.25},
    "A_TP100_SL25": {"kind": "A", "tp": 1.00, "sl": 0.25},
    "B_trail25_after2x": {"kind": "B_trail", "trail": 0.25, "arm_at_2x": True},
    "B_trail40_from_entry": {"kind": "B_trail", "trail": 0.40, "arm_at_2x": False},
    "C_30min": {"kind": "C_time", "seconds": 1800},
    "C_1h": {"kind": "C_time", "seconds": 3600},
    "D_liq30_from_peak": {"kind": "D_liq", "drop": 0.30, "from_peak": True},
    "D_liq50_from_entry": {"kind": "D_liq", "drop": 0.50, "from_peak": False},
    "F_comb_p7": {"kind": "F_comb", "sl": 0.40, "tp": 0.25, "trail": 0.25,
                  "cap_s": 1800},
    "QUICK": {"kind": "QUICK"},
    "QUICK_SL": {"kind": "QUICK_SL"},
}


def simulate(sl: SLaunch, entry_idx: int | None, exit_name: str,
             size_sol: float = DEFAULT_SIZE_SOL) -> SOutcome:
    """entry_idx=None -> seed entry. exit 'baseline' uses the Phase 8-
    exact engine; every other exit uses the Phase 7-valuation engine."""
    if exit_name == "baseline":
        return simulate_baseline(sl, size_sol, entry_idx)
    return _run_exit(sl, entry_idx, EXIT_SPECS[exit_name], size_sol)


# ---------------------------------------------------------------------------
# Entry finders (Family B). Each returns the index into sl.points of the
# entry point, or None for "no signal / no state -> no trade". Decisions
# at point i use only points <= i.
# ---------------------------------------------------------------------------

def find_delayed(sl: SLaunch, delay_s: float):
    target = sl.t0 + timedelta(seconds=delay_s)
    end = sl.t0 + timedelta(hours=EXIT_WINDOW_H)
    for i, p in enumerate(sl.points):
        if p.when >= target:
            return i if p.when <= end else None
    return None


def find_dip(sl: SLaunch, drop: float, window_min: float):
    end = sl.t0 + timedelta(minutes=window_min)
    peak = sl.seed_spot
    for i, p in enumerate(sl.points):
        if p.when > end:
            break
        if p.spot is None:
            continue
        if peak is None or p.spot > peak:
            peak = p.spot
        if peak and p.spot <= peak * (1 - drop):
            return i
    return None


def find_momentum(sl: SLaunch, rise: float, sustain: int, window_min: float):
    if not sl.seed_spot:
        return None
    end = sl.t0 + timedelta(minutes=window_min)
    threshold = sl.seed_spot * (1 + rise)
    run = 0
    for i, p in enumerate(sl.points):
        if p.when > end:
            break
        if p.spot is not None and p.spot >= threshold:
            run += 1
            if run >= sustain:
                return i
        else:
            run = 0
    return None


def find_reversion(sl: SLaunch, drop: float, window_min: float):
    end = sl.t0 + timedelta(minutes=window_min)
    peak = sl.seed_spot
    dipped = False
    prev_spot = None
    for i, p in enumerate(sl.points):
        if p.when > end:
            break
        if p.spot is None:
            continue
        if peak is None or p.spot > peak:
            peak = p.spot
        if peak and p.spot <= peak * (1 - drop):
            dipped = True
        if dipped and prev_spot is not None and p.spot >= prev_spot:
            return i
        prev_spot = p.spot
    return None


def find_graduation_event(sl: SLaunch):
    if sl.migration_at is None:
        return None
    for i, p in enumerate(sl.points):
        if p.when >= sl.migration_at:
            return i
    return None


def find_graduation_pumpswap(sl: SLaunch):
    for i, p in enumerate(sl.points):
        if p.kind == "pumpswap":
            return i
    return None


ENTRY_FINDERS: dict[str, object] = {}
for _d in (30, 60, 120, 300, 600, 900, 1800):
    ENTRY_FINDERS[f"delay_{_d}s"] = (lambda d: lambda sl: find_delayed(sl, d))(_d)
for _x in (10, 20, 30, 40, 50):
    for _y in (15, 30, 60, 120):
        ENTRY_FINDERS[f"dip_{_x}pct_{_y}m"] = (
            lambda x, y: lambda sl: find_dip(sl, x / 100.0, y))(_x, _y)
for _x in (5, 10, 20, 50):
    for _z in (1, 2, 3):
        for _y in (60, 180):
            ENTRY_FINDERS[f"mom_{_x}pct_z{_z}_{_y}m"] = (
                lambda x, z, y: lambda sl: find_momentum(sl, x / 100.0, z, y))(_x, _z, _y)
for _x in (20, 30, 40):
    for _y in (60, 120):
        ENTRY_FINDERS[f"rev_{_x}pct_{_y}m"] = (
            lambda x, y: lambda sl: find_reversion(sl, x / 100.0, y))(_x, _y)
ENTRY_FINDERS["grad_event"] = find_graduation_event
ENTRY_FINDERS["grad_pumpswap"] = find_graduation_pumpswap


# ---------------------------------------------------------------------------
# Family A — entry-selection filters. Signature: filt(SLaunch, corrected)
# where corrected is the cached metrics_as_of dict for the mint (or
# None). Stored slot-0 facts come from sl.features; creator history
# comes ONLY from the corrected dict, except the explicitly labelled
# stored ladder.
# ---------------------------------------------------------------------------

from backtesting.first_block_experiment import _authority_flagged  # noqa: E402
from backtesting.phase8_experiments import (  # noqa: E402
    _bundle_ok, _deployer_ok_f, _first_block_ok, _mayhem_ok,
    corrected_deployer_ok)


def _dev(f):
    return f.get("dev_buy_pct")


def _c_ok(c):
    return bool(c) and c.get("creator_wallet") is not None


def _sample(c):
    return (c.get("sample_size") or 0) if c else 0


def _rep_ge(c, t):
    return (_c_ok(c) and _sample(c) >= 1
            and c.get("classification") != "repeatedly-suspicious"
            and c.get("reputation") is not None and c["reputation"] >= t)


def _grad(c):
    return c.get("graduation_rate") if c else None


def _surv(c):
    return c.get("survival_rate") if c else None


FAMILY_A: dict[str, object] = {
    "ALL": lambda sl, c: True,
    "FULL_stored": lambda sl, c: (
        _mayhem_ok(sl.features) and _deployer_ok_f(sl.features)
        and _first_block_ok(sl.features) and _bundle_ok(sl.features)),
    "FULL_corrected": lambda sl, c: (
        _mayhem_ok(sl.features) and corrected_deployer_ok(c)
        and _first_block_ok(sl.features) and _bundle_ok(sl.features)),
    # dev-buy singles (stored slot-0)
    "dev_zero": lambda sl, c: _dev(sl.features) is not None and _dev(sl.features) == 0,
    "dev_0_2": lambda sl, c: _dev(sl.features) is not None and 0 < _dev(sl.features) <= 2,
    "dev_2_5": lambda sl, c: _dev(sl.features) is not None and 2 < _dev(sl.features) <= 5,
    "dev_5_10": lambda sl, c: _dev(sl.features) is not None and 5 < _dev(sl.features) <= 10,
    "dev_pos": lambda sl, c: _dev(sl.features) is not None and _dev(sl.features) > 0,
    "dev_gt10": lambda sl, c: _dev(sl.features) is not None and _dev(sl.features) > 10,
    "dev_le10_live": lambda sl, c: _dev(sl.features) is None or _dev(sl.features) <= 10,
    "dev_measured": lambda sl, c: _dev(sl.features) is not None,
    "devsol_ge1": lambda sl, c: (sl.features.get("dev_buy_sol") or 0) >= 1.0
    if sl.features.get("dev_buy_sol") is not None else False,
    "devsol_0_0p5": lambda sl, c: sl.features.get("dev_buy_sol") is not None
    and 0 < sl.features["dev_buy_sol"] <= 0.5,
    # creator singles (corrected as-of)
    "sample_ge2": lambda sl, c: _c_ok(c) and _sample(c) >= 2,
    "sample_ge3": lambda sl, c: _c_ok(c) and _sample(c) >= 3,
    "sample_ge5": lambda sl, c: _c_ok(c) and _sample(c) >= 5,
    "sample_ge10": lambda sl, c: _c_ok(c) and _sample(c) >= 10,
    "sample_eq1": lambda sl, c: _c_ok(c) and _sample(c) == 1,
    "grad_ge10_s3": lambda sl, c: _c_ok(c) and _sample(c) >= 3
    and _grad(c) is not None and _grad(c) >= 0.10,
    "grad_ge25_s3": lambda sl, c: _c_ok(c) and _sample(c) >= 3
    and _grad(c) is not None and _grad(c) >= 0.25,
    "grad_pos_s2": lambda sl, c: _c_ok(c) and _sample(c) >= 2
    and _grad(c) is not None and _grad(c) > 0,
    "surv_ge09_s3": lambda sl, c: _c_ok(c) and _sample(c) >= 3
    and _surv(c) is not None and _surv(c) >= 0.9,
    "surv_eq1_s3": lambda sl, c: _c_ok(c) and _sample(c) >= 3
    and _surv(c) is not None and _surv(c) == 1.0,
    "avgperf_pos_s2": lambda sl, c: _c_ok(c) and _sample(c) >= 2
    and c.get("avg_performance") is not None and c["avg_performance"] > 0,
    "dump_le03": lambda sl, c: _c_ok(c)
    and c.get("dump_probability") is not None and c["dump_probability"] <= 0.3,
    "dump_le05_s2": lambda sl, c: _c_ok(c) and _sample(c) >= 2
    and c.get("dump_probability") is not None and c["dump_probability"] <= 0.5,
    "risk_le40": lambda sl, c: _c_ok(c)
    and c.get("risk_score") is not None and c["risk_score"] <= 40,
    "l24_le1": lambda sl, c: _c_ok(c)
    and c.get("launches_24h") is not None and c["launches_24h"] <= 1,
    "l24_ge4": lambda sl, c: _c_ok(c)
    and c.get("launches_24h") is not None and c["launches_24h"] >= 4,
    "not_suspicious_corr": lambda sl, c: _c_ok(c)
    and c.get("classification") != "repeatedly-suspicious",
    # seed / launch singles
    "seed_payload": lambda sl, c: sl.seed_source == "create_payload_virtual_reserves",
    "seed_constants": lambda sl, c: sl.seed_source == "create_launch_constants",
    "authority_known_ok": lambda sl, c: (
        sl.features.get("mint_authority") is not None
        or sl.features.get("freeze_authority") is not None)
    and not _authority_flagged(sl.features),
    "hour_00_06": lambda sl, c: 0 <= sl.t0.hour < 6,
    "hour_06_12": lambda sl, c: 6 <= sl.t0.hour < 12,
    "hour_12_18": lambda sl, c: 12 <= sl.t0.hour < 18,
    "hour_18_24": lambda sl, c: 18 <= sl.t0.hour < 24,
    # pairs (fixed list, pre-registered)
    "dev0_rep40": lambda sl, c: _dev(sl.features) == 0 and _rep_ge(c, 40),
    "dev0_sample2": lambda sl, c: _dev(sl.features) == 0
    and _c_ok(c) and _sample(c) >= 2,
    "dev0_gradpos": lambda sl, c: _dev(sl.features) == 0
    and _c_ok(c) and _sample(c) >= 2 and _grad(c) is not None and _grad(c) > 0,
    "dev010_rep40": lambda sl, c: _dev(sl.features) is not None
    and 0 < _dev(sl.features) <= 10 and _rep_ge(c, 40),
    "devpos_rep50": lambda sl, c: _dev(sl.features) is not None
    and _dev(sl.features) > 0 and _rep_ge(c, 50),
    "devpos_avgperf": lambda sl, c: _dev(sl.features) is not None
    and _dev(sl.features) > 0 and _c_ok(c) and _sample(c) >= 2
    and c.get("avg_performance") is not None and c["avg_performance"] > 0,
    "devpos_surv": lambda sl, c: _dev(sl.features) is not None
    and _dev(sl.features) > 0 and _c_ok(c) and _sample(c) >= 3
    and _surv(c) is not None and _surv(c) >= 0.9,
    "rep40_grad25": lambda sl, c: _rep_ge(c, 40) and _sample(c) >= 3
    and _grad(c) is not None and _grad(c) >= 0.25,
    "rep50_sample5": lambda sl, c: _rep_ge(c, 50) and _sample(c) >= 5,
    "l24le1_devpos": lambda sl, c: _c_ok(c)
    and c.get("launches_24h") is not None and c["launches_24h"] <= 1
    and _dev(sl.features) is not None and _dev(sl.features) > 0,
    "l24le1_rep40": lambda sl, c: _c_ok(c)
    and c.get("launches_24h") is not None and c["launches_24h"] <= 1
    and _rep_ge(c, 40),
}

for _t in (0, 30, 35, 40, 45, 50, 55, 60, 65, 70):
    FAMILY_A[f"ladder_corr_{_t}"] = (lambda t: lambda sl, c: _rep_ge(c, t))(_t)
    FAMILY_A[f"ladder_stored_{_t}"] = (lambda t: lambda sl, c: (
        (sl.features.get("creator_sample_size") or 0) >= 1
        and sl.features.get("creator_classification") != "repeatedly-suspicious"
        and sl.features.get("deployer_reputation_score") is not None
        and sl.features["deployer_reputation_score"] >= t))(_t)


# ---------------------------------------------------------------------------
# Evaluation helpers
# ---------------------------------------------------------------------------

def eval_config(launches, corr, entry, exit_name="baseline",
                size_sol: float = DEFAULT_SIZE_SOL, cache: dict | None = None):
    """entry: ('filter', familyA_name) | ('finder', finder_name) |
    ('cohort', filt_fn). Returns (outcomes, n_no_signal)."""
    outs = []
    n_no_signal = 0
    for sl in launches:
        c = corr.get(sl.mint) if corr else None
        if entry[0] == "filter":
            if not FAMILY_A[entry[1]](sl, c):
                continue
            idx = None
        elif entry[0] == "cohort":
            if not entry[1](sl, c):
                continue
            idx = None
        else:  # finder
            idx = ENTRY_FINDERS[entry[1]](sl)
            if idx is None:
                n_no_signal += 1
                continue
        key = (sl.mint, entry[0], entry[1] if entry[0] != "cohort" else "cohort",
               exit_name, size_sol, idx)
        if cache is not None and key in cache:
            outs.append(cache[key])
            continue
        o = simulate(sl, idx, exit_name, size_sol)
        if cache is not None:
            cache[key] = o
        outs.append(o)
    return outs, n_no_signal


def block(outcomes, scope_n, size_sol: float = DEFAULT_SIZE_SOL) -> dict:
    s = summarise_search(outcomes, size_sol)
    s["n_opportunities_scope"] = scope_n
    return {"summary": s, "gates": search_gates(s, size_sol)}


# ---------------------------------------------------------------------------
# Family E — post-cutover curve_state_updates sub-study (EXPLORATORY)
# ---------------------------------------------------------------------------

def load_curve_launches(db_path: str, min_updates: int = 10) -> list[SLaunch]:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        by_mint: dict[str, list] = {}
        for r in con.execute(
                "SELECT mint, virtual_sol, virtual_tokens, "
                "real_tokens_remaining, spot_price_sol, received_at "
                "FROM curve_state_updates ORDER BY mint, id"):
            by_mint.setdefault(r["mint"], []).append(r)
    finally:
        con.close()
    out = []
    for mint, rows in by_mint.items():
        if len(rows) < min_updates:
            continue
        points = []
        for r in rows:
            when = _parse(r["received_at"])
            if when is None:
                continue
            st = curve.CurveState(
                virtual_sol=r["virtual_sol"], virtual_tokens=r["virtual_tokens"],
                real_tokens_remaining=r["real_tokens_remaining"] or 0.0)
            points.append(Point(when=when, kind="curve", state=st,
                                spot=r["spot_price_sol"] or st.spot_price,
                                liq=r["virtual_sol"], state5=st,
                                venue5="curve", spot5=r["spot_price_sol"]))
        # Basis filter (F-64 family): no create-payload anchor exists
        # here, so anchor on the mint's MEDIAN reserve offset (robust
        # while garbage is a minority) and drop foreign-basis updates.
        if len(points) >= 3:
            offs = sorted(p.state5.virtual_tokens - p.state5.real_tokens_remaining
                          for p in points)
            med_off = offs[len(offs) // 2]
            med_vtok = sorted(p.state5.virtual_tokens for p in points)[len(points) // 2]
            points = [p for p in points
                      if abs((p.state5.virtual_tokens
                              - p.state5.real_tokens_remaining) - med_off)
                      <= BASIS_TOL_FRAC * med_vtok]
        if len(points) < min_updates:
            continue
        points.sort(key=lambda p: p.when)
        out.append(SLaunch(mint=mint, t0=points[0].when, features={},
                           seed_state=None, seed_source="curve_stream",
                           seed_spot=points[0].spot, points=points,
                           migration_at=None))
    out.sort(key=lambda l: l.t0)
    return out
