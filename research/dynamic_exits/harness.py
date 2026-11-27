"""Dynamic-exit evaluation harness — DYNAMIC_EXIT_DESIGN.md §4.

PAPER-ONLY RESEARCH on a COPY of the live DB (research/dynamic_exits/eval.db,
sqlite mode=ro). The live DB is never opened by this module.

Regimes:
  A STREAM   — curve_state_updates; entry at first recorded state.
  B SNAPSHOT — Phase 7 population/harness conventions (market_state_snapshots).

Models:
  baseline — REAL risk.exit_manager.ExitManager(variant="creator_baseline")
             at live config (stop -25, sell-half at 2x, trailing 40 after 2x,
             time exit 3h / <+5%), driven over synthetic
             execution.paper_executor.PositionState objects, priced exactly
             as PaperExecutor.valuation() prices them (F-33): estimated exit
             price = sol_out_for_tokens(state, remaining_qty)/remaining_qty.
  quick    — static +10% TP / 30-min, mirrored EXACTLY from
             backtesting/strategy_search.py EXIT_SPECS["QUICK"] (kind
             "QUICK", lines ~625-640 as read 2026-11-27): iterate points in
             order; u = unit exit value of ONE token (pos.unit(p) =
             exit_value(kind, state, spot, 1.0)); if u >= 1.10*entry_price
             -> sell all, reason take_profit; else if point time >=
             entry_time + 1800s -> sell all, reason time_exit (the time
             check runs even when u <= 0, after the TP check); no stop-loss
             (that is QUICK_SL, a different spec). End of points ->
             liquidate at last point. Fills are priced by selling the full
             remaining quantity into the recorded state.
  dynamic  — REAL ExitManager(variant="dynamic"); see run_dynamic(). Grid
             and freeze rule per design §2. If the variant is not yet
             implemented in risk/exit_manager.py, `dynamic` stage reports
             PENDING_IMPLEMENTATION and everything else still runs.

Accounting (Phase 7 F-07 conventions): entry cost = SIZE + NETWORK;
each executed sell leg adds (sol_out - NETWORK) to realised proceeds;
partial sells remove a pro-rata share of the original cost basis into
realized_basis_sol (tracked, though headline PnL = total proceeds -
SIZE - NETWORK is leg-count exact either way). A sell simulating to
<= 1e-6 SOL is unsellable: valued 0, counted, position ends unsellable.
End of data: liquidate remaining at the last recorded state, same rule.
Costs: 1.25%/side curve fee inside the swap math; NETWORK = 0.001505 SOL
per executed leg (entry + each sell leg).

Max drawdown convention: backtesting/strategy_search.py block() ->
phase8 summarise_ext: equity = cumulative net SOL in close (resolved_at)
order; max_dd_sol = max peak-to-trough; max_drawdown_pct =
max_dd_sol / (n_entries * SIZE) * 100 (percent of deployed stake).
Part 22 gates mirror strategy_search.search_gates: n_closed>=30,
expectancy>0, PF>=1.20, DD%<=35, unsellable<=10%; n_closed<30 ->
UNVALIDATED. Unsellable rate here = positions ending unsellable (plus,
snapshot regime, unmeasured positions with no post-entry state) /
n_entries — the Phase 7 summarise() convention.

Usage:
  python -m research.dynamic_exits.harness            # all available stages
  python -m research.dynamic_exits.harness dynamic    # dynamic stage only
"""
from __future__ import annotations

import json
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
DB = HERE / "eval.db"
RESULTS = HERE / "results.json"

from execution import bonding_curve_simulator as curve          # noqa: E402
from execution import pumpswap_simulator as pumpswap            # noqa: E402
from execution.paper_executor import PositionState              # noqa: E402
from execution.transaction_costs import CURVE_FEE_RATE, network_costs  # noqa: E402
from risk import exit_manager as em                             # noqa: E402

NETWORK = network_costs()  # 0.001505
SIZE = 0.0472
DUST = 1e-6
CUTOVER = "2026-11-26 22:57:38"

# Live baseline config: config/risk_limits.yaml (stop_loss_pct 25 ->
# -25.0, trailing_stop_after_2x_pct 40, time_exit_hours 3).
BASELINE_KWARGS = dict(stop_loss_pct=-25.0, trailing_stop_pct=40.0,
                       time_exit_hours=3.0)

CENTRE_DYNAMIC = dict(arm_pct=15.0, trail_giveback_points=12.0, ladder="centre")
TP_LADDERS = {
    "centre": [[10, 60.0], [60, 40.0], [180, 25.0], [None, 15.0]],
    "lower": [[10, 40.0], [60, 25.0], [180, 15.0], [None, 10.0]],
}


def parse(s):
    if s is None:
        return None
    try:
        return datetime.fromisoformat(str(s))
    except ValueError:
        return None


def dynamic_available() -> bool:
    try:
        em.ExitManager(variant="dynamic")
        return True
    except Exception:
        return False


# ===========================================================================
# Shared outcome + metrics
# ===========================================================================
class Outcome:
    __slots__ = ("mint", "ok", "closed", "unsellable", "pnl", "reason",
                 "entry_time", "exit_time", "hold_min", "peak_gain_pct",
                 "realised_gain_pct", "rule_pnls")

    def __init__(self, mint):
        self.mint = mint
        self.ok = False            # entry constructed
        self.closed = False
        self.unsellable = False
        self.pnl = -SIZE - NETWORK
        self.reason = "unmeasured"
        self.entry_time = None
        self.exit_time = None
        self.hold_min = None
        self.peak_gain_pct = None
        self.realised_gain_pct = None
        self.rule_pnls = []        # (closing rule, pnl) — final close only


def gates(m: dict) -> dict:
    checks = {
        "min_30_closed": (m["n_closed"] or 0) >= 30,
        "expectancy_positive": (m["expectancy_sol"] or 0) > 0,
        "profit_factor_ge_1_20": (m["profit_factor"] or 0) >= 1.20,
        "drawdown_le_35pct": (m["max_drawdown_pct"] is not None
                              and m["max_drawdown_pct"] <= 35.0),
        "unsellable_le_10pct": (m["unsellable_pct"] is not None
                                and m["unsellable_pct"] <= 10.0),
    }
    unvalidated = (m["n_closed"] or 0) < 30
    return {"checks": checks, "passed": all(checks.values()),
            "verdict": ("UNVALIDATED" if unvalidated
                        else ("PASS" if all(checks.values()) else "FAIL"))}


def summarise(outcomes: list[Outcome]) -> dict:
    n = len(outcomes)
    closed = [o for o in outcomes if o.closed]
    pnls = [o.pnl for o in outcomes]
    gw = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p <= 0)
    equity, peak, mdd = 0.0, 0.0, 0.0
    for o in sorted(outcomes, key=lambda x: x.exit_time or datetime.max):
        equity += o.pnl
        peak = max(peak, equity)
        mdd = max(mdd, peak - equity)
    dd_pct = (mdd / (n * SIZE) * 100.0) if n else None
    caps = []
    for o in closed:
        if o.peak_gain_pct is not None and o.peak_gain_pct > 0:
            caps.append(o.realised_gain_pct / o.peak_gain_pct)
    holds = [o.hold_min for o in closed if o.hold_min is not None]
    rule_stats: dict[str, dict] = {}
    rc: Counter = Counter()
    for o in outcomes:
        rc[o.reason] += 1
        for rule, pnl in o.rule_pnls:
            d = rule_stats.setdefault(rule, {"fires": 0, "pnls": []})
            d["fires"] += 1
            d["pnls"].append(pnl)
    exp_sol = (sum(pnls) / n) if n else None
    m = {
        "n_entries": n,
        "n_closed": len(closed),
        "n_unmeasured": n - len(closed),
        "expectancy_sol": exp_sol,
        "expectancy_pct": (exp_sol / SIZE * 100.0) if exp_sol is not None else None,
        "profit_factor": (gw / gl) if gl > 0 else None,
        "win_pct": (sum(1 for o in closed if o.pnl > 0) / len(closed) * 100.0) if closed else None,
        "median_hold_min": statistics.median(holds) if holds else None,
        "unsellable_pct": (sum(1 for o in outcomes if o.unsellable or not o.closed) / n * 100.0) if n else None,
        "n_unsellable": sum(1 for o in outcomes if o.unsellable),
        "max_drawdown_sol": mdd,
        "max_drawdown_pct": dd_pct,
        "total_net_sol": sum(pnls),
        "mfe_capture_median": statistics.median(caps) if caps else None,
        "mfe_capture_mean": (sum(caps) / len(caps)) if caps else None,
        "mfe_capture_n": len(caps),
        "exit_reasons": dict(rc),
        "per_rule": {r: {"fires": d["fires"],
                         "mean_net_pnl_sol": (sum(d["pnls"]) / len(d["pnls"])) if d["pnls"] else None}
                     for r, d in sorted(rule_stats.items())},
    }
    m["gates"] = gates(m)
    return m


# ===========================================================================
# Generic ExitManager replay (curve states OR snapshot points)
# A "point" is (when, exit_price_for_qty_fn, sell_fn, unit_price_fn) built by
# the regime loaders below; the engine only sees prices + swap results.
# ===========================================================================
class ReplayPos:
    """Drives a real ExitManager over one entry. sell_fn(state_pt, qty) ->
    gross-net SOL out (before network) for selling qty at that point."""

    def __init__(self, mint, entry_time, entry_price, qty, points):
        self.mint = mint
        self.entry_time = entry_time
        self.entry_price = entry_price
        self.qty0 = qty
        self.points = points  # list of dicts: when, est_price(qty), unit_price, sell(qty)
        self.remaining = qty
        self.proceeds = 0.0        # net of per-leg network
        self.realized_basis = 0.0  # F-07 accumulator (pro-rata basis removed)
        self.unsellable = False
        self.peak_unit = entry_price

    def sell(self, pt, qty):
        out = pt["sell"](qty)
        if out <= DUST:
            self.unsellable = True
            self.remaining = 0.0
            return False
        self.proceeds += out - NETWORK
        self.realized_basis += (SIZE + NETWORK) * (qty / self.qty0)
        self.remaining -= qty
        return True


def run_exit_manager(mint, entry_time, entry_price, qty, points, manager) -> Outcome:
    o = Outcome(mint)
    o.ok = True
    o.entry_time = entry_time
    rp = ReplayPos(mint, entry_time, entry_price, qty, points)
    pos = PositionState(strategy="replay", mint=mint, quantity=qty,
                        entry_price=entry_price,
                        cost_basis_sol=SIZE + NETWORK, opened_at=entry_time,
                        venue="curve", peak_price=entry_price)
    # Design §3 fields (present once the dynamic implementation lands;
    # harmless attributes until then).
    if not hasattr(pos, "peak_at"):
        pos.peak_at = entry_time
    if not hasattr(pos, "harvested"):
        pos.harvested = False
    closing_rule = "end_of_data"

    def finish(pt, rule):
        o.closed = True
        o.reason = rule
        o.exit_time = pt["when"]
        o.hold_min = (pt["when"] - entry_time).total_seconds() / 60.0
        o.pnl = rp.proceeds - SIZE - NETWORK
        o.unsellable = rp.unsellable
        o.peak_gain_pct = (rp.peak_unit / entry_price - 1.0) * 100.0
        o.realised_gain_pct = o.pnl / SIZE * 100.0
        o.rule_pnls = [(rule, o.pnl)]
        return o

    for pt in points:
        if rp.remaining <= 0:
            break
        est = pt["est_price"](rp.remaining)
        rp.peak_unit = max(rp.peak_unit, pt["unit_price"](), est)
        if est <= 0:
            continue
        pos.quantity = rp.remaining
        decision = manager.evaluate(pos, est, pt["when"])
        rp.peak_unit = max(rp.peak_unit, (pos.peak_price or 0.0))
        if decision.action == "NONE":
            continue
        if decision.action == "SELL_PARTIAL":
            sell_qty = rp.remaining * decision.fraction
            if not rp.sell(pt, sell_qty):
                return finish(pt, "unsellable")
            # F-08 confirm step via the REAL confirm function (covers
            # sell_half_at_2x today and dynamic_partial_harvest once the
            # generalised confirm lands; fall back to module function).
            res = SimpleNamespace(status="FILLED")
            confirmed = False
            try:
                confirmed = em.confirm_partial_exit(pos, decision, res)
            except Exception:
                confirmed = False
            if not confirmed and decision.rule == "dynamic_partial_harvest":
                pos.harvested = True
            continue
        # SELL_ALL
        closing_rule = decision.rule or "sell_all"
        if not rp.sell(pt, rp.remaining):
            return finish(pt, "unsellable")
        return finish(pt, closing_rule)
    # End of data: liquidate at last point under the same rule.
    pt = points[-1]
    rp.peak_unit = max(rp.peak_unit, pt["unit_price"](),
                       pt["est_price"](rp.remaining) if rp.remaining > 0 else 0.0)
    if rp.remaining > 0:
        if not rp.sell(pt, rp.remaining):
            return finish(pt, "unsellable")
    return finish(pt, closing_rule if closing_rule != "end_of_data" else "end_of_data")


def run_quick(mint, entry_time, entry_price, qty, points) -> Outcome:
    """QUICK mirrored from strategy_search.py kind == "QUICK" (see header)."""
    o = Outcome(mint)
    o.ok = True
    o.entry_time = entry_time
    rp = ReplayPos(mint, entry_time, entry_price, qty, points)
    target = entry_time + timedelta(seconds=1800)

    def finish(pt, rule):
        o.closed = True
        o.reason = rule
        o.exit_time = pt["when"]
        o.hold_min = (pt["when"] - entry_time).total_seconds() / 60.0
        o.pnl = rp.proceeds - SIZE - NETWORK
        o.unsellable = rp.unsellable
        o.peak_gain_pct = (rp.peak_unit / entry_price - 1.0) * 100.0
        o.realised_gain_pct = o.pnl / SIZE * 100.0
        o.rule_pnls = [(rule, o.pnl)]
        return o

    for pt in points:
        u = pt["unit_price"]()
        rp.peak_unit = max(rp.peak_unit, u)
        if u > 0 and u >= 1.10 * entry_price:
            if not rp.sell(pt, rp.remaining):
                return finish(pt, "unsellable")
            return finish(pt, "take_profit")
        if pt["when"] >= target:
            if not rp.sell(pt, rp.remaining):
                return finish(pt, "unsellable")
            return finish(pt, "time_exit")
    pt = points[-1]
    if rp.remaining > 0 and not rp.sell(pt, rp.remaining):
        return finish(pt, "unsellable")
    return finish(pt, "end_of_data")


# ===========================================================================
# REGIME A — STREAM
# CurveState mapping from curve_state_updates rows (see SUMMARY.md):
#   virtual_sol            -> CurveState.virtual_sol            (direct)
#   virtual_tokens         -> CurveState.virtual_tokens         (direct)
#   real_tokens_remaining  -> CurveState.real_tokens_remaining  (direct)
#   spot_price_sol         -> NOT a CurveState field; CurveState.spot_price
#                             is the derived property virtual_sol/virtual_tokens.
#                             The stored column is used only as the QUICK
#                             unit-price fallback cross-check (identical
#                             construction in strategy_search.load_curve_launches).
#   complete               -> NOT a CurveState field; not consumed by
#                             simulate_buy/simulate_sell/sol_out_for_tokens.
#                             Ignored (documented).
#   real_sol_reserves      -> NOT stored in curve_state_updates and NOT a
#                             CurveState field; simulate_sell /
#                             sol_out_for_tokens consume ONLY virtual_sol
#                             and virtual_tokens (k = vs*vt). Nothing to map.
# ===========================================================================
def load_stream(con):
    con.row_factory = sqlite3.Row
    by_mint: dict[str, list] = defaultdict(list)
    for r in con.execute(
            "SELECT mint, virtual_sol, virtual_tokens, real_tokens_remaining, "
            "spot_price_sol, received_at FROM curve_state_updates "
            "ORDER BY mint, received_at, id"):
        by_mint[r["mint"]].append(r)
    entries = []  # (mint, entry_time, entry_price, qty, points)
    span = {"rows": 0, "mints_total": len(by_mint), "mints_ge5": 0,
            "population": 0, "first": None, "last": None}
    for mint, rows in by_mint.items():
        span["rows"] += len(rows)
        if len(rows) < 5:
            continue
        span["mints_ge5"] += 1
        states = []
        for r in rows:
            when = parse(r["received_at"])
            if when is None or r["virtual_sol"] is None or r["virtual_tokens"] is None:
                continue
            st = curve.CurveState(
                virtual_sol=r["virtual_sol"], virtual_tokens=r["virtual_tokens"],
                real_tokens_remaining=r["real_tokens_remaining"] or 0.0)
            states.append((when, st, r["spot_price_sol"]))
        if len(states) < 5:
            continue
        when0, st0, _ = states[0]
        buy = curve.simulate_buy(st0, SIZE)
        if buy.tokens_out <= 0 or not buy.avg_price:
            continue
        points = []
        for when, st, spot in states[1:]:
            points.append({
                "when": when,
                "est_price": (lambda s: (lambda q: (curve.sol_out_for_tokens(s, q) / q) if q > 0 else 0.0))(st),
                "unit_price": (lambda s, sp: (lambda: sp if sp else s.spot_price))(st, spot),
                "sell": (lambda s: (lambda q: curve.simulate_sell(s, q).sol_out))(st),
            })
        if not points:
            continue
        entries.append((mint, when0, buy.avg_price, buy.tokens_out, points))
        span["first"] = min(span["first"] or when0, when0)
        span["last"] = max(span["last"] or when0, when0)
    entries.sort(key=lambda e: e[1])
    span["population"] = len(entries)
    return entries, span


# ===========================================================================
# REGIME B — SNAPSHOT (Phase 7 population & conventions, reused)
# ===========================================================================
SNAPSHOT_DB = ROOT / "research" / "phase7" / "research.db"


def load_snapshot(_con=None):
    """Phase 7 population = the Phase 7 DB copy (research/phase7/research.db),
    which yields exactly the 1,808 launches of EXIT_RESEARCH.md. (The current
    live-DB copy has since grown beyond that population; using it would
    silently change the pre-registered Regime B population.)"""
    sys.path.insert(0, str(ROOT / "research" / "phase7"))
    import exit_research as p7  # Phase 7 harness: load_launches + Pos entry
    con = sqlite3.connect(f"file:{SNAPSHOT_DB}?mode=ro", uri=True)
    try:
        launches = p7.load_launches(con)
    finally:
        con.close()
    entries = []
    for l in launches:
        p = p7.Pos(l)
        if not p.ok:
            entries.append((l.mint, l.t0, None, None, None, False))
            continue
        points = []
        for pt in p.points:
            when, kind, st, spot, liq = pt
            def mk(kind=kind, st=st, spot=spot):
                def est(q):
                    if q <= 0:
                        return 0.0
                    return p7.exit_value(kind, st, spot, q) / q
                def unit():
                    return p7.exit_value(kind, st, spot, 1.0)
                def sell(q):
                    return p7.exit_value(kind, st, spot, q)
                return {"when": when, "est_price": est, "unit_price": unit, "sell": sell}
            points.append(mk())
        entries.append((l.mint, p.entry_time, p.entry_price, p.qty, points, True))
    return entries


def run_snapshot_model(entries, fn):
    out = []
    for mint, t0, ep, qty, points, ok in entries:
        if not ok or not points:
            o = Outcome(mint)
            o.reason = "unmeasured_no_post_entry_state"
            out.append(o)
            continue
        out.append(fn(mint, t0, ep, qty, points))
    return out


# ===========================================================================
# Dynamic manager construction (design §2 kwargs; tolerant of the exact
# kwarg names the parallel implementation chose — inspect signature).
# ===========================================================================
def make_dynamic(arm, giveback, ladder):
    import inspect
    sig = inspect.signature(em.ExitManager.__init__).parameters
    kw: dict = {"variant": "dynamic"}
    cand = {
        "arm_pct": arm, "trail_giveback_points": giveback,
        "giveback_points": giveback, "trailing_giveback_points": giveback,
        "tp_ladder": TP_LADDERS[ladder], "ladder": ladder,
    }
    for k, v in cand.items():
        if k in sig:
            kw[k] = v
    kw.update(BASELINE_KWARGS if "stop_loss_pct" in sig else {})
    return em.ExitManager(**kw)


def dynamic_config_name(arm, giveback, ladder):
    return f"dynamic_arm{int(arm)}_gb{int(giveback)}_{ladder}"


# ===========================================================================
# Live post-cutover anecdote (descriptive only)
# ===========================================================================
def anecdote(con, dyn_manager):
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM paper_positions WHERE opened_at >= ? ORDER BY opened_at",
        (CUTOVER,))]
    # Original BUY quantities for closed rows (quantity column is zeroed).
    buy_qty = {}
    try:
        for r in con.execute(
                "SELECT o.mint mint, f.quantity q FROM paper_fills f "
                "JOIN paper_orders o ON o.id = f.order_id WHERE o.side='BUY'"):
            buy_qty.setdefault(r["mint"], r["q"])
    except sqlite3.Error:
        pass
    table = []
    for row in rows:
        mint = row["mint"]
        opened = parse(row["opened_at"])
        qty = row["quantity"] if row["quantity"] else buy_qty.get(mint)
        qty_note = "stored" if row["quantity"] else ("from_buy_fill" if qty else "unavailable")
        states = []
        for r in con.execute(
                "SELECT virtual_sol, virtual_tokens, real_tokens_remaining, "
                "spot_price_sol, received_at FROM curve_state_updates "
                "WHERE mint = ? ORDER BY received_at, id", (mint,)):
            when = parse(r["received_at"])
            if when is None or opened is None or when <= opened:
                continue
            st = curve.CurveState(virtual_sol=r["virtual_sol"],
                                  virtual_tokens=r["virtual_tokens"],
                                  real_tokens_remaining=r["real_tokens_remaining"] or 0.0)
            states.append((when, st, r["spot_price_sol"]))
        rec = {"mint": mint, "opened_at": row["opened_at"],
               "stored_status": row["status"], "entry_price": row["entry_price"],
               "quantity": qty, "quantity_source": qty_note,
               "n_stream_states_after_entry": len(states)}
        if qty and states:
            points = [{
                "when": w,
                "est_price": (lambda s: (lambda q: (curve.sol_out_for_tokens(s, q) / q) if q > 0 else 0.0))(s),
                "unit_price": (lambda s, sp: (lambda: sp if sp else s.spot_price))(s, sp),
                "sell": (lambda s: (lambda q: curve.simulate_sell(s, q).sol_out))(s),
            } for w, s, sp in states]
            base = run_exit_manager(mint, opened, row["entry_price"], qty, points,
                                    em.ExitManager(variant="creator_baseline", **BASELINE_KWARGS))
            rec["baseline"] = {"pnl_sol": base.pnl, "reason": base.reason,
                               "hold_min": base.hold_min, "unsellable": base.unsellable}
            if dyn_manager is not None:
                dyn = run_exit_manager(mint, opened, row["entry_price"], qty, points, dyn_manager)
                rec["dynamic_frozen"] = {"pnl_sol": dyn.pnl, "reason": dyn.reason,
                                         "hold_min": dyn.hold_min, "unsellable": dyn.unsellable}
            else:
                rec["dynamic_frozen"] = "PENDING_IMPLEMENTATION"
        table.append(rec)
    return table


# ===========================================================================
# Stages
# ===========================================================================
def load_results() -> dict:
    if RESULTS.exists():
        return json.loads(RESULTS.read_text())
    return {}


def save_results(res: dict):
    RESULTS.write_text(json.dumps(res, indent=2, default=str))


def stage_core(res: dict):
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        entries, span = load_stream(con)
        cut = int(0.6 * len(entries))
        splits = {"validation": entries[:cut], "holdout": entries[cut:]}
        res["stream_span"] = {**span, "first": str(span["first"]), "last": str(span["last"]),
                              "validation_n": cut, "holdout_n": len(entries) - cut}
        res.setdefault("stream", {})
        baseline = lambda: em.ExitManager(variant="creator_baseline", **BASELINE_KWARGS)  # noqa: E731
        for sname, es in splits.items():
            res["stream"][sname] = {
                "baseline": summarise([run_exit_manager(m, t, ep, q, pts, baseline()) for m, t, ep, q, pts in es]),
                "quick": summarise([run_quick(m, t, ep, q, pts) for m, t, ep, q, pts in es]),
            }
        # Snapshot regime
        launches = load_snapshot()
        n = len(launches)
        scut = int(0.6 * n)
        ssplits = {"validation": launches[:scut], "test": launches[scut:]}
        res["snapshot_population"] = {"n_launches": n, "validation_n": scut, "test_n": n - scut}
        res.setdefault("snapshot", {})
        for sname, es in ssplits.items():
            res["snapshot"][sname] = {
                "baseline": summarise(run_snapshot_model(es, lambda m, t, ep, q, pts: run_exit_manager(m, t, ep, q, pts, baseline()))),
                "quick": summarise(run_snapshot_model(es, run_quick)),
            }
        res["anecdote"] = anecdote(con, None)
    finally:
        con.close()
    return res


def stage_dynamic(res: dict):
    if not dynamic_available():
        res["dynamic_status"] = ("PENDING_IMPLEMENTATION: risk/exit_manager.py "
                                 "ExitManager has no variant='dynamic' yet. Run "
                                 "`python -m research.dynamic_exits.harness dynamic` "
                                 "after the dynamic variant lands.")
        return res
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        entries, span = load_stream(con)
        cut = int(0.6 * len(entries))
        val, hold = entries[:cut], entries[cut:]
        grid = {}
        for arm in (10, 15, 20, 25):
            for gb in (8, 12, 20):
                name = dynamic_config_name(arm, gb, "centre")
                mgr = lambda a=arm, g=gb: make_dynamic(a, g, "centre")  # noqa: E731
                grid[name] = summarise([run_exit_manager(m, t, ep, q, pts, mgr()) for m, t, ep, q, pts in val])
        res.setdefault("stream", {}).setdefault("validation", {})["dynamic_grid"] = grid
        # Freeze rule (design §2).
        eligible = [(v["expectancy_sol"], v["profit_factor"] or 0.0, k)
                    for k, v in grid.items() if v["n_closed"] >= 30 and v["expectancy_sol"] is not None]
        if eligible:
            eligible.sort(key=lambda x: (x[0], x[1]))
            best_name = eligible[-1][2]
            parts = best_name.split("_")
            arm = int(parts[1].replace("arm", ""))
            gb = int(parts[2].replace("gb", ""))
            # Lower ladder at the best (arm, giveback).
            low_name = dynamic_config_name(arm, gb, "lower")
            low = summarise([run_exit_manager(m, t, ep, q, pts, make_dynamic(arm, gb, "lower")) for m, t, ep, q, pts in val])
            res["stream"]["validation"]["dynamic_grid"][low_name] = low
            cands = {best_name: grid[best_name], low_name: low}
            frozen_name = max(cands, key=lambda k: (cands[k]["expectancy_sol"], cands[k]["profit_factor"] or 0.0))
            ladder = "lower" if frozen_name == low_name else "centre"
            frozen = {"arm_pct": arm, "trail_giveback_points": gb, "ladder": ladder,
                      "config": frozen_name, "unvalidated_freeze": False}
        else:
            frozen = {**CENTRE_DYNAMIC, "config": dynamic_config_name(15, 12, "centre"),
                      "unvalidated_freeze": True}
        res["frozen_dynamic"] = frozen
        fm = lambda: make_dynamic(frozen["arm_pct"], frozen["trail_giveback_points"], frozen["ladder"])  # noqa: E731
        res["stream"]["holdout"]["dynamic_frozen"] = summarise(
            [run_exit_manager(m, t, ep, q, pts, fm()) for m, t, ep, q, pts in hold])
        launches = load_snapshot()
        n = len(launches)
        scut = int(0.6 * n)
        for sname, es in (("validation", launches[:scut]), ("test", launches[scut:])):
            res["snapshot"][sname]["dynamic_frozen"] = summarise(
                run_snapshot_model(es, lambda m, t, ep, q, pts: run_exit_manager(m, t, ep, q, pts, fm())))
        res["anecdote"] = anecdote(con, fm())
        res["dynamic_status"] = "COMPLETE"
    finally:
        con.close()
    return res


def main():
    stage = sys.argv[1] if len(sys.argv) > 1 else "all"
    res = load_results() if stage == "dynamic" else {}
    res.setdefault("meta", {
        "db_copy": "research/dynamic_exits/eval.db (read-only copy of data/pumpfun.db)",
        "size_sol": SIZE, "network_per_leg_sol": NETWORK,
        "curve_fee_rate_per_side": CURVE_FEE_RATE,
        "baseline_kwargs": BASELINE_KWARGS,
        "quick_source": "backtesting/strategy_search.py EXIT_SPECS['QUICK'] kind='QUICK': "
                        "TP at unit>=1.10*entry, else sell at first point >= entry+1800s, no SL",
        "dd_convention": "phase8 summarise_ext via strategy_search block(): cumulative net SOL "
                         "in close order; pct = max_dd_sol/(n_entries*SIZE)*100",
    })
    if stage in ("all", "core"):
        res = stage_core(res)
    if stage in ("all", "dynamic"):
        res = stage_dynamic(res)
    save_results(res)
    print(json.dumps({"stream_span": res.get("stream_span"),
                      "dynamic_status": res.get("dynamic_status"),
                      "frozen_dynamic": res.get("frozen_dynamic")}, indent=2, default=str))


if __name__ == "__main__":
    main()
