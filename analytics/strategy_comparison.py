"""Strategy comparison table (Parts 14/16/17 page 7).

One INDEPENDENT row per strategy, built from that strategy's own
after-costs metrics. Rows are never blended, summed or averaged across
strategies — one strategy's profit must never conceal another's losses.
The same structure feeds the daily report, the weekly review and
(later) the dashboard.
"""
from __future__ import annotations

from dataclasses import dataclass

from backtesting.performance_metrics import MetricsBundle


@dataclass
class StrategyRow:
    strategy: str
    trades: int
    net_pnl_sol: float
    win_rate: str            # Percentage str — always carries (n=...); n = closed trades only
    net_expectancy_sol: float | None
    profit_factor: float | None
    max_drawdown_sol: float
    avg_trade_sol: float | None
    unsellable_rate: str     # Percentage str — always carries (n=...)
    sample_size: int
    status: str | None = None
    open_trades: int = 0     # still-open trades, reported separately (never counted as losses)
    closed_trades: int = 0

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def build_comparison(metrics_by_strategy: dict[str, MetricsBundle],
                     statuses: dict[str, str] | None = None) -> list[StrategyRow]:
    """Independent per-strategy rows, sorted by strategy id for stable,
    reproducible rendering."""
    rows = []
    for sid in sorted(metrics_by_strategy):
        m = metrics_by_strategy[sid].after_costs
        rows.append(StrategyRow(
            strategy=sid,
            trades=m.trades,
            net_pnl_sol=m.net_profit_sol,
            win_rate=str(m.win_rate),
            net_expectancy_sol=m.net_expectancy_sol,
            profit_factor=m.profit_factor,
            max_drawdown_sol=m.max_drawdown_sol,
            avg_trade_sol=m.net_expectancy_sol,
            unsellable_rate=str(m.unsellable_rate),
            sample_size=m.trades,
            status=(statuses or {}).get(sid),
            open_trades=m.open_trades,
            closed_trades=m.closed_trades,
        ))
    return rows


def comparison_to_markdown(rows: list[StrategyRow]) -> str:
    header = ("| Strategy | Status | Trades (n) | Closed trades | Open trades | "
              "Net SIMULATED P&L (SOL) | "
              "Win rate | Expectancy (SOL) | Profit factor | Max drawdown (SOL) | "
              "Unsellable rate |")
    sep = "|---|---|---|---|---|---|---|---|---|---|---|"
    lines = [header, sep]
    for r in rows:
        pf = f"{r.profit_factor:.2f}" if r.profit_factor not in (None, float("inf")) else "n/a"
        exp = f"{r.net_expectancy_sol:+.4f}" if r.net_expectancy_sol is not None else "n/a"
        lines.append(
            f"| {r.strategy} | {r.status or '—'} | {r.trades} | "
            f"{r.closed_trades} | {r.open_trades} | "
            f"{r.net_pnl_sol:+.4f} | {r.win_rate} | {exp} | {pf} | "
            f"{r.max_drawdown_sol:.4f} | {r.unsellable_rate} |")
    if not rows:
        lines.append("| (no strategies) | — | 0 | 0 | 0 | +0.0000 | n/a (n=0) | n/a | n/a | 0.0000 | n/a (n=0) |")
    return "\n".join(lines)
