"""Phase 7 (Worker A) — math & fee-layer verification tests.

Independent references used here:
* exact rational arithmetic (fractions.Fraction) for the constant-product
  formula — no shared code with the float simulators;
* integer lamport / token-base-unit arithmetic with floor rounding,
  mirroring the on-chain program (SOL = 1e9 lamports, token = 1e6 units).

Verified protocol facts: research report
``pumpfun-sniper-framework-research-20261124-1644/report.md`` §1.
"""
from datetime import datetime, timezone
from fractions import Fraction

import pytest

from execution import bonding_curve_simulator as curve
from execution import pumpswap_simulator as pumpswap
from execution.fill_engine import Order, price_fill
from execution.price_impact import average_price, price_impact_pct, spot_price
from execution.transaction_costs import (
    CURVE_CREATOR_FEE_RATE, CURVE_FEE_RATE, CURVE_PROTOCOL_FEE_RATE,
    SIMULATED_BASE_FEE_SOL, SIMULATED_PRIORITY_FEE_SOL, SIMULATED_TIP_SOL,
    cost_breakdown, network_costs)

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
FEE = Fraction(125, 10000)  # 1.25%


# --------------------------------------------------------------------------
# Item 1 — bonding-curve math vs independent references
# --------------------------------------------------------------------------

def _ref_buy_tokens(vsol, vtokens, sol_in):
    net = Fraction(sol_in) * (1 - FEE)
    nvs = Fraction(vsol) + net
    return float(Fraction(vtokens) - Fraction(vsol) * Fraction(vtokens) / nvs)


def _ref_sell_net(vsol, vtokens, tokens_in):
    nvt = Fraction(vtokens) + Fraction(tokens_in)
    gross = Fraction(vsol) - Fraction(vsol) * Fraction(vtokens) / nvt
    return float(gross * (1 - FEE)), float(gross)


@pytest.mark.parametrize("sol_in", [0.01, 0.047, 0.1, 0.5, 1.0, 5.0, 10.0])
def test_curve_buy_matches_exact_rational_reference(sol_in):
    res = curve.simulate_buy(curve.launch_state(), sol_in)
    assert res.tokens_out == pytest.approx(
        _ref_buy_tokens(30.0, 1_073_000_000.0, sol_in), rel=1e-12)
    assert res.fee_sol == pytest.approx(sol_in * 0.0125, rel=1e-12)
    # k is preserved by the reserve update (net SOL in, tokens out).
    assert res.new_state.k == pytest.approx(30.0 * 1_073_000_000.0, rel=1e-12)


@pytest.mark.parametrize("frac", [0.01, 0.1, 0.5, 1.0])
def test_curve_sell_matches_exact_rational_reference(frac):
    bought = curve.simulate_buy(curve.launch_state(), 2.0)
    qty = bought.tokens_out * frac
    res = curve.simulate_sell(bought.new_state, qty)
    net, gross = _ref_sell_net(bought.new_state.virtual_sol,
                               bought.new_state.virtual_tokens, qty)
    assert res.sol_out == pytest.approx(net, rel=1e-12)
    assert res.fee_sol == pytest.approx(gross * 0.0125, rel=1e-12)
    assert res.new_state.k == pytest.approx(30.0 * 1_073_000_000.0, rel=1e-12)


LAMPORTS = 10 ** 9
TOKEN_UNITS = 10 ** 6  # pump.fun tokens have 6 decimals


def _int_buy_tokens(vsol_lamports, vtokens_units, sol_lamports):
    fee = sol_lamports * 125 // 10000
    nvs = vsol_lamports + (sol_lamports - fee)
    return vtokens_units - (vsol_lamports * vtokens_units) // nvs


def _int_sell_net(vsol_lamports, vtokens_units, tokens_units):
    gross = vsol_lamports - (vsol_lamports * vtokens_units) // (vtokens_units + tokens_units)
    return gross - gross * 125 // 10000


@pytest.mark.parametrize("sol_in", [0.01, 0.047, 0.1, 0.5, 1.0, 5.0, 10.0])
def test_float_vs_integer_program_math_divergence_is_immaterial(sol_in):
    """Float sim vs integer floor-rounding reference: divergence is at most
    ~1 token base unit on buys and ~2 lamports on sells — at the project's
    ~0.047 SOL position size that is < 1e-7 relative, i.e. immaterial."""
    res = curve.simulate_buy(curve.launch_state(), sol_in)
    int_tokens = _int_buy_tokens(30 * LAMPORTS, 1_073_000_000 * TOKEN_UNITS,
                                 round(sol_in * LAMPORTS)) / TOKEN_UNITS
    assert abs(res.tokens_out - int_tokens) <= 2e-6  # <= 2 token base units


def test_float_vs_integer_sell_divergence_is_immaterial():
    bought = curve.simulate_buy(curve.launch_state(), 2.0)
    # Rebuild the post-buy state in integer units.
    fee_l = 2 * LAMPORTS * 125 // 10000
    nvs_l = 30 * LAMPORTS + (2 * LAMPORTS - fee_l)
    nvt_u = (30 * LAMPORTS * 1_073_000_000 * TOKEN_UNITS) // nvs_l
    qty_u = round(bought.tokens_out * TOKEN_UNITS)
    res = curve.simulate_sell(bought.new_state, bought.tokens_out)
    int_net = _int_sell_net(nvs_l, nvt_u, qty_u) / LAMPORTS
    assert abs(res.sol_out - int_net) <= 5e-9  # <= 5 lamports


def test_graduation_constants_within_tolerance_of_exact_derivation():
    # Exact: 30 * 1073 / (1073 - 793.1) - 30 = 85.005359... SOL.
    exact = 30.0 * 1_073_000_000.0 / (1_073_000_000.0 - 793_100_000.0) - 30.0
    assert exact == pytest.approx(85.005359, abs=1e-6)
    # The coded constant is the report's rounded figure; it can trip the
    # net_sol_bought graduation check at most 0.00036 SOL early, and the
    # exact real_tokens_remaining <= 0 condition is the primary trigger.
    assert curve.GRADUATION_NET_SOL == pytest.approx(exact, abs=4e-4)
    assert curve.GRADUATION_VIRTUAL_SOL == pytest.approx(115.005, abs=4e-4)
    grad = curve.CurveState(virtual_sol=30.0 + exact,
                            virtual_tokens=1_073_000_000.0 - 793_100_000.0,
                            real_tokens_remaining=0.0)
    assert grad.graduated
    assert grad.market_cap_sol == pytest.approx(410.88, abs=0.01)  # ~411 SOL


def test_sol_out_for_tokens_matches_simulate_sell():
    state = curve.simulate_buy(curve.launch_state(), 1.0).new_state
    assert curve.sol_out_for_tokens(state, 1_000_000.0) == pytest.approx(
        curve.simulate_sell(state, 1_000_000.0).sol_out, rel=1e-15)
    assert curve.tokens_out_for_sol(curve.launch_state(), 0.25) == pytest.approx(
        curve.simulate_buy(curve.launch_state(), 0.25).tokens_out, rel=1e-15)


# --------------------------------------------------------------------------
# Item 2 — PumpSwap anchors only; unverified region pinned as documented
# --------------------------------------------------------------------------

def test_pumpswap_verified_anchor_tiers():
    f = pumpswap.fee_rate_for_market_cap
    assert f(0.0) == pytest.approx(0.0125)
    assert f(419.999) == pytest.approx(0.0125)
    assert f(420.0) == pytest.approx(0.0120)       # boundary is inclusive
    assert f(1_470.0) == pytest.approx(0.0120)
    assert f(98_240.0) == pytest.approx(0.0030)    # boundary is inclusive
    assert f(1_000_000.0) == pytest.approx(0.0030)
    assert f(100.0, canonical=False) == pytest.approx(0.0030)


def test_pumpswap_unverified_region_holds_last_verified_rate():
    # The 25-tier schedule between 1,470 and 98,240 SOL is NOT verified in
    # the research report. The module's documented conservatism holds the
    # last verified rate (1.20%, an upper bound) until the 98,240 anchor —
    # pin that behaviour so any change is a deliberate, reviewed edit.
    assert pumpswap.fee_rate_for_market_cap(50_000.0) == pytest.approx(0.0120)


def test_pumpswap_math_matches_rational_reference():
    pool = pumpswap.PoolState(sol_reserve=100.0, token_reserve=200_000_000.0)
    assert pool.market_cap_sol == pytest.approx(500.0)
    assert pool.fee_rate == pytest.approx(0.0120)
    res = pumpswap.simulate_buy(pool, 0.5)
    net = Fraction(1, 2) * (1 - Fraction(120, 10000))
    expected = float(Fraction(200_000_000) -
                     Fraction(100) * Fraction(200_000_000) / (Fraction(100) + net))
    assert res.tokens_out == pytest.approx(expected, rel=1e-12)
    assert res.fee_sol == pytest.approx(0.5 * 0.0120, rel=1e-12)
    assert res.new_state.sol_reserve * res.new_state.token_reserve == \
        pytest.approx(100.0 * 200_000_000.0, rel=1e-12)


# --------------------------------------------------------------------------
# Items 3-5 — fee splits, exactly-once round trips, no app platform fee
# --------------------------------------------------------------------------

def test_curve_fee_split_constants_sum_to_total():
    assert CURVE_FEE_RATE == pytest.approx(0.0125)
    assert CURVE_CREATOR_FEE_RATE == pytest.approx(0.0030)
    assert CURVE_PROTOCOL_FEE_RATE == pytest.approx(0.0095)
    assert CURVE_CREATOR_FEE_RATE + CURVE_PROTOCOL_FEE_RATE == \
        pytest.approx(CURVE_FEE_RATE)


def test_curve_round_trip_charges_1p25pct_exactly_once_per_side():
    for sol_in in (0.047, 0.5):
        bought = curve.simulate_buy(curve.launch_state(), sol_in)
        assert bought.fee_sol == pytest.approx(sol_in * 0.0125, rel=1e-12)
        sold = curve.simulate_sell(bought.new_state, bought.tokens_out)
        gross_out = sold.sol_out + sold.fee_sol
        assert sold.fee_sol == pytest.approx(gross_out * 0.0125, rel=1e-12)
        # A full round trip restores the curve exactly: no fee is taken
        # twice and none is skipped (the SOL delta is exactly the two fees'
        # reserve effects).
        assert sold.new_state.virtual_sol == pytest.approx(30.0, rel=1e-12)
        assert sold.new_state.virtual_tokens == pytest.approx(1_073_000_000.0, rel=1e-12)
        # Net back is strictly less than (input - buy fee): the sell fee
        # really was charged, and nothing beyond the two fees leaks —
        # total round-trip loss is bounded by the two fees plus the
        # (here zero, since the round trip restores the curve) impact.
        assert sold.sol_out < sol_in - bought.fee_sol
        assert sol_in - sold.sol_out <= bought.fee_sol + sold.fee_sol + 1e-12


def test_pumpswap_round_trip_charges_tier_rate_exactly_once_per_side():
    pool = pumpswap.PoolState(sol_reserve=100.0, token_reserve=200_000_000.0)
    bought = pumpswap.simulate_buy(pool, 0.5)
    assert bought.fee_sol == pytest.approx(0.5 * bought.fee_rate, rel=1e-12)
    sold = pumpswap.simulate_sell(bought.new_state, bought.tokens_out)
    gross_out = sold.sol_out + sold.fee_sol
    assert sold.fee_sol == pytest.approx(gross_out * sold.fee_rate, rel=1e-12)
    assert sold.new_state.sol_reserve == pytest.approx(100.0, rel=1e-12)


def test_cost_breakdown_has_no_app_platform_fee():
    # Direct-program simulation: total = venue fee + simulated network
    # costs ONLY. A +0.45% app platform fee anywhere would break this.
    b = cost_breakdown(0.5, CURVE_FEE_RATE)
    assert b.venue_fee_sol == pytest.approx(0.5 * 0.0125)
    assert b.total_cost_sol == pytest.approx(
        b.venue_fee_sol + SIMULATED_PRIORITY_FEE_SOL + SIMULATED_TIP_SOL
        + SIMULATED_BASE_FEE_SOL, rel=1e-15)
    assert b.total_cost_pct == pytest.approx(b.total_cost_sol / 0.5 * 100)


# --------------------------------------------------------------------------
# Item 6 — simulated network-cost constants
# --------------------------------------------------------------------------

def test_simulated_network_constants_are_the_only_priority_fee_treatment():
    assert SIMULATED_PRIORITY_FEE_SOL == pytest.approx(0.0005)
    assert SIMULATED_TIP_SOL == pytest.approx(0.0010)
    assert SIMULATED_BASE_FEE_SOL == pytest.approx(0.000005)
    assert network_costs() == pytest.approx(0.001505)
    b = cost_breakdown(1.0, 0.0)  # zero venue fee isolates network costs
    assert b.total_cost_sol == pytest.approx(network_costs(), rel=1e-15)
    assert cost_breakdown(0.0, CURVE_FEE_RATE).total_cost_pct == 0.0


# --------------------------------------------------------------------------
# Items 7-8 — price impact / slippage conventions and edge cases
# --------------------------------------------------------------------------

def test_price_impact_helpers_sign_and_zero_guards():
    assert spot_price(30.0, 1_073_000_000.0) == pytest.approx(30.0 / 1_073_000_000.0)
    assert spot_price(30.0, 0.0) == 0.0
    assert average_price(1.0, 0.0) == 0.0
    assert price_impact_pct(0.0, 1.0, "BUY") == 0.0
    assert price_impact_pct(1.0, 1.1, "BUY") == pytest.approx(10.0)
    assert price_impact_pct(1.0, 0.9, "SELL") == pytest.approx(10.0)


def test_simulate_price_impact_uses_pre_trade_spot():
    state = curve.launch_state()
    spot = state.spot_price
    res = curve.simulate_buy(state, 1.0)
    assert res.price_impact_pct == pytest.approx(
        (res.avg_price / spot - 1.0) * 100.0, rel=1e-12)
    res_s = curve.simulate_sell(state, 10_000_000.0)
    assert res_s.price_impact_pct == pytest.approx(
        (1.0 - res_s.avg_price / spot) * 100.0, rel=1e-12)


def test_fill_engine_slippage_is_vs_decision_spot_for_both_sides():
    # Read-only use of fill_engine: with decision state == landing state,
    # slippage_pct must equal the simulator's price_impact_pct (both are
    # avg-price vs the same pre-trade spot) for BUY and for SELL.
    state = curve.launch_state()
    buy = price_fill(state, state, Order(strategy="s", mint="M", side="BUY",
                                         size_sol=0.5, decision_time=T0))
    assert buy.slippage_pct == pytest.approx(buy.price_impact_pct, rel=1e-9)
    sell = price_fill(state, state, Order(strategy="s", mint="M", side="SELL",
                                          token_quantity=1_000_000.0,
                                          decision_time=T0))
    assert sell.slippage_pct == pytest.approx(sell.price_impact_pct, rel=1e-9)
    # SELL sol_used is the gross SOL out of the venue (net + fee).
    assert sell.sol_used == pytest.approx(sell.sol_received + sell.venue_fee_sol,
                                          rel=1e-9)


def test_zero_and_negative_trades_are_noops():
    state = curve.launch_state()
    for bad in (0.0, -1.0):
        r = curve.simulate_buy(state, bad)
        assert r.tokens_out == 0.0 and r.fee_sol == 0.0 and not r.partial
        assert r.new_state.virtual_sol == state.virtual_sol
        r = curve.simulate_sell(state, bad)
        assert r.sol_out == 0.0 and r.fee_sol == 0.0
    pool = pumpswap.PoolState(sol_reserve=100.0, token_reserve=200_000_000.0)
    assert pumpswap.simulate_buy(pool, 0.0).tokens_out == 0.0
    assert pumpswap.simulate_sell(pool, 0.0).sol_out == 0.0


def test_partial_fill_net_needed_recomputation_is_exact():
    state = curve.launch_state()
    state.real_tokens_remaining = 1_000_000.0
    res = curve.simulate_buy(state, 0.5)
    assert res.partial and res.tokens_out == pytest.approx(1_000_000.0)
    # Independent exact recomputation of the SOL needed for exactly the
    # remaining real tokens, grossed up by the fee-on-input convention.
    net_needed = (Fraction(30) * Fraction(1_073_000_000)
                  / Fraction(1_073_000_000 - 1_000_000) - 30)
    gross = net_needed / (1 - FEE)
    assert res.sol_in_used == pytest.approx(float(gross), rel=1e-12)
    assert res.fee_sol == pytest.approx(float(gross * FEE), rel=1e-12)
    assert res.new_state.virtual_sol == pytest.approx(
        30.0 + float(net_needed), rel=1e-12)
    assert res.new_state.real_tokens_remaining == 0.0
    assert res.new_state.graduated


def test_oversell_cannot_extract_more_than_curve_holds():
    # Selling an absurd quantity asymptotically approaches — never reaches
    # or exceeds — the virtual SOL reserve; the gross_out floor holds.
    res = curve.simulate_sell(curve.launch_state(), 1e12)
    gross = res.sol_out + res.fee_sol
    assert 0.0 < gross < 30.0
    assert res.new_state.virtual_sol > 0.0
    assert res.fee_sol == pytest.approx(gross * 0.0125, rel=1e-12)


def test_duplicate_application_is_deterministic_and_sequential():
    # The simulator layer has no dedup: applying the same trade twice is
    # two sequential trades against the moved curve (dedup, if wanted,
    # belongs to the provider/executor layer). Pin the behaviour.
    s0 = curve.launch_state()
    once = curve.simulate_buy(s0, 0.5)
    twice = curve.simulate_buy(once.new_state, 0.5)
    assert twice.tokens_out < once.tokens_out  # second buy pays the moved price
    assert twice.new_state.virtual_sol == pytest.approx(
        30.0 + 2 * 0.5 * 0.9875, rel=1e-12)


# --------------------------------------------------------------------------
# Migration fee (F-37) — materiality of the 0.015 SOL at pool seeding
# --------------------------------------------------------------------------

def test_migration_fee_effect_on_seeded_pool_is_immaterial_at_our_sizes():
    # On-chain the 0.015 SOL is deducted from the curve's SOL at
    # graduation, so a faithfully seeded PumpSwap pool holds
    # net_sol_bought - 0.015 SOL. pumpswap_simulator itself takes reserves
    # as given (no seeding constructor); this test bounds the error a
    # seeding caller makes by ignoring the fee: < 0.02% on a 0.047 SOL buy.
    assert curve.MIGRATION_FEE_SOL == pytest.approx(0.015)
    grad_spot = (30.0 + 85.005359) / (1_073_000_000.0 - 793_100_000.0)
    seeded_without = pumpswap.PoolState(
        sol_reserve=85.005359, token_reserve=85.005359 / grad_spot)
    seeded_with = pumpswap.PoolState(
        sol_reserve=85.005359 - curve.MIGRATION_FEE_SOL,
        token_reserve=(85.005359 - curve.MIGRATION_FEE_SOL) / grad_spot)
    out_without = pumpswap.simulate_buy(seeded_without, 0.047).tokens_out
    out_with = pumpswap.simulate_buy(seeded_with, 0.047).tokens_out
    assert abs(out_without - out_with) / out_with < 0.0002  # < 0.02%
