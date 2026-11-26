"""Fill engine — honest simulated fills (Part 12, research report §6).

A fill is NEVER priced at decision time. The engine takes the market state
as of the decision, then re-prices the order against the state as of the
SIMULATED LANDING TIME (decision_time + assumed latency), applying any
intervening trades the state provider supplies for that window — that
difference is the queue-position cost, and skipping it is the classic
paper-trading lie. Submission is not success: only a simulated landing
against the landing-time state creates a fill.

State provider protocol (duck-typed):
* ``get_state(mint, at_time)`` -> CurveState | PoolState | None
* optional ``intervening_trades(mint, t0, t1)`` -> iterable of
  {"side": "BUY"|"SELL", "sol_amount": float, "token_amount": float}
  applied in order on top of the decision-time state.
* optional ``set_state(mint, state)`` — called with the post-fill state so
  later orders see the curve/pool as our own fill left it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import bonding_curve_simulator as curve
from . import pumpswap_simulator as pumpswap


@dataclass
class Order:
    strategy: str
    mint: str
    side: str  # BUY / SELL
    decision_time: datetime
    size_sol: float | None = None        # BUY: gross SOL to spend
    token_quantity: float | None = None  # SELL: tokens to sell
    assumed_latency_ms: float = 900.0
    client_order_id: str | None = None
    # Phase 7 (F-63): strategy variant that originated the order. The
    # executor keys positions/ledger/caps by (strategy, variant)
    # portfolio; None = the strategy's own (unvarianted) portfolio.
    variant: str | None = None

    @property
    def landing_time(self) -> datetime:
        return self.decision_time + timedelta(milliseconds=self.assumed_latency_ms)


@dataclass
class PricedFill:
    status: str  # FILLED / PARTIAL / FAILED
    reason: str = ""
    tokens: float = 0.0
    sol_used: float = 0.0      # buy: gross SOL spent; sell: gross SOL out of venue
    sol_received: float = 0.0  # sell: net SOL after venue fee
    venue_fee_sol: float = 0.0
    avg_price: float = 0.0
    price_impact_pct: float = 0.0
    slippage_pct: float = 0.0  # vs decision-time spot price
    decision_spot: float = 0.0
    landing_spot: float = 0.0
    new_state: object = None


def _apply_intervening(state, trades):
    """Apply other traders' trades to a copy of ``state``, in order."""
    s = state.copy()
    for t in trades or []:
        side = str(t.get("side", "")).upper()
        if isinstance(s, curve.CurveState):
            if side == "BUY":
                s = curve.simulate_buy(s, float(t.get("sol_amount") or 0.0)).new_state
            elif side == "SELL":
                s = curve.simulate_sell(s, float(t.get("token_amount") or 0.0)).new_state
        else:
            if side == "BUY":
                s = pumpswap.simulate_buy(s, float(t.get("sol_amount") or 0.0)).new_state
            elif side == "SELL":
                s = pumpswap.simulate_sell(s, float(t.get("token_amount") or 0.0)).new_state
    return s


def landing_state(provider, mint, decision_state, order: Order):
    """State as of landing: intervening trades applied if the provider
    supplies them, otherwise the provider's own state at landing time."""
    trades_fn = getattr(provider, "intervening_trades", None)
    if callable(trades_fn):
        trades = trades_fn(mint, order.decision_time, order.landing_time)
        if trades:
            return _apply_intervening(decision_state, trades)
    state = provider.get_state(mint, order.landing_time)
    return state if state is not None else decision_state


def price_fill(decision_state, land_state, order: Order) -> PricedFill:
    """Price ``order`` against the landing-time state. Pure function."""
    decision_spot = decision_state.spot_price
    landing_spot = land_state.spot_price
    is_curve = isinstance(land_state, curve.CurveState)
    if order.side.upper() == "BUY":
        res = (curve.simulate_buy(land_state, order.size_sol or 0.0) if is_curve
               else pumpswap.simulate_buy(land_state, order.size_sol or 0.0))
        if res.tokens_out <= 0:
            return PricedFill(status="FAILED", reason="insufficient_liquidity",
                              decision_spot=decision_spot, landing_spot=landing_spot,
                              new_state=land_state)
        slippage = (res.avg_price / decision_spot - 1.0) * 100.0 if decision_spot > 0 else 0.0
        return PricedFill(status="PARTIAL" if res.partial else "FILLED",
                          reason="partial_fill_capped_by_available_liquidity" if res.partial else "",
                          tokens=res.tokens_out, sol_used=res.sol_in_used,
                          venue_fee_sol=res.fee_sol, avg_price=res.avg_price,
                          price_impact_pct=res.price_impact_pct, slippage_pct=slippage,
                          decision_spot=decision_spot, landing_spot=landing_spot,
                          new_state=res.new_state)
    # SELL
    qty = order.token_quantity or 0.0
    res = (curve.simulate_sell(land_state, qty) if is_curve
           else pumpswap.simulate_sell(land_state, qty))
    if res.sol_out <= 0:
        return PricedFill(status="FAILED", reason="insufficient_liquidity",
                          decision_spot=decision_spot, landing_spot=landing_spot,
                          new_state=land_state)
    slippage = (1.0 - res.avg_price / decision_spot) * 100.0 if decision_spot > 0 else 0.0
    return PricedFill(status="FILLED", tokens=qty, sol_used=qty * (res.avg_price or 0.0) + res.fee_sol,
                      sol_received=res.sol_out, venue_fee_sol=res.fee_sol,
                      avg_price=res.avg_price, price_impact_pct=res.price_impact_pct,
                      slippage_pct=slippage, decision_spot=decision_spot,
                      landing_spot=landing_spot, new_state=res.new_state)


class StaticStateProvider:
    """In-memory provider for tests / offline replay. Holds one current
    state per mint; intervening trades are registered per mint and consumed
    (in time order) for the window they fall into."""

    def __init__(self):
        self._states = {}
        self._trades = {}  # mint -> list of (at_time, trade dict)

    def set_state(self, mint, state):
        self._states[mint] = state

    def get_state(self, mint, at_time=None):
        state = self._states.get(mint)
        return state.copy() if state is not None else None

    def add_intervening_trade(self, mint, at_time, trade):
        self._trades.setdefault(mint, []).append((at_time, trade))

    def intervening_trades(self, mint, t0, t1):
        out = [t for (at, t) in sorted(self._trades.get(mint, []), key=lambda x: x[0])
               if t0 < at <= t1]
        return out
