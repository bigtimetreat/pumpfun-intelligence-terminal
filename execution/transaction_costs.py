"""Transaction-cost model for simulated trades (Part 12).

All network-cost figures below are SIMULATED parameters (config constants),
not measurements: a paper fill never submits anything, so priority fees and
tips are modelled charges used to keep paper results honest about the
round-trip cost hurdle. Venue fees are the verified rates from the research
report (pump.fun docs, read 2026-11-24): bonding curve 1.25% per side
(0.30% creator + 0.95% protocol); PumpSwap canonical tiers in
pumpswap_simulator. The app platform fee does NOT apply — this is a
direct-program simulation.
"""
from __future__ import annotations

from dataclasses import dataclass

CURVE_FEE_RATE = 0.0125          # 1.25% per side on the bonding curve
CURVE_CREATOR_FEE_RATE = 0.0030  # of which creator
CURVE_PROTOCOL_FEE_RATE = 0.0095  # of which protocol

# SIMULATED network-cost constants (labelled simulated; tune in config).
SIMULATED_PRIORITY_FEE_SOL = 0.0005
SIMULATED_TIP_SOL = 0.0010
SIMULATED_BASE_FEE_SOL = 0.000005


@dataclass
class CostBreakdown:
    venue_fee_sol: float
    priority_fee_sol: float      # simulated
    tip_sol: float               # simulated
    base_fee_sol: float          # simulated
    total_cost_sol: float
    total_cost_pct: float        # of the trade's gross SOL value


def cost_breakdown(gross_sol: float, venue_fee_rate: float,
                    priority_fee_sol: float = SIMULATED_PRIORITY_FEE_SOL,
                    tip_sol: float = SIMULATED_TIP_SOL,
                    base_fee_sol: float = SIMULATED_BASE_FEE_SOL) -> CostBreakdown:
    """Full per-trade cost breakdown. Venue fee is charged on gross SOL."""
    venue = gross_sol * venue_fee_rate
    total = venue + priority_fee_sol + tip_sol + base_fee_sol
    pct = (total / gross_sol * 100.0) if gross_sol > 0 else 0.0
    return CostBreakdown(venue_fee_sol=venue, priority_fee_sol=priority_fee_sol,
                         tip_sol=tip_sol, base_fee_sol=base_fee_sol,
                         total_cost_sol=total, total_cost_pct=pct)


def network_costs(priority_fee_sol: float = SIMULATED_PRIORITY_FEE_SOL,
                  tip_sol: float = SIMULATED_TIP_SOL,
                  base_fee_sol: float = SIMULATED_BASE_FEE_SOL) -> float:
    """Simulated per-attempt network cost (charged even on failed fills)."""
    return priority_fee_sol + tip_sol + base_fee_sol
