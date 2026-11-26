"""Phase 7 Worker D — PnL reconciliation (Part 1) + exit-model research (Part 2).

PAPER-ONLY RESEARCH. Reads ONLY the DB copy at research/phase7/research.db
(sqlite mode=ro). Writes exit_research_results.json + reconciliation.json
next to this script. Imports the project's own execution package read-only
so all repricing uses the engine's verified math.

PART 1 IDENTITY (derived from execution/paper_executor.py + fill_engine.py
+ bonding_curve_simulator.py, verified per-fill below):
  paper_fills.fee_sol = venue_fee_sol + network, where network is the
  CONSTANT simulated network cost from execution/transaction_costs.py:
  0.0005 (priority) + 0.0010 (tip) + 0.000005 (base) = 0.001505 SOL per fill.
  The venue/network split inside fee_sol is NOT stored as separate columns;
  it is recovered exactly because network is a constant, and cross-checked:
    BUY : venue_fee = 0.0125 * (price*quantity)          [fee on gross input;
          fill price = gross SOL spent / tokens, so price*quantity = sol_used]
    SELL: venue_fee = (price*quantity) * 0.0125/0.9875   [fill price =
          net SOL out / tokens, so gross_out = price*qty + venue_fee]
  Fills-derived realised PnL for a closed trade:
    PnL = SUM_sell(price*quantity - NETWORK) - SUM_buy(price*quantity + NETWORK)
  Executor's recorded PnL (full close) = last-leg net proceeds - last basis
  share; with exactly one sell leg this is algebraically identical to the
  fills identity. With >1 sell legs the recorded value omits every partial
  leg's (proceeds - basis share) — that is F-07.

PART 2: counterfactual entries at the FIRST recorded post-launch state
(Phase 5 'first_observed' bracket), 0.0472 SOL, engine curve/pumpswap math,
1.25%/side curve fee, NETWORK charged per transaction leg. Exits are
evaluated ONLY at recorded observation times — no interpolation.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
DB = str(HERE / "research.db")

from execution import bonding_curve_simulator as curve          # noqa: E402
from execution import pumpswap_simulator as pumpswap            # noqa: E402
from execution.transaction_costs import (                       # noqa: E402
    CURVE_FEE_RATE, SIMULATED_BASE_FEE_SOL, SIMULATED_PRIORITY_FEE_SOL,
    SIMULATED_TIP_SOL, network_costs)

NETWORK = network_costs()  # 0.001505
SIZE = 0.0472              # Phase 5 experiment convention (median live fill)
DUST = 1e-6
LAUNCH_PRICE = 2.835689734311077e-08
SEED_SOURCES = ("create_payload_virtual_reserves", "create_launch_constants")


def parse(s):
    if s is None:
        return None
    try:
        return datetime.fromisoformat(str(s))
    except ValueError:
        return None


def quantiles(vals, ps=(0.05, 0.25, 0.5, 0.75, 0.95)):
    if not vals:
        return {}
    v = sorted(vals)
    return {f"p{int(p*100)}": v[min(len(v) - 1, int(p * len(v)))] for p in ps}


# ===========================================================================
# PART 1 — RECONCILIATION
# ===========================================================================
def part1(con):
    con.row_factory = sqlite3.Row
    trades = [dict(r) for r in con.execute("SELECT * FROM paper_trades ORDER BY id")]
    fills = [dict(r) for r in con.execute(
        "SELECT f.*, o.side FROM paper_fills f JOIN paper_orders o ON o.id = f.order_id "
        "ORDER BY f.id")]
    positions = [dict(r) for r in con.execute("SELECT * FROM paper_positions ORDER BY id")]

    # --- verify the fee decomposition per fill ---------------------------
    fee_check = {"checked": 0, "within_1e-9": 0, "max_abs_err": 0.0, "worst": None}
    for f in fills:
        pq = f["price"] * f["quantity"]
        if f["side"] == "BUY":
            venue = CURVE_FEE_RATE * pq
        else:
            venue = pq * CURVE_FEE_RATE / (1.0 - CURVE_FEE_RATE)
        err = abs((venue + NETWORK) - f["fee_sol"])
        fee_check["checked"] += 1
        if err <= 1e-9:
            fee_check["within_1e-9"] += 1
        if err > fee_check["max_abs_err"]:
            fee_check["max_abs_err"] = err
            fee_check["worst"] = {"fill_id": f["id"], "side": f["side"], "err": err}

    fills_by_key = defaultdict(list)
    for f in fills:
        fills_by_key[(f["strategy"], f["mint"])].append(f)

    # Episode assignment with claiming. The DB contains DUPLICATE episodes:
    # after a restart, _restore_positions + re-execution created second
    # position/trade rows for the same mint with the SAME opened_at and an
    # identical duplicate BUY fill (same price/qty/timestamp, new order_id),
    # closed later by a second SELL fill. Fills are therefore claimed in
    # closed_at order: each trade claims the first unclaimed BUY at its
    # opened_at and every unclaimed SELL in (opened_at, closed_at].
    claimed: set[int] = set()
    episode_map: dict[int, list] = {}
    for t in sorted(trades, key=lambda x: (x["closed_at"] or "9999", x["id"])):
        o, c = parse(t["opened_at"]), parse(t["closed_at"])
        pool = fills_by_key.get((t["strategy"], t["mint"]), [])
        mine = []
        buys = [f for f in pool if f["side"] == "BUY" and f["id"] not in claimed
                and parse(f["filled_at"]) == o]
        if buys:
            mine.append(buys[0])
            claimed.add(buys[0]["id"])
        for f in pool:
            if f["side"] != "SELL" or f["id"] in claimed:
                continue
            ft = parse(f["filled_at"])
            if ft is not None and o is not None and ft > o and (c is None or ft <= c):
                mine.append(f)
                claimed.add(f["id"])
        episode_map[t["id"]] = mine

    def episode_fills(t):
        return episode_map.get(t["id"], [])

    closed, deltas, partial_trades = [], [], []
    n_multi_sell = 0
    for t in trades:
        fs = episode_fills(t) if t["status"] == "CLOSED" else \
            fills_by_key.get((t["strategy"], t["mint"]), [])
        buys = [f for f in fs if f["side"] == "BUY"]
        sells = [f for f in fs if f["side"] == "SELL"]
        if t["status"] == "CLOSED":
            entry_cost = sum(f["price"] * f["quantity"] + NETWORK for f in buys)
            proceeds = sum(f["price"] * f["quantity"] - NETWORK for f in sells)
            derived = proceeds - entry_cost
            delta = derived - (t["net_pnl_sol"] or 0.0)
            row = {"trade_id": t["id"], "mint": t["mint"], "strategy": t["strategy"],
                   "n_buy_fills": len(buys), "n_sell_fills": len(sells),
                   "opened_at": t["opened_at"], "closed_at": t["closed_at"],
                   "recorded_pnl": t["net_pnl_sol"], "fills_pnl": derived, "delta": delta}
            closed.append(row)
            if len(sells) > 1:
                n_multi_sell += 1
                partial_trades.append(row)
            if abs(delta) > 1e-9:
                deltas.append(row)

    # --- open positions: fills vs recorded quantity ----------------------
    pos_by_key = {(p["strategy"], p["mint"]): p for p in positions}
    open_checks = []
    for t in trades:
        if t["status"] != "OPEN":
            continue
        fs = episode_fills(t)
        net_qty = sum(f["quantity"] if f["side"] == "BUY" else -f["quantity"] for f in fs)
        pos = pos_by_key.get((t["strategy"], t["mint"]))
        open_checks.append({
            "trade_id": t["id"], "mint": t["mint"],
            "position_status": pos["status"] if pos else None,
            "position_qty": pos["quantity"] if pos else None,
            "fills_net_qty": net_qty,
            "qty_delta": (net_qty - pos["quantity"]) if pos else None,
            "n_buy_fills": sum(1 for f in fs if f["side"] == "BUY"),
            "n_sell_fills": sum(1 for f in fs if f["side"] == "SELL")})

    # --- F-62 launch-constant repetition ---------------------------------
    entry_counts = Counter(t["entry_price"] for t in trades if t["status"] == "CLOSED")
    exit_counts = Counter(t["exit_price"] for t in trades if t["status"] == "CLOSED")
    f62 = {
        "distinct_entry_prices_closed": len(entry_counts),
        "launch_constant_entry_count": entry_counts.get(LAUNCH_PRICE, 0),
        "top_entry_prices": [{"price": p, "count": c} for p, c in entry_counts.most_common(5)],
        "distinct_exit_prices_closed": len(exit_counts),
        "top_exit_prices": [{"price": p, "count": c} for p, c in exit_counts.most_common(5)],
    }

    open_groups = Counter((t["strategy"], t["mint"], t["opened_at"]) for t in trades)
    dup_episodes = {str(k): v for k, v in open_groups.items() if v > 1}
    unclaimed = [f["id"] for f in fills if f["id"] not in claimed]

    rec_total = sum(t["net_pnl_sol"] or 0.0 for t in trades if t["status"] == "CLOSED")
    der_total = sum(r["fills_pnl"] for r in closed)
    wins_rec = sum(1 for t in trades if t["status"] == "CLOSED" and (t["net_pnl_sol"] or 0) > 0)
    wins_der = sum(1 for r in closed if r["fills_pnl"] > 0)
    gross_win = sum(r["fills_pnl"] for r in closed if r["fills_pnl"] > 0)
    gross_loss = -sum(r["fills_pnl"] for r in closed if r["fills_pnl"] <= 0)
    return {
        "fee_decomposition_check": fee_check,
        "network_constant_sol": NETWORK,
        "n_trades_total": len(trades),
        "n_closed": len(closed),
        "n_open": sum(1 for t in trades if t["status"] == "OPEN"),
        "n_reconciled_exact_1e-9": len(closed) - len(deltas),
        "n_with_deltas": len(deltas),
        "deltas": deltas,
        "delta_distribution": quantiles([r["delta"] for r in closed]),
        "total_recorded_pnl_sol": rec_total,
        "total_fills_pnl_sol": der_total,
        "wins_recorded": wins_rec, "wins_fills": wins_der,
        "live_reference": {
            "n_closed": len(closed), "wins": wins_der,
            "win_rate": wins_der / len(closed) if closed else None,
            "expectancy_sol": der_total / len(closed) if closed else None,
            "expectancy_pct_of_stake": (der_total / len(closed) / SIZE * 100.0) if closed else None,
            "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else None,
            "total_net_sol": der_total},
        "n_closed_multi_sell_fills": n_multi_sell,
        "partial_exit_trades": partial_trades,
        "duplicate_episode_groups": dup_episodes,
        "n_duplicate_episode_groups": len(dup_episodes),
        "unclaimed_fill_ids": unclaimed,
        "open_position_checks": open_checks,
        "f62": f62,
    }


# ===========================================================================
# PART 2 — EXIT MODEL RESEARCH
# ===========================================================================
class Launch:
    __slots__ = ("mint", "t0", "dev_buy_pct", "path")

    def __init__(self, mint, t0, dev, path):
        self.mint, self.t0, self.dev_buy_pct, self.path = mint, t0, dev, path


def load_launches(con):
    """Path rows: (when, kind, state_obj, spot, liq) — kind curve|pumpswap|spot.
    Mirrors backtesting/first_block_experiment.load_launches: launch time =
    CREATE token_events.observed_at; features = earliest feature_snapshots
    row; cohort field = features['dev_buy_pct']; seed row excluded from path.
    Snapshots DO carry liquidity fields: virtual_sol (curve) and
    sol_reserve (pumpswap) — so model D is measurable."""
    con.row_factory = sqlite3.Row
    t0_by = {}
    for r in con.execute("SELECT mint, MIN(observed_at) t0 FROM token_events "
                         "WHERE event_type='CREATE' GROUP BY mint"):
        t = parse(r["t0"])
        if t:
            t0_by[r["mint"]] = t
    feats = {}
    for r in con.execute(
            "SELECT fs.mint, fs.features_json FROM feature_snapshots fs "
            "JOIN (SELECT mint, MIN(id) mid FROM feature_snapshots GROUP BY mint) f "
            "ON fs.id = f.mid"):
        try:
            p = json.loads(r["features_json"] or "{}")
        except json.JSONDecodeError:
            continue
        feats[r["mint"]] = (p.get("features", p) or {})
    snaps = defaultdict(list)
    for r in con.execute(
            "SELECT mint, venue, virtual_sol, virtual_tokens, real_tokens_remaining, "
            "sol_reserve, token_reserve, spot_price_sol, seed_source, created_at "
            "FROM market_state_snapshots ORDER BY mint, id"):
        snaps[r["mint"]].append(r)
    out = []
    for mint, t0 in t0_by.items():
        if mint not in feats:
            continue
        rows = snaps.get(mint, [])
        seed_idx = next((i for i, r in enumerate(rows)
                         if r["seed_source"] in SEED_SOURCES), -1)
        path = []
        for i, r in enumerate(rows):
            if i == seed_idx:
                continue
            when = parse(r["created_at"])
            if when is None or when <= t0:
                continue
            if r["venue"] == "pumpswap" and r["sol_reserve"] and r["token_reserve"]:
                st = pumpswap.PoolState(sol_reserve=r["sol_reserve"],
                                        token_reserve=r["token_reserve"])
                path.append((when, "pumpswap", st, st.spot_price, r["sol_reserve"]))
            elif r["virtual_sol"] is not None and r["virtual_tokens"] is not None:
                st = curve.CurveState(virtual_sol=r["virtual_sol"],
                                      virtual_tokens=r["virtual_tokens"],
                                      real_tokens_remaining=r["real_tokens_remaining"] or 0.0)
                path.append((when, "curve", st, r["spot_price_sol"] or st.spot_price,
                             r["virtual_sol"]))
            elif r["spot_price_sol"]:
                path.append((when, "spot", None, r["spot_price_sol"], r["virtual_sol"]))
        path.sort(key=lambda x: x[0])
        out.append(Launch(mint, t0, feats[mint].get("dev_buy_pct"), path))
    out.sort(key=lambda l: l.t0)
    return out


def exit_value(kind, state, spot, qty):
    """Net SOL (before network) for selling qty into a recorded state,
    using the engine's own simulators."""
    if qty <= 0:
        return 0.0
    if kind == "curve":
        return curve.simulate_sell(state, qty).sol_out
    if kind == "pumpswap":
        return pumpswap.simulate_sell(state, qty).sol_out
    return qty * spot * (1.0 - CURVE_FEE_RATE) if spot else 0.0


class Pos:
    """One counterfactual position replayed under one exit model."""
    def __init__(self, launch):
        self.launch = launch
        self.ok = False
        self.unmeasured = False
        self.unsellable = False
        self.pnl = -SIZE - NETWORK
        self.reason = "unmeasured_no_post_entry_state"
        self.hold_obs = 0
        self.hold_s = 0.0
        self.exit_time = None
        if len(launch.path) < 1:
            return
        when0, kind0, st0, spot0, liq0 = launch.path[0]
        if kind0 == "curve":
            buy = curve.simulate_buy(st0, SIZE)
            self.qty, self.entry_price = buy.tokens_out, buy.avg_price
        elif kind0 == "pumpswap":
            buy = pumpswap.simulate_buy(st0, SIZE)
            self.qty, self.entry_price = buy.tokens_out, buy.avg_price
        elif spot0:
            self.qty = SIZE * (1 - CURVE_FEE_RATE) / spot0
            self.entry_price = SIZE / self.qty
        else:
            return
        if self.qty <= 0 or not self.entry_price:
            return
        self.entry_time, self.entry_liq = when0, liq0
        self.points = launch.path[1:]
        if not self.points:
            return
        self.ok = True
        self.remaining = self.qty
        self.proceeds = 0.0  # net of per-leg network
        self.peak_unit = None
        self.peak_liq = liq0

    def unit(self, pt):
        when, kind, st, spot, liq = pt
        return exit_value(kind, st, spot, 1.0)

    def sell(self, pt, qty, reason):
        when, kind, st, spot, liq = pt
        gross_net = exit_value(kind, st, spot, qty)
        if gross_net <= DUST:
            self.unsellable = True
            self.remaining -= qty
            return True  # leg valued at 0 (headline convention)
        self.proceeds += gross_net - NETWORK
        self.remaining -= qty
        return False

    def finish(self, pt, reason):
        self.reason = reason
        self.exit_time = pt[0]
        self.hold_obs = self.points.index(pt) + 1 if pt in self.points else len(self.points)
        self.hold_s = (pt[0] - self.entry_time).total_seconds()
        self.pnl = self.proceeds - SIZE - NETWORK
        return self

    def liquidate_end(self, reason="end_of_data"):
        pt = self.points[-1]
        if self.remaining > 0:
            self.sell(pt, self.remaining, reason)
        return self.finish(pt, reason)


# --- exit models: each takes a fresh Pos and returns it --------------------
def model_A(tp, sl):
    def run(p):
        if not p.ok:
            return p
        for pt in p.points:
            u = p.unit(pt)
            if u <= 0:
                continue
            if tp is not None and u >= p.entry_price * (1 + tp):
                p.sell(pt, p.remaining, "take_profit")
                return p.finish(pt, "take_profit")
            if sl is not None and u <= p.entry_price * (1 - sl):
                p.sell(pt, p.remaining, "stop_loss")
                return p.finish(pt, "stop_loss")
        return p.liquidate_end()
    return run


def model_B_trail(trail, arm_at_2x):
    def run(p):
        if not p.ok:
            return p
        armed = not arm_at_2x
        peak = p.entry_price
        for pt in p.points:
            u = p.unit(pt)
            if u <= 0:
                continue
            if arm_at_2x and u >= 2.0 * p.entry_price:
                armed = True
            if armed:
                peak = max(peak, u)
                if u <= peak * (1 - trail):
                    p.sell(pt, p.remaining, "trailing_stop")
                    return p.finish(pt, "trailing_stop")
        return p.liquidate_end()
    return run


def model_creator_baseline(p):
    """risk/exit_manager.py creator_baseline price stack, evaluated at
    recorded states only, WITHOUT the 3h clock (model F adds it):
    SL -25%; at 2x sell 50%; then 40% trailing from peak on remainder."""
    if not p.ok:
        return p
    sold_half, peak = False, p.entry_price
    for pt in p.points:
        u = p.unit(pt)
        if u <= 0:
            continue
        peak = max(peak, u)
        if u <= 0.75 * p.entry_price:
            p.sell(pt, p.remaining, "stop_loss")
            return p.finish(pt, "stop_loss")
        if not sold_half and u >= 2.0 * p.entry_price:
            p.sell(pt, p.remaining / 2.0, "sell_half_at_2x")
            sold_half = True
            continue
        if sold_half and u <= peak * 0.60:
            p.sell(pt, p.remaining, "trailing_stop")
            return p.finish(pt, "trailing_stop_after_2x")
    return p.liquidate_end("end_of_data_after_partial" if sold_half else "end_of_data")


def model_C_fixed_horizon(seconds):
    def run(p):
        if not p.ok:
            return p
        target = p.entry_time + timedelta(seconds=seconds)
        for pt in p.points:
            if pt[0] >= target:
                p.sell(pt, p.remaining, "time_exit")
                return p.finish(pt, "time_exit")
        return p.liquidate_end()
    return run


def model_C_3h_live_shape(p):
    """Live rule shape: at any observation aged >=3h with gain < +5%, exit."""
    if not p.ok:
        return p
    for pt in p.points:
        if (pt[0] - p.entry_time) >= timedelta(hours=3):
            u = p.unit(pt)
            if u > 0 and u < 1.05 * p.entry_price:
                p.sell(pt, p.remaining, "time_exit_3h_lt5pct")
                return p.finish(pt, "time_exit_3h_lt5pct")
    return p.liquidate_end()


def model_D(drop, from_peak):
    def run(p):
        if not p.ok:
            return p
        base = p.entry_liq
        peak = p.entry_liq
        for pt in p.points:
            liq = pt[4]
            if liq is None:
                continue
            peak = max(peak, liq) if peak is not None else liq
            ref = peak if from_peak else base
            if ref and liq <= ref * (1 - drop):
                p.sell(pt, p.remaining, "liquidity_deterioration")
                return p.finish(pt, "liquidity_deterioration")
        return p.liquidate_end()
    return run


def model_F_live_stack(p):
    """Full live creator_baseline stack incl. 3h / <+5% time exit."""
    if not p.ok:
        return p
    sold_half, peak = False, p.entry_price
    for pt in p.points:
        u = p.unit(pt)
        if u <= 0:
            continue
        peak = max(peak, u)
        if u <= 0.75 * p.entry_price:
            p.sell(pt, p.remaining, "stop_loss")
            return p.finish(pt, "stop_loss")
        if not sold_half and u >= 2.0 * p.entry_price:
            p.sell(pt, p.remaining / 2.0, "sell_half_at_2x")
            sold_half = True
            continue
        if sold_half and u <= peak * 0.60:
            p.sell(pt, p.remaining, "trailing_stop")
            return p.finish(pt, "trailing_stop_after_2x")
        if (pt[0] - p.entry_time) >= timedelta(hours=3) and u < 1.05 * p.entry_price:
            p.sell(pt, p.remaining, "time_exit_3h_lt5pct")
            return p.finish(pt, "time_exit_3h_lt5pct")
    return p.liquidate_end("end_of_data_after_partial" if sold_half else "end_of_data")


def build_configs():
    cfgs = {}
    for tp in (0.25, 0.50, 1.00, 2.00):
        for sl in (0.15, 0.25, 0.40):
            cfgs[f"A_TP{int(tp*100)}_SL{int(sl*100)}"] = model_A(tp, sl)
    cfgs["A_owner_quick_exit_TP10"] = model_A(0.10, None)  # owner quick-exit: TP +10%
    for tr in (0.25, 0.40, 0.50):
        cfgs[f"B_trail{int(tr*100)}_from_entry"] = model_B_trail(tr, False)
        cfgs[f"B_trail{int(tr*100)}_after_2x"] = model_B_trail(tr, True)
    cfgs["B_creator_baseline"] = model_creator_baseline
    cfgs["C_30min_owner_quick_exit_horizon"] = model_C_fixed_horizon(1800)
    cfgs["C_1h"] = model_C_fixed_horizon(3600)
    cfgs["C_3h_live_shape"] = model_C_3h_live_shape
    cfgs["C_6h"] = model_C_fixed_horizon(6 * 3600)
    cfgs["C_24h"] = model_C_fixed_horizon(24 * 3600)
    for x in (0.30, 0.50):
        cfgs[f"D_liq_drop{int(x*100)}_from_entry"] = model_D(x, False)
        cfgs[f"D_liq_drop{int(x*100)}_from_peak"] = model_D(x, True)
    cfgs["F_live_creator_baseline_stack"] = model_F_live_stack
    return cfgs


def model_F_combined_factory(sl, tp, trail, horizon_s):
    """Stack chosen on VALIDATION only: SL, trailing-from-entry, fixed TP,
    time cap — first trigger wins (SL/trailing/TP checked per observation,
    time cap at first observation at/after horizon)."""
    def run(p):
        if not p.ok:
            return p
        peak = p.entry_price
        target = p.entry_time + timedelta(seconds=horizon_s)
        for pt in p.points:
            u = p.unit(pt)
            if u > 0:
                peak = max(peak, u)
                if u <= p.entry_price * (1 - sl):
                    p.sell(pt, p.remaining, "stop_loss")
                    return p.finish(pt, "stop_loss")
                if u <= peak * (1 - trail):
                    p.sell(pt, p.remaining, "trailing_stop")
                    return p.finish(pt, "trailing_stop")
                if u >= p.entry_price * (1 + tp):
                    p.sell(pt, p.remaining, "take_profit")
                    return p.finish(pt, "take_profit")
            if pt[0] >= target:
                p.sell(pt, p.remaining, "time_cap")
                return p.finish(pt, "time_cap")
        return p.liquidate_end()
    return run


def summarise(results):
    n = len(results)
    closed = [r for r in results if r.ok]
    pnls = [r.pnl for r in results]
    wins = [r.pnl for r in closed if r.pnl > 0]
    gw = sum(r.pnl for r in results if r.pnl > 0)
    gl = -sum(r.pnl for r in results if r.pnl <= 0)
    equity, peak, mdd = 0.0, 0.0, 0.0
    for r in sorted(results, key=lambda x: x.exit_time or datetime.max):
        equity += r.pnl
        peak = max(peak, equity)
        mdd = max(mdd, peak - equity)
    exp_sol = sum(pnls) / n if n else None
    return {
        "n": n, "n_closed": len(closed),
        "validated": len(closed) >= 30,
        "win_rate_closed": (len(wins) / len(closed)) if closed else None,
        "expectancy_sol": exp_sol,
        "expectancy_pct_of_stake": (exp_sol / SIZE * 100.0) if exp_sol is not None else None,
        "profit_factor": (gw / gl) if gl > 0 else None,
        "total_net_sol": sum(pnls),
        "mean_hold_obs": (statistics.mean(r.hold_obs for r in closed) if closed else None),
        "median_hold_obs": (statistics.median(r.hold_obs for r in closed) if closed else None),
        "mean_hold_s": (statistics.mean(r.hold_s for r in closed) if closed else None),
        "median_hold_s": (statistics.median(r.hold_s for r in closed) if closed else None),
        "unsellable_rate": (sum(1 for r in results if r.unsellable or not r.ok) / n) if n else None,
        "n_unmeasured": sum(1 for r in results if not r.ok),
        "max_drawdown_sol": mdd,
        "exit_reasons": dict(Counter(r.reason for r in results)),
    }


def part2(con):
    launches = load_launches(con)
    n = len(launches)
    cut = int(0.6 * n)
    splits = {"validation_first60": launches[:cut], "test_last40": launches[cut:],
              "overall": launches}
    cohorts = {
        "ALL": lambda l: True,
        "DEVBUY_positive": lambda l: l.dev_buy_pct is not None and l.dev_buy_pct > 0,
    }
    cfgs = build_configs()

    def run_set(cfg_fn, ls):
        return [cfg_fn(Pos(l)) for l in ls]

    # Validation-driven selection for F_combined (components by family best
    # expectancy on the validation split, ALL cohort, validated configs only).
    val = splits["validation_first60"]
    val_summ = {name: summarise(run_set(fn, val)) for name, fn in cfgs.items()}

    def best(prefix):
        cands = [(v["expectancy_sol"], k) for k, v in val_summ.items()
                 if k.startswith(prefix) and v["validated"] and v["expectancy_sol"] is not None]
        return max(cands)[1] if cands else None
    bestA, bestB, bestC = best("A_TP"), best("B_trail"), best("C_")
    sel = {"best_A_on_validation": bestA, "best_B_on_validation": bestB,
           "best_C_on_validation": bestC}
    # Parse chosen components; fall back to spec defaults if unvalidated.
    import re
    m = re.match(r"A_TP(\d+)_SL(\d+)", bestA or "A_TP50_SL25")
    tp_c, sl_c = int(m.group(1)) / 100, int(m.group(2)) / 100
    m = re.match(r"B_trail(\d+)_", bestB or "B_trail40_from_entry")
    trail_c = int(m.group(1)) / 100
    hor = {"C_30min_owner_quick_exit_horizon": 1800, "C_1h": 3600,
           "C_3h_live_shape": 3 * 3600, "C_6h": 6 * 3600, "C_24h": 24 * 3600}
    hor_c = hor.get(bestC or "C_1h", 3600)
    sel.update({"combined_SL": sl_c, "combined_TP": tp_c, "combined_trail": trail_c,
                "combined_time_cap_s": hor_c})
    cfgs["F_combined_best_on_validation"] = model_F_combined_factory(sl_c, tp_c, trail_c, hor_c)

    tables = {}
    for cname, cf in cohorts.items():
        tables[cname] = {}
        for sname, ls in splits.items():
            sub = [l for l in ls if cf(l)]
            tables[cname][sname] = {name: summarise(run_set(fn, sub))
                                    for name, fn in cfgs.items()}

    # MFE / MAE on spot vs entry price, observation resolution.
    mfes, maes, first_delays, gaps = [], [], [], []
    for l in launches:
        p = Pos(l)
        if not p.ok:
            continue
        spots = [pt[3] for pt in p.points if pt[3]]
        if not spots:
            continue
        mfes.append((max(spots) / p.entry_price - 1) * 100)
        maes.append((min(spots) / p.entry_price - 1) * 100)
        first_delays.append((p.points[0][0] - l.t0).total_seconds())
        times = [l.t0] + [pt[0] for pt in l.path]
        gaps += [(b - a).total_seconds() for a, b in zip(times, times[1:])]
    mfe_mae = {"n_paths": len(mfes),
               "mfe_pct_quantiles": quantiles(mfes),
               "mae_pct_quantiles": quantiles(maes),
               "share_paths_ever_above_entry": (sum(1 for x in mfes if x > 0) / len(mfes)) if mfes else None,
               "share_paths_mfe_ge_10pct": (sum(1 for x in mfes if x >= 10) / len(mfes)) if mfes else None,
               "share_paths_mfe_ge_100pct": (sum(1 for x in mfes if x >= 100) / len(mfes)) if mfes else None,
               "median_first_post_entry_delay_s": quantiles(first_delays).get("p50"),
               "median_observation_gap_s": quantiles(gaps).get("p50")}

    # Model E evidence: stored sell/trade events.
    ev = {r[0]: r[1] for r in con.execute(
        "SELECT event_type, COUNT(*) FROM token_events GROUP BY event_type")}
    sell_like = sum(c for t, c in ev.items() if "SELL" in t.upper() or "TRADE" in t.upper())
    return {"population_launches_with_features": n,
            "split_sizes": {k: len(v) for k, v in splits.items()},
            "cohort_sizes": {c: {s: sum(1 for l in ls if cf(l)) for s, ls in splits.items()}
                             for c, cf in cohorts.items()},
            "selection": sel, "validation_summaries": val_summ,
            "tables": tables, "mfe_mae": mfe_mae,
            "model_E_evidence": {"token_events_by_type": ev,
                                 "sell_or_trade_events": sell_like},
            "model_D_note": "MEASURABLE: snapshots carry virtual_sol (curve) / "
                            "sol_reserve (pumpswap); D uses those fields only."}


def main():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        r1 = part1(con)
        r2 = part2(con)
    finally:
        con.close()
    (HERE / "reconciliation.json").write_text(json.dumps(r1, indent=2, default=str))
    live = r1["live_reference"]
    out = {"meta": {
        "db_copy": "research/phase7/research.db (read-only copy; live DB never queried)",
        "size_sol": SIZE, "network_per_leg_sol": NETWORK,
        "curve_fee_rate_per_side": CURVE_FEE_RATE,
        "resolution": "Exits evaluated ONLY at recorded observation times; no interpolation.",
        "part1_identity": "PnL_fills = SUM_sell(price*qty - 0.001505) - SUM_buy(price*qty + 0.001505); "
                          "fee_sol = venue_fee + 0.001505 (network constant, transaction_costs.py)."},
        "part1": r1, "live_reference_row": live, "part2": r2}
    (HERE / "exit_research_results.json").write_text(json.dumps(out, indent=2, default=str))
    print(json.dumps({"part1": {k: r1[k] for k in
                                ("n_closed", "n_reconciled_exact_1e-9", "n_with_deltas",
                                 "total_recorded_pnl_sol", "total_fills_pnl_sol",
                                 "n_closed_multi_sell_fills", "n_open", "fee_decomposition_check")},
                      "live_reference": live, "f62": r1["f62"],
                      "open_checks": r1["open_position_checks"],
                      "pop": r2["population_launches_with_features"],
                      "splits": r2["split_sizes"], "cohorts": r2["cohort_sizes"],
                      "selection": r2["selection"], "mfe_mae": r2["mfe_mae"],
                      "model_E": r2["model_E_evidence"]}, indent=2, default=str))


if __name__ == "__main__":
    main()
