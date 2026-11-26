"""PumpSwap constant-product pool simulator for graduated tokens (Part 12).

Fee tiers: canonical-pool schedule from pump.fun/docs/fees as verified in
the research report (2026-11-24). The report's table gives the headline
anchors — 1.25% at 0-420 SOL market cap, 1.20% at 420-1,470 SOL, falling
monotonically across 25 tiers to 0.30% at >=98,240 SOL. Only those anchors
are verified here, so this module encodes exactly them: the last verified
tier is held until the next verified boundary (documented conservatism —
never invent intermediate tiers). Non-canonical pools: flat 0.30%.
Fee convention matches the curve simulator: fee off the SOL input on buys,
off the SOL output on sells.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .price_impact import average_price, price_impact_pct, spot_price

TOTAL_SUPPLY = 1_000_000_000.0

# (min_market_cap_sol, total_fee_rate) — verified anchors only, ascending.
CANONICAL_FEE_TIERS = [
    (0.0, 0.0125),        # 0.30% creator + 0.93% protocol + 0.02% LP
    (420.0, 0.0120),      # 0.95% creator + 0.05% protocol + 0.20% LP
    (98_240.0, 0.0030),   # 0.05% creator + 0.05% protocol + 0.20% LP
]
NON_CANONICAL_FEE_RATE = 0.0030


def fee_rate_for_market_cap(market_cap_sol: float, canonical: bool = True) -> float:
    """Total PumpSwap fee rate for a pool at the given market cap (SOL)."""
    if not canonical:
        return NON_CANONICAL_FEE_RATE
    rate = CANONICAL_FEE_TIERS[0][1]
    for boundary, tier_rate in CANONICAL_FEE_TIERS:
        if market_cap_sol >= boundary:
            rate = tier_rate
    return rate


@dataclass
class PoolState:
    sol_reserve: float
    token_reserve: float
    canonical: bool = True
    venue: str = "pumpswap"

    def copy(self) -> "PoolState":
        return replace(self)

    @property
    def spot_price(self) -> float:
        return spot_price(self.sol_reserve, self.token_reserve)

    @property
    def market_cap_sol(self) -> float:
        return self.spot_price * TOTAL_SUPPLY

    @property
    def fee_rate(self) -> float:
        return fee_rate_for_market_cap(self.market_cap_sol, self.canonical)


@dataclass
class PoolSwapResult:
    tokens_out: float = 0.0
    sol_out: float = 0.0
    sol_in_used: float = 0.0
    fee_sol: float = 0.0
    fee_rate: float = 0.0
    avg_price: float = 0.0
    price_impact_pct: float = 0.0
    partial: bool = False
    new_state: PoolState | None = None


def simulate_buy(state: PoolState, sol_in: float) -> PoolSwapResult:
    if sol_in <= 0 or state.token_reserve <= 0 or state.sol_reserve <= 0:
        return PoolSwapResult(fee_rate=state.fee_rate, new_state=state.copy())
    spot, rate = state.spot_price, state.fee_rate
    fee = sol_in * rate
    net = sol_in - fee
    k = state.sol_reserve * state.token_reserve
    tokens_out = state.token_reserve - k / (state.sol_reserve + net)
    new_state = PoolState(sol_reserve=state.sol_reserve + net,
                          token_reserve=state.token_reserve - tokens_out,
                          canonical=state.canonical)
    avg = average_price(sol_in, tokens_out)
    return PoolSwapResult(tokens_out=tokens_out, sol_in_used=sol_in, fee_sol=fee,
                          fee_rate=rate, avg_price=avg,
                          price_impact_pct=price_impact_pct(spot, avg, "BUY"),
                          new_state=new_state)


def simulate_sell(state: PoolState, tokens_in: float) -> PoolSwapResult:
    if tokens_in <= 0 or state.sol_reserve <= 0:
        return PoolSwapResult(fee_rate=state.fee_rate, new_state=state.copy())
    spot, rate = state.spot_price, state.fee_rate
    k = state.sol_reserve * state.token_reserve
    gross_out = max(state.sol_reserve - k / (state.token_reserve + tokens_in), 0.0)
    fee = gross_out * rate
    net_out = gross_out - fee
    new_state = PoolState(sol_reserve=state.sol_reserve - gross_out,
                          token_reserve=state.token_reserve + tokens_in,
                          canonical=state.canonical)
    avg = average_price(net_out, tokens_in)
    return PoolSwapResult(sol_out=net_out, fee_sol=fee, fee_rate=rate, avg_price=avg,
                          price_impact_pct=price_impact_pct(spot, avg, "SELL"),
                          new_state=new_state)


def sol_out_for_tokens(state: PoolState, tokens_in: float) -> float:
    return simulate_sell(state, tokens_in).sol_out
