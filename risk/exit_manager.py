"""Exit manager — Part 11. Runs independently of any analyst logic.

Variants (all thresholds EXPERIMENTAL baselines from the spec):
* "benchmark": fixed take-profit / fixed stop-loss only.
* "creator_baseline": stop -25%; at 2x sell 50%; after 2x a 40% trailing
  stop from the peak; time exit after 3h if appreciation < +5%; the 30%
  emergency account-loss halt lives in portfolio_limits/emergency_controls.
Signal-driven exits (both variants): developer-selling, insider-selling and
liquidity-deterioration signals from stored data force a full exit.

A stop is NOT a guaranteed price: evaluate() only decides; execute_exit()
routes the sell through the paper fill engine, which re-prices at the
landing-time state — gaps and slippage are realised, not assumed away.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from execution.fill_engine import Order
from intelligence.common import naive

STOP_LOSS_PCT = -25.0            # EXPERIMENTAL baseline
TAKE_PROFIT_PCT = 100.0          # benchmark fixed TP: +100% (2x)
TWO_X_MULTIPLE = 2.0
TWO_X_SELL_FRACTION = 0.50
TRAILING_STOP_PCT = 40.0
TIME_EXIT_HOURS = 3.0
TIME_EXIT_MIN_GAIN_PCT = 5.0


@dataclass
class ExitDecision:
    action: str  # NONE / SELL_PARTIAL / SELL_ALL
    fraction: float = 0.0
    rule: str = ""
    reason: str = ""


class ExitManager:
    def __init__(self, variant: str = "creator_baseline",
                 stop_loss_pct: float = STOP_LOSS_PCT,
                 take_profit_pct: float = TAKE_PROFIT_PCT,
                 trailing_stop_pct: float = TRAILING_STOP_PCT,
                 time_exit_hours: float = TIME_EXIT_HOURS):
        if variant not in ("benchmark", "creator_baseline"):
            raise ValueError(f"unknown exit variant {variant!r}")
        self.variant = variant
        self.stop_loss_pct = stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.trailing_stop_pct = trailing_stop_pct
        self.time_exit_hours = time_exit_hours

    def evaluate(self, position, current_price: float, now: datetime,
                 signals: dict | None = None) -> ExitDecision:
        signals = signals or {}
        entry = position.entry_price
        if entry <= 0 or current_price is None:
            return ExitDecision("NONE", reason="no usable price")
        pnl_pct = (current_price / entry - 1.0) * 100.0
        position.peak_price = max(getattr(position, "peak_price", 0.0) or 0.0, current_price)

        # Signal-driven exits first — they override price rules.
        if signals.get("dev_selling"):
            return ExitDecision("SELL_ALL", 1.0, "dev_selling_exit",
                                "developer selling detected in stored data")
        if signals.get("insider_selling"):
            return ExitDecision("SELL_ALL", 1.0, "insider_selling_exit",
                                "insider/related-wallet selling detected in stored data")
        if signals.get("liquidity_deterioration"):
            return ExitDecision("SELL_ALL", 1.0, "liquidity_deterioration_exit",
                                "liquidity deteriorating in stored data")

        if pnl_pct <= self.stop_loss_pct:
            return ExitDecision("SELL_ALL", 1.0, "stop_loss",
                                f"price {pnl_pct:.1f}% <= stop {self.stop_loss_pct}% (EXPERIMENTAL)")

        if self.variant == "benchmark":
            if pnl_pct >= self.take_profit_pct:
                return ExitDecision("SELL_ALL", 1.0, "fixed_take_profit",
                                    f"price +{pnl_pct:.1f}% >= fixed TP +{self.take_profit_pct}% (EXPERIMENTAL)")
            return ExitDecision("NONE", reason=f"holding at {pnl_pct:.1f}%")

        # creator_baseline variant
        multiple = current_price / entry
        if multiple >= TWO_X_MULTIPLE and not getattr(position, "sold_half_at_2x", False):
            position.sold_half_at_2x = True
            return ExitDecision("SELL_PARTIAL", TWO_X_SELL_FRACTION, "sell_half_at_2x",
                                "price reached 2x: sell 50% (EXPERIMENTAL baseline)")
        if getattr(position, "sold_half_at_2x", False) and position.peak_price > 0:
            drawdown = (1.0 - current_price / position.peak_price) * 100.0
            if drawdown >= self.trailing_stop_pct:
                return ExitDecision("SELL_ALL", 1.0, "trailing_stop_after_2x",
                                    f"down {drawdown:.1f}% from peak >= {self.trailing_stop_pct}% trailing stop (EXPERIMENTAL)")
        age = naive(now) - naive(position.opened_at)
        if age >= timedelta(hours=self.time_exit_hours) and pnl_pct < TIME_EXIT_MIN_GAIN_PCT:
            return ExitDecision("SELL_ALL", 1.0, "time_exit",
                                f"held {self.time_exit_hours}h with only {pnl_pct:.1f}% (< +{TIME_EXIT_MIN_GAIN_PCT}%) (EXPERIMENTAL)")
        return ExitDecision("NONE", reason=f"holding at {pnl_pct:.1f}%")

    def execute_exit(self, executor, position, decision: ExitDecision,
                     now: datetime, assumed_latency_ms: float = 900.0):
        """Route an exit decision through the fill engine (landing-time
        re-pricing; a failed sell leaves the position open)."""
        if decision.action == "NONE":
            return None
        qty = position.quantity * (decision.fraction if decision.action == "SELL_PARTIAL" else 1.0)
        order = Order(strategy=position.strategy, mint=position.mint, side="SELL",
                      token_quantity=qty, decision_time=now,
                      assumed_latency_ms=assumed_latency_ms)
        return executor.execute(order)
