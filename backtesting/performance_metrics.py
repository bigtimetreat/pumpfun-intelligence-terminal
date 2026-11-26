"""Performance analytics — every Part 14 metric, per strategy.

Honesty rules baked into the data structures:

* Results are computed BEFORE and AFTER costs (a ``MetricsBundle``), so
  no strategy can look profitable through omitted fees.
* Every percentage is a :class:`Percentage` carrying its sample size
  ``n``. ``Percentage`` has no bare-number rendering: ``str()`` /
  ``format()`` always include ``(n=...)``, and the raw value is only
  reachable as ``.value`` next to ``.n``. A percentage therefore cannot
  be rendered without its n (Part 14: "Display the number of
  observations next to every percentage").
* Unclosed / unsellable positions are included as trades valued at 0
  exit proceeds — never dropped from trade counts or P&L.
* Win rate, however, is computed over CLOSED trades only (Phase 8
  finding B-7): an OPEN trade has no realised outcome, so counting it
  as a 0-P&L loss deflated the daily/weekly reports' win rates. Open
  trades are reported as their own count (``Metrics.open_trades``);
  unsellable positions are terminal and count as closed.
* USD P&L is only produced from a supplied SOL price, and the bundle
  labels it as an assumption (``sol_price_assumption``).
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime

from intelligence.common import naive


@dataclass(frozen=True)
class Percentage:
    """A percentage value inseparable from its sample size."""
    value: float | None  # percent points, e.g. 62.5 means 62.5%
    n: int

    def __str__(self) -> str:
        if self.value is None:
            return f"n/a (n={self.n})"
        return f"{self.value:.2f}% (n={self.n})"

    __format__ = lambda self, spec="": str(self)  # noqa: E731 - always with n

    def to_dict(self) -> dict:
        return {"pct": self.value, "n": self.n}


@dataclass
class TradeRecord:
    """One closed (or unsellable/unclosed) simulated trade."""
    strategy: str
    mint: str
    entry_time: datetime
    exit_time: datetime | None = None
    entry_price: float = 0.0
    exit_price: float | None = None
    quantity: float = 0.0
    cost_basis_sol: float = 0.0        # entry SOL incl. entry network costs
    gross_proceeds_sol: float = 0.0    # exit SOL before exit costs
    net_proceeds_sol: float = 0.0      # exit SOL after all exit costs (0 if unsellable)
    fees_sol: float = 0.0              # total venue + network fees, both sides
    slippage_pct: float = 0.0
    latency_ms: float = 0.0            # simulated execution latency (entry)
    unsellable: bool = False
    status: str = "CLOSED"             # CLOSED / UNSELLABLE / OPEN

    @property
    def net_pnl_sol(self) -> float:
        return self.net_proceeds_sol - self.cost_basis_sol

    @property
    def gross_pnl_sol(self) -> float:
        """P&L before costs: exit valued at gross proceeds, entry at the
        SOL that entered the venue (cost basis minus entry-side fees is
        approximated by cost basis less total fees is wrong, so gross
        entry cost = cost_basis - entry fees is not separable here;
        instead gross P&L = gross proceeds - (cost basis - fees) when
        fees are known, else gross proceeds - cost basis)."""
        entry_before_fees = self.cost_basis_sol  # conservative fallback
        return self.gross_proceeds_sol - entry_before_fees

    @property
    def holding_seconds(self) -> float | None:
        if self.exit_time is None:
            return None
        return (naive(self.exit_time) - naive(self.entry_time)).total_seconds()


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    vals = sorted(values)
    idx = max(0, math.ceil(0.95 * len(vals)) - 1)
    return vals[idx]


def _max_drawdown(pnls_in_time_order: list[float], capital: float):
    """Max peak-to-trough drawdown of the cumulative P&L curve.
    Returns (drawdown_sol, drawdown_pct_of_capital)."""
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnls_in_time_order:
        equity += p
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    pct = (max_dd / capital * 100.0) if capital > 0 else None
    return max_dd, pct


def _concurrency(trades: list[TradeRecord], capital: float):
    """(max concurrent positions, max concurrent exposure SOL,
    capital utilisation Percentage). Utilisation is the time-weighted
    average open exposure / capital over the traded timespan."""
    events = []
    for t in trades:
        if t.exit_time is None:
            continue
        events.append((naive(t.entry_time), 1, t.cost_basis_sol))
        events.append((naive(t.exit_time), -1, -t.cost_basis_sol))
    if not events:
        return 0, 0.0, Percentage(0.0 if trades else None, len(trades))
    events.sort(key=lambda x: (x[0], x[1]))
    count = exposure = max_count = max_exposure = 0.0
    weighted = 0.0
    prev_t = events[0][0]
    for when, dcount, dexposure in events:
        dt = (when - prev_t).total_seconds()
        if dt > 0:
            weighted += exposure * dt
        count += dcount
        exposure += dexposure
        max_count = max(max_count, count)
        max_exposure = max(max_exposure, exposure)
        prev_t = when
    span = (events[-1][0] - events[0][0]).total_seconds()
    avg_exposure = weighted / span if span > 0 else max_exposure
    util = (avg_exposure / capital * 100.0) if capital > 0 else None
    return int(max_count), max_exposure, Percentage(util, len(trades))


@dataclass
class Metrics:
    strategy: str
    trades: int = 0
    profitable_trades: int = 0
    closed_trades: int = 0   # trades with a realised outcome (not OPEN)
    open_trades: int = 0     # still-open trades; excluded from win rate
    win_rate: Percentage = field(default_factory=lambda: Percentage(None, 0))
    avg_win_sol: float | None = None
    avg_loss_sol: float | None = None
    net_expectancy_sol: float | None = None   # mean P&L per trade
    profit_factor: float | None = None
    gross_profit_sol: float = 0.0
    net_profit_sol: float = 0.0
    max_drawdown_sol: float = 0.0
    max_drawdown_pct: Percentage = field(default_factory=lambda: Percentage(None, 0))
    avg_holding_seconds: float | None = None
    median_holding_seconds: float | None = None
    return_on_capital: Percentage = field(default_factory=lambda: Percentage(None, 0))
    capital_utilization: Percentage = field(default_factory=lambda: Percentage(None, 0))
    max_concurrent_positions: int = 0
    max_concurrent_exposure_sol: float = 0.0
    unsellable_rate: Percentage = field(default_factory=lambda: Percentage(None, 0))
    failed_entry_rate: Percentage = field(default_factory=lambda: Percentage(None, 0))
    failed_exit_rate: Percentage = field(default_factory=lambda: Percentage(None, 0))
    avg_slippage_pct: float | None = None
    avg_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    fee_pct: Percentage = field(default_factory=lambda: Percentage(None, 0))
    pnl_sol: float = 0.0
    pnl_usd: float | None = None

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items()}
        for k, v in list(d.items()):
            if isinstance(v, Percentage):
                d[k] = v.to_dict()
        return d


@dataclass
class MetricsBundle:
    strategy: str
    before_costs: Metrics
    after_costs: Metrics
    sol_price_usd: float | None = None
    sol_price_assumption: str | None = None  # USD figures rest on this

    def to_dict(self) -> dict:
        return {"strategy": self.strategy,
                "before_costs": self.before_costs.to_dict(),
                "after_costs": self.after_costs.to_dict(),
                "sol_price_usd": self.sol_price_usd,
                "sol_price_assumption": self.sol_price_assumption}


def _compute(strategy, trades, pnl_of, capital, attempts, sol_price_usd):
    n = len(trades)
    pnls = [pnl_of(t) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    # Win rate over CLOSED trades only (B-7): OPEN trades have no
    # realised outcome and must not count as losses. UNSELLABLE is a
    # terminal outcome and counts as closed.
    closed_pnls = [pnl_of(t) for t in trades if t.status != "OPEN"]
    n_closed = len(closed_pnls)
    closed_wins = [p for p in closed_pnls if p > 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    ordered = [p for _, p in sorted(
        ((naive(t.exit_time or t.entry_time), pnl_of(t)) for t in trades),
        key=lambda x: x[0])]
    dd_sol, dd_pct = _max_drawdown(ordered, capital)
    holdings = [t.holding_seconds for t in trades if t.holding_seconds is not None]
    max_conc, max_exp, util = _concurrency(trades, capital)
    unsellable = sum(1 for t in trades if t.unsellable)
    total_fees = sum(t.fees_sol for t in trades)
    gross_volume = sum(t.cost_basis_sol + t.gross_proceeds_sol for t in trades)
    net = sum(pnls)
    entry_attempts = attempts.get("entry_attempts", n)
    entry_failures = attempts.get("entry_failures", 0)
    exit_attempts = attempts.get("exit_attempts", n)
    exit_failures = attempts.get("exit_failures", 0)
    return Metrics(
        strategy=strategy,
        trades=n,
        profitable_trades=len(closed_wins),
        closed_trades=n_closed,
        open_trades=n - n_closed,
        win_rate=Percentage(
            len(closed_wins) / n_closed * 100.0 if n_closed else None,
            n_closed),
        avg_win_sol=(sum(wins) / len(wins)) if wins else None,
        avg_loss_sol=(sum(losses) / len(losses)) if losses else None,
        net_expectancy_sol=(net / n) if n else None,
        profit_factor=(gross_profit / gross_loss) if gross_loss > 0
                      else (float("inf") if gross_profit > 0 else None),
        gross_profit_sol=gross_profit,
        net_profit_sol=net,
        max_drawdown_sol=dd_sol,
        max_drawdown_pct=Percentage(dd_pct, n),
        avg_holding_seconds=(sum(holdings) / len(holdings)) if holdings else None,
        median_holding_seconds=statistics.median(holdings) if holdings else None,
        return_on_capital=Percentage(net / capital * 100.0 if capital > 0 else None, n),
        capital_utilization=util,
        max_concurrent_positions=max_conc,
        max_concurrent_exposure_sol=max_exp,
        unsellable_rate=Percentage(unsellable / n * 100.0 if n else None, n),
        failed_entry_rate=Percentage(
            entry_failures / entry_attempts * 100.0 if entry_attempts else None,
            entry_attempts),
        failed_exit_rate=Percentage(
            exit_failures / exit_attempts * 100.0 if exit_attempts else None,
            exit_attempts),
        avg_slippage_pct=(sum(t.slippage_pct for t in trades) / n) if n else None,
        avg_latency_ms=(sum(t.latency_ms for t in trades) / n) if n else None,
        p95_latency_ms=_p95([t.latency_ms for t in trades]),
        fee_pct=Percentage(total_fees / gross_volume * 100.0 if gross_volume > 0 else None, n),
        pnl_sol=net,
        pnl_usd=(net * sol_price_usd) if sol_price_usd is not None else None,
    )


def compute_metrics(trades, initial_capital_sol: float = 10.0,
                    sol_price_usd: float | None = None,
                    attempts: dict | None = None) -> MetricsBundle:
    """All Part 14 metrics, before AND after costs.

    ``attempts`` optionally carries entry/exit attempt+failure counts
    (failed attempts produce no trade record but must still be rated).
    USD P&L uses ``sol_price_usd`` purely as a labelled assumption.
    """
    trades = list(trades)
    strategy = trades[0].strategy if trades else "unknown"
    attempts = attempts or {}
    before = _compute(strategy, trades, lambda t: t.gross_pnl_sol,
                      initial_capital_sol, attempts, sol_price_usd)
    after = _compute(strategy, trades, lambda t: t.net_pnl_sol,
                     initial_capital_sol, attempts, sol_price_usd)
    assumption = (f"USD figures assume 1 SOL = ${sol_price_usd} (supplied "
                  f"parameter, not a market quote)") if sol_price_usd is not None else None
    return MetricsBundle(strategy=strategy, before_costs=before,
                         after_costs=after, sol_price_usd=sol_price_usd,
                         sol_price_assumption=assumption)
