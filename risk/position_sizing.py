"""Position sizing (Parts 11/12/19).

size = min(
    max_position_size_sol            (hard cap from risk_limits.yaml),
    exit_liquidity_fraction x estimated full-exit liquidity in SOL
        — never take a position whose own exit would eat the pool/curve;
        the fraction is of ESTIMATED EXIT liquidity (what the simulator
        says the available depth pays out), not of a displayed price,
    bankroll_fraction x strategy bankroll
        — with the defaults (0.05 x 10 SOL) this equals the 0.5 SOL cap,
        and it shrinks automatically as the bankroll shrinks.
)
All parameters are EXPERIMENTAL paper settings.
"""
from __future__ import annotations

DEFAULT_MAX_POSITION_SOL = 0.5
DEFAULT_EXIT_LIQUIDITY_FRACTION = 0.10
DEFAULT_BANKROLL_FRACTION = 0.05


def position_size(estimated_exit_liquidity_sol: float, bankroll_sol: float,
                  max_position_sol: float = DEFAULT_MAX_POSITION_SOL,
                  exit_liquidity_fraction: float = DEFAULT_EXIT_LIQUIDITY_FRACTION,
                  bankroll_fraction: float = DEFAULT_BANKROLL_FRACTION) -> float:
    """SOL size for a new paper position; 0.0 means do not enter."""
    if estimated_exit_liquidity_sol <= 0 or bankroll_sol <= 0:
        return 0.0
    size = min(max_position_sol,
               exit_liquidity_fraction * estimated_exit_liquidity_sol,
               bankroll_fraction * bankroll_sol)
    return max(size, 0.0)
