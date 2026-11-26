"""Daily performance report (Part 16) — Markdown into data/exports/.

Every figure is SIMULATED (paper trading only) and the report says so
in its title, in every strategy section header and in the footer.
Sections are rendered for EVERY strategy in scope — including
strategies with zero trades, which get an explicit "no trades" section
rather than being silently omitted.
"""
from __future__ import annotations

import pathlib
from datetime import date, datetime, time, timezone

from backend.database.schema import (
    PaperTrade, ProviderHealth, StrategyDecision, SystemHealth,
)
from backtesting.performance_metrics import TradeRecord, compute_metrics
from intelligence.common import naive

DEFAULT_EXPORT_DIR = pathlib.Path(__file__).resolve().parents[1] / "data" / "exports"


def _day_bounds(day: date):
    start = datetime.combine(day, time.min, tzinfo=timezone.utc)
    end = datetime.combine(day, time.max, tzinfo=timezone.utc)
    return start, end


def _trades_for_day(session, strategy, start, end):
    rows = (session.query(PaperTrade)
            .filter(PaperTrade.strategy == strategy).all())
    out = []
    for r in rows:
        opened = naive(r.opened_at)
        if opened is None or not (naive(start) <= opened <= naive(end)):
            continue
        net = r.net_pnl_sol or 0.0
        out.append(TradeRecord(
            strategy=strategy, mint=r.mint, entry_time=r.opened_at,
            exit_time=r.closed_at, entry_price=r.entry_price or 0.0,
            exit_price=r.exit_price, quantity=0.0,
            cost_basis_sol=0.0, gross_proceeds_sol=net, net_proceeds_sol=net,
            status=r.status or "OPEN",
            unsellable=(r.status == "UNSELLABLE")))
    return out


def generate_daily_report(session, report_date: date,
                          strategies: list[str],
                          out_dir=None,
                          sol_price_usd: float | None = None) -> pathlib.Path:
    """Write data/exports/daily-<date>.md and return its path."""
    out_dir = pathlib.Path(out_dir) if out_dir else DEFAULT_EXPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    start, end = _day_bounds(report_date)

    lines = [f"# Daily Report — {report_date.isoformat()} — SIMULATED (paper trading only)",
             "",
             "All P&L in this report is SIMULATED. No real funds were used or earned.",
             ""]
    total_trades = 0
    for sid in strategies:
        trades = _trades_for_day(session, sid, start, end)
        total_trades += len(trades)
        bundle = compute_metrics(trades, sol_price_usd=sol_price_usd) \
            if trades else compute_metrics([], sol_price_usd=sol_price_usd)
        m = bundle.after_costs
        rejected = (session.query(StrategyDecision)
                    .filter(StrategyDecision.strategy == sid,
                            StrategyDecision.decision == "REJECT").all())
        rejected_today = sum(1 for r in rejected
                             if naive(r.decided_at) is not None
                             and naive(start) <= naive(r.decided_at) <= naive(end))
        lines += [f"## Strategy: {sid} — SIMULATED results", ""]
        if not trades:
            lines += ["No trades today (SIMULATED). This strategy opened and "
                      "closed no paper positions on this date.", ""]
        lines += [
            f"- Trades (SIMULATED): {m.trades}",
            f"- Closed trades (SIMULATED): {m.closed_trades}",
            f"- Open trades (SIMULATED, excluded from win rate): {m.open_trades}",
            f"- Net SIMULATED P&L: {m.net_profit_sol:+.4f} SOL",
            f"- Win rate: {m.win_rate}",
            f"- Wins / losses: {m.profitable_trades} / {m.closed_trades - m.profitable_trades}",
            f"- Max drawdown (SIMULATED): {m.max_drawdown_sol:.4f} SOL — {m.max_drawdown_pct}",
            f"- Unsellable rate: {m.unsellable_rate}",
            f"- Tokens rejected today: {rejected_today}",
            "",
        ]
    lines += [f"Total SIMULATED trades today: {total_trades}", "",
              "## Provider health", ""]
    providers = session.query(ProviderHealth).all()
    if providers:
        latest = {}
        for p in providers:
            latest[p.provider] = p
        for name in sorted(latest):
            p = latest[name]
            lines.append(f"- {name}: {p.status} (last success: {p.last_success_at})")
    else:
        lines.append("- No provider health records available.")
    lines += ["", "## System status", ""]
    health = session.query(SystemHealth).all()
    if health:
        latest = {}
        for h in health:
            latest[h.component] = h
        for name in sorted(latest):
            h = latest[name]
            lines.append(f"- {name}: {h.status} (last heartbeat: {h.last_heartbeat})")
    else:
        lines.append("- No system health records available.")
    lines += ["", "---",
              "SIMULATED RESULTS ONLY — paper trading research. Not real profits.",
              ""]
    path = out_dir / f"daily-{report_date.isoformat()}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
