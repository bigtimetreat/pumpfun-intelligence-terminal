"""Pump.fun bonding-curve simulator — exact constant-product math (Part 12).

VERIFIED constants (research report, pump.fun docs / on-chain reads,
2026-11-24): virtual AMM ``k = virtual_sol x virtual_tokens``; launch state
30 virtual SOL / 1,073,000,000 virtual tokens / 793,100,000 real tokens for
sale / 1,000,000,000 total supply; start price 30/1.073e9 = 2.8e-8 SOL;
graduation when all real tokens are sold, which requires ~85.005 SOL of net
buying (virtual SOL ~= 115.005, market cap ~= 411 SOL); migration fee
0.015 SOL deducted at graduation; curve fee 1.25% per side.

FEE CONVENTION (implemented consistently everywhere in this package):
* BUY — the 1.25% fee is taken from the SOL INPUT. Only the net SOL
  (input x 0.9875) enters the virtual SOL reserve and moves the curve.
  The buyer's average price is gross SOL spent / tokens received, so the
  fee is fully reflected in the execution price.
* SELL — symmetric on the output side: the curve first computes the gross
  SOL out for the tokens in (reserves move by the gross amounts), then the
  1.25% fee is deducted from the SOL the seller receives.
The app platform fee does NOT apply (direct-program simulation).
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .price_impact import average_price, price_impact_pct, spot_price
from .transaction_costs import CURVE_FEE_RATE

# Verified launch state.
LAUNCH_VIRTUAL_SOL = 30.0
LAUNCH_VIRTUAL_TOKENS = 1_073_000_000.0
LAUNCH_REAL_TOKENS = 793_100_000.0
TOTAL_SUPPLY = 1_000_000_000.0
GRADUATION_NET_SOL = 85.005
GRADUATION_VIRTUAL_SOL = LAUNCH_VIRTUAL_SOL + GRADUATION_NET_SOL  # 115.005
MIGRATION_FEE_SOL = 0.015


@dataclass
class CurveState:
    virtual_sol: float = LAUNCH_VIRTUAL_SOL
    virtual_tokens: float = LAUNCH_VIRTUAL_TOKENS
    real_tokens_remaining: float = LAUNCH_REAL_TOKENS
    venue: str = "curve"

    def copy(self) -> "CurveState":
        return replace(self)

    @property
    def k(self) -> float:
        return self.virtual_sol * self.virtual_tokens

    @property
    def spot_price(self) -> float:
        return spot_price(self.virtual_sol, self.virtual_tokens)

    @property
    def market_cap_sol(self) -> float:
        return self.spot_price * TOTAL_SUPPLY

    @property
    def net_sol_bought(self) -> float:
        """Net SOL added to the curve since launch (fee-net reserve delta)."""
        return self.virtual_sol - LAUNCH_VIRTUAL_SOL

    @property
    def graduated(self) -> bool:
        return self.real_tokens_remaining <= 0 or self.net_sol_bought >= GRADUATION_NET_SOL - 1e-9


def launch_state() -> CurveState:
    return CurveState()


@dataclass
class SwapResult:
    tokens_out: float = 0.0        # buy: tokens received; sell: 0
    sol_out: float = 0.0           # sell: net SOL received; buy: 0
    sol_in_used: float = 0.0       # buy: gross SOL actually spent
    fee_sol: float = 0.0
    avg_price: float = 0.0
    price_impact_pct: float = 0.0
    partial: bool = False
    new_state: CurveState | None = None


def simulate_buy(state: CurveState, sol_in: float) -> SwapResult:
    """Buy with ``sol_in`` gross SOL. Fee comes off the input (see header)."""
    if sol_in <= 0 or state.real_tokens_remaining <= 0:
        return SwapResult(new_state=state.copy())
    spot = state.spot_price
    fee = sol_in * CURVE_FEE_RATE
    net = sol_in - fee
    new_vsol = state.virtual_sol + net
    tokens_out = state.virtual_tokens - state.k / new_vsol
    sol_used = sol_in
    partial = False
    if tokens_out > state.real_tokens_remaining:
        # Partial fill: only the real tokens left can be sold by the curve.
        tokens_out = state.real_tokens_remaining
        net_needed = state.k / (state.virtual_tokens - tokens_out) - state.virtual_sol
        sol_used = net_needed / (1.0 - CURVE_FEE_RATE)
        fee = sol_used * CURVE_FEE_RATE
        net = sol_used - fee
        new_vsol = state.virtual_sol + net
        partial = True
    new_state = CurveState(virtual_sol=new_vsol,
                           virtual_tokens=state.virtual_tokens - tokens_out,
                           real_tokens_remaining=state.real_tokens_remaining - tokens_out)
    avg = average_price(sol_used, tokens_out)
    return SwapResult(tokens_out=tokens_out, sol_in_used=sol_used, fee_sol=fee,
                      avg_price=avg, price_impact_pct=price_impact_pct(spot, avg, "BUY"),
                      partial=partial, new_state=new_state)


def simulate_sell(state: CurveState, tokens_in: float) -> SwapResult:
    """Sell ``tokens_in``. Gross SOL leaves the curve; fee off the output."""
    if tokens_in <= 0:
        return SwapResult(new_state=state.copy())
    spot = state.spot_price
    new_vtokens = state.virtual_tokens + tokens_in
    gross_out = state.virtual_sol - state.k / new_vtokens
    gross_out = max(gross_out, 0.0)
    fee = gross_out * CURVE_FEE_RATE
    net_out = gross_out - fee
    new_state = CurveState(virtual_sol=state.virtual_sol - gross_out,
                           virtual_tokens=new_vtokens,
                           real_tokens_remaining=state.real_tokens_remaining + tokens_in)
    avg = average_price(net_out, tokens_in)
    return SwapResult(sol_out=net_out, fee_sol=fee, avg_price=avg,
                      price_impact_pct=price_impact_pct(spot, avg, "SELL"),
                      new_state=new_state)


def sol_out_for_tokens(state: CurveState, tokens_in: float) -> float:
    """Net SOL receivable for selling ``tokens_in`` right now (no mutation)."""
    return simulate_sell(state, tokens_in).sol_out


def tokens_out_for_sol(state: CurveState, sol_in: float) -> float:
    return simulate_buy(state, sol_in).tokens_out
