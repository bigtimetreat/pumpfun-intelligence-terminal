"""Paper executor — the simulated broker (Part 12). PAPER ONLY.

Takes orders, lands them through the fill engine at landing-time state,
and persists paper_orders / paper_fills / paper_positions / paper_trades.
There is no wallet, keypair, signing or submission code here or anywhere
in this project: a "fill" is a deterministic simulation against curve /
pool math, and only a simulated landing creates one.

Accounting rules:
* Each strategy has its own fictional 10 SOL bankroll, tracked FROM FILLS
  ONLY (plus simulated network costs charged on failed attempts).
* Every position carries two prices: MARK_PRICE (spot) and
  ESTIMATED_EXIT_PRICE (net SOL actually receivable for the FULL position
  through the simulator, per token). A position whose full exit simulates
  to ~0 SOL is UNSELLABLE: it stays open, flagged, and is valued at 0 in
  headline accounting (the honest unsold=zero convention).
* Duplicate prevention: a strategy may not open a second position in a
  mint it already holds.
"""
from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from backend.database.schema import PaperFill, PaperOrder, PaperPosition, PaperTrade
from intelligence.common import naive

from . import bonding_curve_simulator as curve
from . import pumpswap_simulator as pumpswap
from .fill_engine import Order, landing_state, price_fill
from .transaction_costs import cost_breakdown, network_costs

DUST_SOL = 1e-6


@dataclass
class PositionState:
    strategy: str
    mint: str
    quantity: float
    entry_price: float            # gross average SOL/token at entry
    cost_basis_sol: float         # SOL spent + entry network costs, for held qty
    opened_at: datetime
    venue: str = "curve"
    unsellable: bool = False
    sold_half_at_2x: bool = False  # exit-manager bookkeeping (Part 11)
    peak_price: float = 0.0
    db_position_id: int | None = None
    db_trade_id: int | None = None


@dataclass
class FillResult:
    status: str  # FILLED / PARTIAL / FAILED / REJECTED
    reason: str = ""
    order_id: int | None = None
    client_order_id: str = ""
    tokens: float = 0.0
    avg_price: float = 0.0
    venue_fee_sol: float = 0.0
    network_cost_sol: float = 0.0
    slippage_pct: float = 0.0
    price_impact_pct: float = 0.0
    sol_received: float = 0.0
    landing_time: datetime | None = None
    position: PositionState | None = None


class PaperExecutor:
    def __init__(self, session, state_provider, initial_bankroll_sol: float = 10.0,
                 simulated_failure_rate: float = 0.0, rng_seed: int = 1234,
                 min_fill_fraction: float = 0.05):
        self.session = session
        self.provider = state_provider
        self.initial_bankroll = initial_bankroll_sol
        self.failure_rate = simulated_failure_rate
        self._rng = random.Random(rng_seed)
        self.min_fill_fraction = min_fill_fraction
        self.positions: dict[tuple[str, str], PositionState] = {}
        self._ledger: list[tuple[str, float]] = []  # (strategy, sol delta) from fills only

    # ---- bankroll: derived from fills only -------------------------------
    def balance(self, strategy: str) -> float:
        return self.initial_bankroll + sum(d for s, d in self._ledger if s == strategy)

    def open_position(self, strategy: str, mint: str) -> PositionState | None:
        return self.positions.get((strategy, mint))

    # ---- order execution --------------------------------------------------
    def execute(self, order: Order) -> FillResult:
        client_id = order.client_order_id or f"paper-{uuid.uuid4().hex}"
        db_order = PaperOrder(client_order_id=client_id, strategy=order.strategy,
                              mint=order.mint, side=order.side.upper(), status="PENDING",
                              requested_amount_sol=order.size_sol,
                              ordered_at=order.decision_time)
        self.session.add(db_order)
        self.session.commit()

        def finish(status, reason="", **kw):
            db_order.status = status
            self.session.commit()
            return FillResult(status=status, reason=reason, order_id=db_order.id,
                              client_order_id=client_id,
                              landing_time=order.landing_time, **kw)

        side = order.side.upper()
        if side == "BUY" and (order.strategy, order.mint) in self.positions:
            return finish("REJECTED", "duplicate_position_open")

        decision_state = self.provider.get_state(order.mint, order.decision_time)
        if decision_state is None:
            return finish("FAILED", "stale_or_missing_market_state")
        land_state = landing_state(self.provider, order.mint, decision_state, order)

        # Configurable failure model: a fraction of attempts never land.
        # The attempt still costs its simulated network fees.
        if self.failure_rate > 0 and self._rng.random() < self.failure_rate:
            cost = network_costs()
            self._ledger.append((order.strategy, -cost))
            return finish("FAILED", "simulated_landing_failure",
                          network_cost_sol=cost)

        priced = price_fill(decision_state, land_state, order)
        if side == "SELL" and priced.status != "FAILED" and priced.sol_received <= DUST_SOL:
            pos = self.positions.get((order.strategy, order.mint))
            if pos is not None:
                pos.unsellable = True  # dead token: exit simulates to ~0 SOL
            return finish("FAILED", "unsellable_no_exit_liquidity")
        if priced.status == "FAILED":
            if side == "SELL":
                pos = self.positions.get((order.strategy, order.mint))
                if pos is not None:
                    pos.unsellable = True  # failed exit: position stays open
            return finish("FAILED", priced.reason)
        if side == "BUY" and order.size_sol:
            fill_fraction = priced.sol_used / order.size_sol
            if fill_fraction < self.min_fill_fraction:
                return finish("FAILED", "insufficient_liquidity_below_min_fill")

        venue = "curve" if isinstance(land_state, curve.CurveState) else "pumpswap"
        fee_rate = (curve.CURVE_FEE_RATE if venue == "curve"
                    else land_state.fee_rate)
        gross = priced.sol_used if side == "BUY" else (priced.sol_received + priced.venue_fee_sol)
        costs = cost_breakdown(gross, fee_rate)
        network = costs.priority_fee_sol + costs.tip_sol + costs.base_fee_sol

        fill = PaperFill(order_id=db_order.id, strategy=order.strategy, mint=order.mint,
                         price=priced.avg_price, quantity=priced.tokens,
                         fee_sol=priced.venue_fee_sol + network,
                         slippage_pct=priced.slippage_pct, filled_at=order.landing_time)
        self.session.add(fill)

        if side == "BUY":
            total_cost = priced.sol_used + network
            self._ledger.append((order.strategy, -total_cost))
            pos = PositionState(strategy=order.strategy, mint=order.mint,
                                quantity=priced.tokens, entry_price=priced.avg_price,
                                cost_basis_sol=total_cost, opened_at=order.landing_time,
                                venue=venue, peak_price=priced.avg_price)
            db_pos = PaperPosition(strategy=order.strategy, mint=order.mint, status="OPEN",
                                   quantity=priced.tokens, entry_price=priced.avg_price,
                                   opened_at=order.landing_time)
            db_trade = PaperTrade(strategy=order.strategy, mint=order.mint, status="OPEN",
                                  entry_price=priced.avg_price, opened_at=order.landing_time)
            self.session.add_all([db_pos, db_trade])
            self.session.commit()
            pos.db_position_id, pos.db_trade_id = db_pos.id, db_trade.id
            self.positions[(order.strategy, order.mint)] = pos
            self._push_state(order.mint, priced.new_state)
            return finish(priced.status, priced.reason, tokens=priced.tokens,
                          avg_price=priced.avg_price, venue_fee_sol=priced.venue_fee_sol,
                          network_cost_sol=network, slippage_pct=priced.slippage_pct,
                          price_impact_pct=priced.price_impact_pct, position=pos)

        # SELL
        pos = self.positions.get((order.strategy, order.mint))
        if pos is None:
            return finish("REJECTED", "no_open_position")
        sell_qty = min(priced.tokens, pos.quantity)
        net_proceeds = priced.sol_received - network
        self._ledger.append((order.strategy, net_proceeds))
        basis_share = pos.cost_basis_sol * (sell_qty / pos.quantity) if pos.quantity else 0.0
        pos.quantity -= sell_qty
        pos.cost_basis_sol -= basis_share
        self._push_state(order.mint, priced.new_state)
        closed = pos.quantity <= 1e-12
        if pos.db_position_id:
            db_pos = self.session.get(PaperPosition, pos.db_position_id)
            if db_pos:
                db_pos.quantity = max(pos.quantity, 0.0)
                if closed:
                    db_pos.status, db_pos.closed_at = "CLOSED", order.landing_time
        if closed and pos.db_trade_id:
            db_trade = self.session.get(PaperTrade, pos.db_trade_id)
            if db_trade:
                db_trade.status = "CLOSED"
                db_trade.exit_price = priced.avg_price
                db_trade.net_pnl_sol = net_proceeds - basis_share
                db_trade.closed_at = order.landing_time
            del self.positions[(order.strategy, order.mint)]
        self.session.commit()
        return finish(priced.status, priced.reason, tokens=sell_qty,
                      avg_price=priced.avg_price, venue_fee_sol=priced.venue_fee_sol,
                      network_cost_sol=network, slippage_pct=priced.slippage_pct,
                      price_impact_pct=priced.price_impact_pct,
                      sol_received=net_proceeds, position=None if closed else pos)

    def _push_state(self, mint, new_state):
        setter = getattr(self.provider, "set_state", None)
        if callable(setter) and new_state is not None:
            setter(mint, new_state)

    # ---- two-price valuation ---------------------------------------------
    def valuation(self, position: PositionState, state) -> dict:
        """MARK_PRICE (spot) vs ESTIMATED_EXIT_PRICE (full-position exit)."""
        if isinstance(state, curve.CurveState):
            exit_sol = curve.sol_out_for_tokens(state, position.quantity)
        else:
            exit_sol = pumpswap.sol_out_for_tokens(state, position.quantity)
        mark_price = state.spot_price
        exit_price = (exit_sol / position.quantity) if position.quantity else 0.0
        unsellable = exit_sol <= DUST_SOL
        position.unsellable = unsellable
        return {
            "mark_price": mark_price,
            "estimated_exit_price": exit_price,
            "mark_value_sol": mark_price * position.quantity,
            "estimated_exit_value_sol": exit_sol,
            # Headline accounting: unsellable positions are valued at 0.
            "headline_value_sol": 0.0 if unsellable else exit_sol,
            "unsellable": unsellable,
        }
