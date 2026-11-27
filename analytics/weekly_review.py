"""Weekly performance review (Part 16) — Markdown into data/exports/.

Contents: independent strategy comparison, filter-effectiveness
analysis, false positives, missed opportunities and a calibration
summary. Filter-effectiveness language is DESCRIPTIVE ONLY — it reports
which filters were present on trades/rejections whose outcomes differed
in OUR recorded data. Correlation in a small simulated sample is not a
causal claim, and the report says so.

All figures are SIMULATED (paper trading only).
"""
from __future__ import annotations

import json
import pathlib
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from backend.database.schema import PaperTrade, StrategyDecision, TradeJournal
from backtesting.performance_metrics import TradeRecord, compute_metrics
from intelligence.common import naive

from .daily_report import DEFAULT_EXPORT_DIR
from .strategy_comparison import build_comparison, comparison_to_markdown
from .trade_journal import missed_opportunities


def _parse(text):
    try:
        return json.loads(text) if text else {}
    except (ValueError, TypeError):
        return {}


def _week_trades(session, strategy, start, end):
    rows = session.query(PaperTrade).filter(PaperTrade.strategy == strategy).all()
    out = []
    for r in rows:
        opened = naive(r.opened_at)
        if opened is None or not (naive(start) <= opened <= naive(end)):
            continue
        net = r.net_pnl_sol or 0.0
        out.append(TradeRecord(strategy=strategy, mint=r.mint,
                                entry_time=r.opened_at, exit_time=r.closed_at,
                                entry_price=r.entry_price or 0.0,
                                exit_price=r.exit_price,
                                gross_proceeds_sol=net, net_proceeds_sol=net,
                                status=r.status or "OPEN",
                                unsellable=(r.status == "UNSELLABLE")))
    return out


def filter_effectiveness(session, start=None, end=None):
    """Descriptive grouping of journal outcomes by filter name.

    For each filter, reports (from OUR journal data only): times it
    passed on trades that won / lost, and times it failed on rejections
    that later rose / fell. No causal interpretation is attached.
    """
    stats = defaultdict(lambda: {"passed_win": 0, "passed_loss": 0,
                                 "failed_rose": 0, "failed_fell": 0})
    for row in session.query(TradeJournal).all():
        when = naive(row.journaled_at)
        if start and when and when < naive(start):
            continue
        if end and when and when > naive(end):
            continue
        ctx = _parse(row.entry_context)
        outcome = _parse(row.outcome_notes)
        if ctx.get("decision") == "REJECT":
            ret = outcome.get("return_pct_after_rejection")
            for f in ctx.get("filters_failed") or []:
                stats[f]["failed_rose" if (ret or 0) > 0 else "failed_fell"] += 1
        elif row.net_realized_simulated_sol is not None:
            won = row.net_realized_simulated_sol > 0
            for f in ctx.get("filters_passed") or []:
                stats[f]["passed_win" if won else "passed_loss"] += 1
    return dict(stats)


def calibration_summary(session, start=None, end=None):
    """Decision-confidence vs realised outcome, bucketed. Descriptive:
    compares the average confidence recorded on decisions whose tokens
    were traded against whether those trades won. Small samples are
    reported with their n and no conclusion is drawn from them."""
    decisions = session.query(StrategyDecision).all()
    trades = {(t.strategy, t.mint): t for t in session.query(PaperTrade).all()}
    buckets = defaultdict(lambda: {"n": 0, "wins": 0, "conf_sum": 0.0})
    for d in decisions:
        if d.decision != "BUY":
            continue
        t = trades.get((d.strategy, d.mint))
        if t is None or t.net_pnl_sol is None:
            continue
        b = buckets[d.strategy]
        b["n"] += 1
        b["wins"] += 1 if t.net_pnl_sol > 0 else 0
        b["conf_sum"] += d.confidence or 0.0
    return {sid: {"decisions_matched": b["n"],
                  "avg_confidence": (b["conf_sum"] / b["n"]) if b["n"] else None,
                  "realised_win_rate_pct": (b["wins"] / b["n"] * 100.0) if b["n"] else None,
                  "n": b["n"]}
            for sid, b in sorted(buckets.items())}


def generate_weekly_review(session, week_start: date, strategies: list[str],
                           out_dir=None, sol_price_usd: float | None = None) -> pathlib.Path:
    out_dir = pathlib.Path(out_dir) if out_dir else DEFAULT_EXPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    start = datetime.combine(week_start, time.min, tzinfo=timezone.utc)
    end = start + timedelta(days=7)

    bundles = {}
    for sid in strategies:
        trades = _week_trades(session, sid, start, end)
        bundle = compute_metrics(trades, sol_price_usd=sol_price_usd)
        # compute_metrics infers the strategy name from trades; fix the
        # label for zero-trade strategies so rows stay independent.
        bundle.strategy = sid
        if not trades:
            bundle.after_costs.strategy = sid
            bundle.before_costs.strategy = sid
        bundles[sid] = bundle
    rows = build_comparison(bundles)

    lines = [f"# Weekly Review — week of {week_start.isoformat()} — SIMULATED (paper trading only)",
             "",
             "All P&L in this review is SIMULATED. No real funds were used or earned.",
             "",
             "## Strategy comparison (independent per-strategy rows, never blended)",
             "",
             "Win rate is computed over CLOSED trades only (its n is the closed "
             "count); open trades are reported in their own column and never "
             "counted as losses.",
             "",
             comparison_to_markdown(rows),
             "",
             "## Filter effectiveness (descriptive only — no causal claims)",
             "",
             "The counts below describe OUR recorded journal data only: how often a "
             "filter appeared on winning/losing trades and on rejections that later "
             "rose/fell. They are correlations in a simulated sample, not evidence "
             "that a filter causes an outcome.",
             ""]
    eff = filter_effectiveness(session, start, end)
    if eff:
        lines.append("| Filter | Passed & won | Passed & lost | Failed & token rose | Failed & token fell |")
        lines.append("|---|---|---|---|---|")
        for name in sorted(eff):
            s = eff[name]
            lines.append(f"| {name} | {s['passed_win']} | {s['passed_loss']} | "
                         f"{s['failed_rose']} | {s['failed_fell']} |")
    else:
        lines.append("No journal filter data recorded this week.")
    lines += ["", "## False positives (SIMULATED trades that passed filters and lost)", ""]
    fps = []
    for row in session.query(TradeJournal).all():
        ctx = _parse(row.entry_context)
        if ctx.get("decision") == "REJECT":
            continue
        if row.net_realized_simulated_sol is not None and row.net_realized_simulated_sol < 0:
            fps.append(row)
    if fps:
        for row in fps:
            lines.append(f"- {row.strategy} / {row.mint}: net SIMULATED "
                         f"{row.net_realized_simulated_sol:+.4f} SOL")
    else:
        lines.append("No false positives recorded this week.")
    lines += ["", "## Missed opportunities (rejected tokens that later performed)", ""]
    missed = missed_opportunities(session, min_return_pct=50.0)
    if missed:
        for mitem in missed:
            lines.append(f"- {mitem['strategy']} / {mitem['mint']}: "
                         f"+{mitem['return_pct_after_rejection']:.1f}% after rejection "
                         f"(reason: {mitem['reason']})")
    else:
        lines.append("No missed opportunities recorded (no rejected token later "
                     "rose >= 50% in the journal data).")
    lines += ["", "## Calibration summary (descriptive)", ""]
    cal = calibration_summary(session, start, end)
    if cal:
        for sid, c in cal.items():
            lines.append(f"- {sid}: avg decision confidence "
                         f"{c['avg_confidence'] if c['avg_confidence'] is not None else 'n/a'} "
                         f"vs realised win rate "
                         f"{c['realised_win_rate_pct'] if c['realised_win_rate_pct'] is not None else 'n/a'}% "
                         f"(n={c['n']})")
    else:
        lines.append("No matched decision/trade pairs available for calibration yet (n=0).")
    lines += ["", "---",
              "SIMULATED RESULTS ONLY — paper trading research. Not real profits.", ""]
    path = out_dir / f"weekly-{week_start.isoformat()}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
