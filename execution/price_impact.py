"""Shared price / price-impact helpers for both simulators (Part 12)."""
from __future__ import annotations


def spot_price(reserve_sol: float, reserve_tokens: float) -> float:
    """Spot price in SOL per token from constant-product reserves."""
    if reserve_tokens <= 0:
        return 0.0
    return reserve_sol / reserve_tokens


def average_price(total_sol: float, tokens: float) -> float:
    """Average execution price (SOL/token) for a filled quantity."""
    if tokens <= 0:
        return 0.0
    return total_sol / tokens


def price_impact_pct(spot: float, avg: float, side: str) -> float:
    """Signed price impact % of an execution vs the pre-trade spot price.

    Buys: positive means the buyer paid above spot. Sells: positive means
    the seller received below spot. Returns 0.0 when spot is unusable.
    """
    if spot <= 0 or avg <= 0:
        return 0.0
    if side.upper() == "BUY":
        return (avg / spot - 1.0) * 100.0
    return (1.0 - avg / spot) * 100.0
