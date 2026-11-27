"""Paper executor — the simulated broker (Part 12). PAPER ONLY.

Takes orders, lands them through the fill engine at landing-time state,
and persists paper_orders / paper_fills / paper_positions / paper_trades.
There is no wallet, keypair, signing or submission code here or anywhere
in this project: a "fill" is a deterministic simulation against curve /
pool math, and only a simulated landing creates one.

Accounting rules:
* Each PORTFOLIO has its own fictional 10 SOL bankroll, tracked FROM
  FILLS ONLY (plus simulated network costs charged on failed attempts).
  A portfolio is keyed by (strategy, variant) — Phase 7 / F-63: sniper
  variants (balanced / strict / dev_buy_zero) are independent
  portfolios with independent bankrolls, ledgers, position keys and
  caps, per the original design (Document 1: independent bankroll per
  strategy; config/strategies.yaml: identical bankroll per strategy for
  fair comparison — applied per variant portfolio). Strategies without
  variants use the bare strategy id as their portfolio key.
* Every position carries two prices: MARK_PRICE (spot) and
  ESTIMATED_EXIT_PRICE (net SOL actually receivable for the FULL position
  through the simulator, per token). A position whose full exit simulates
  to ~0 SOL is UNSELLABLE: it stays open, flagged, and is valued at 0 in
  headline accounting (the honest unsold=zero convention).
* Duplicate prevention: a portfolio may not open a second position in a
  mint it already holds (another portfolio of the same strategy may).
* Partial exits (F-07): realized proceeds and realized basis accumulate
  on the position across ALL sell legs; the closed trade's net PnL is
  total proceeds - total original basis, so it always equals the
  ledger delta the position produced.
* Restart (F-10): ``rebuild_ledger()`` reconstructs every portfolio's
  ledger from recorded fills (joined to their orders) so balances
  survive a restart. Reconstruction is exact, not approximate: a buy
  fill's cost is price x quantity + network_costs() and a sell fill's
  net proceeds are price x quantity - network_costs(), because the
  simulated network cost is a deterministic constant
  (execution/transaction_costs.py) and fill.fee_sol stores
  venue_fee + network. The one gap: simulated network charges for
  FAILED attempts have no fill row, so they cannot be reconstructed —
  with the live failure_rate = 0 there are none; if the failure model
  is ever enabled, restart balances will be higher than pre-restart
  balances by (failed attempts x network_costs()).
* Legacy migration (F-63): pre-Phase-7 rows carry no variant. At
  rebuild/restore time a position/trade is attributed by, in order:
  (1) its recorded order/position/trade variant (post-Phase-7 rows),
  (2) the variant recorded in its trade_journal entry context
  (``entry_context.variant``, written by the runner at entry),
  (3) nothing else is guessed — anything still unattributed goes to
  the documented legacy portfolio key ``<strategy>:legacy`` (only for
  strategies that have variants; unvarianted strategies keep the bare
  strategy key). Totals reconcile exactly: the sum of portfolio ledger
  deltas after migration equals the single-strategy ledger delta
  before it, because attribution only partitions the same fills.
"""
from __future__ import annotations

import json
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from backend.database.schema import (
    PaperFill, PaperOrder, PaperPosition, PaperTrade, TradeJournal,
)
from intelligence.common import naive

from . import bonding_curve_simulator as curve
from . import pumpswap_simulator as pumpswap
from .fill_engine import Order, landing_state, price_fill
from .transaction_costs import cost_breakdown, network_costs

DUST_SOL = 1e-6

# Portfolio key for pre-variant rows that cannot be attributed to a
# variant from any recorded data (F-63 legacy portfolio).
LEGACY_VARIANT = "legacy"

# Strategies whose decisions carry variants. Only these get per-variant
# portfolio keys / a legacy key; every other strategy's portfolio key is
# its bare strategy id (its decisions carry no variant).
VARIANT_STRATEGIES = {"launch_sniper"}


def portfolio_key(strategy: str, variant: str | None = None) -> str:
    """Canonical portfolio key for a (strategy, variant) pair.

    Accepts an already-formed key as ``strategy`` (idempotent)."""
    if not variant:
        return strategy
    if ":" in strategy:
        return strategy
    return f"{strategy}:{variant}"


def key_strategy(key: str) -> str:
    return key.split(":", 1)[0]


def key_variant(key: str) -> str | None:
    return key.split(":", 1)[1] if ":" in key else None


@dataclass
class PositionState:
    strategy: str                 # base strategy id (never the portfolio key)
    mint: str
    quantity: float
    entry_price: float            # gross average SOL/token at entry
    cost_basis_sol: float         # SOL spent + entry network costs, for held qty
    opened_at: datetime
    venue: str = "curve"
    unsellable: bool = False
    sold_half_at_2x: bool = False  # exit-manager bookkeeping (Part 11)
    peak_price: float = 0.0
    # Dynamic exits (DYNAMIC_EXIT_DESIGN.md §3): when the current peak
    # was set, and whether the one-shot partial harvest has filled.
    peak_at: datetime | None = None
    harvested: bool = False
    db_position_id: int | None = None
    db_trade_id: int | None = None
    # Phase 7: variant that opened this position (None = unvarianted
    # strategy portfolio) and the F-07 realized accumulators across
    # partial sell legs.
    variant: str | None = None
    realized_proceeds_sol: float = 0.0   # net proceeds of partial sells so far
    realized_basis_sol: float = 0.0      # basis share removed by partial sells
    original_cost_basis_sol: float = 0.0  # total basis at entry (all legs)

    @property
    def portfolio_key(self) -> str:
        return portfolio_key(self.strategy, self.variant)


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
        # Positions keyed by (portfolio_key, mint) — portfolio_key is the
        # bare strategy id for unvarianted strategies, so legacy callers
        # keyed by (strategy, mint) keep working for those.
        self.positions: dict[tuple[str, str], PositionState] = {}
        self._ledger: list[tuple[str, float]] = []  # (portfolio_key, sol delta) from fills only

    # ---- bankroll: derived from fills only -------------------------------
    def balance(self, strategy: str, variant: str | None = None) -> float:
        key = portfolio_key(strategy, variant)
        return self.initial_bankroll + sum(d for s, d in self._ledger if s == key)

    def portfolio_keys(self) -> list[str]:
        """Every portfolio key with ledger activity or an open position."""
        keys = {s for s, _ in self._ledger}
        keys.update(k for k, _ in self.positions)
        return sorted(keys)

    def open_position(self, strategy: str, mint: str,
                      variant: str | None = None) -> PositionState | None:
        if variant is not None or ":" in strategy:
            return self.positions.get((portfolio_key(strategy, variant), mint))
        # Unqualified lookup: the exact (strategy, mint) key first, then
        # any portfolio of this strategy holding the mint — but only when
        # exactly one does (strategy-level EXIT decisions carry no
        # variant; ambiguity must not guess).
        direct = self.positions.get((strategy, mint))
        if direct is not None:
            return direct
        matches = [p for (k, m), p in self.positions.items()
                   if m == mint and key_strategy(k) == strategy]
        return matches[0] if len(matches) == 1 else None

    def positions_for(self, strategy: str,
                      variant: str | None = None) -> list[PositionState]:
        """Open positions of one portfolio (variant given) or of every
        portfolio of a strategy (variant None and strategy not a key)."""
        if variant is not None or ":" in strategy:
            key = portfolio_key(strategy, variant)
            return [p for (k, _), p in self.positions.items() if k == key]
        return [p for (k, _), p in self.positions.items()
                if key_strategy(k) == strategy]

    # ---- honest execution status (F-19 / F-32) ----------------------------
    def execution_status(self) -> dict:
        """Truthful status of the two execution models that are inert
        in live operation. Driven by the actual config/capabilities:
        the failure model is OFF iff failure_rate == 0, and landing
        repricing is a NO-OP unless the state provider supplies
        intervening trades (the live ReconstructedStateProvider does
        not implement intervening_trades and ignores at_time)."""
        has_intervening = callable(getattr(self.provider, "intervening_trades", None))
        return {
            "simulated_failure_rate": self.failure_rate,
            "failure_model": "OFF" if self.failure_rate == 0 else "ON",
            "landing_repricing": ("ACTIVE" if has_intervening else
                                  "NO-OP (no intervening-trades source)"),
            "intervening_trades_source": bool(has_intervening),
        }

    # ---- exit bookkeeping persistence (F-35) ------------------------------
    def sync_position_bookkeeping(self, pos: PositionState) -> None:
        """Persist exit bookkeeping (peak / sold-half / cost basis /
        remaining quantity) onto the paper_positions row whenever it
        changes, so a restart restores it instead of resetting it."""
        if not pos.db_position_id:
            return
        db_pos = self.session.get(PaperPosition, pos.db_position_id)
        if db_pos is None:
            return
        db_pos.peak_price = pos.peak_price or None
        db_pos.sold_half_at_2x = 1 if pos.sold_half_at_2x else 0
        db_pos.peak_at = pos.peak_at
        db_pos.dynamic_harvested = 1 if pos.harvested else 0
        db_pos.cost_basis_sol = pos.cost_basis_sol
        db_pos.quantity = max(pos.quantity, 0.0)
        if getattr(db_pos, "variant", None) is None and pos.variant:
            db_pos.variant = pos.variant
        self.session.commit()

    def confirm_partial_exit(self, pos: PositionState, decision,
                             result: FillResult | None) -> bool:
        """F-08 confirm step: a partial-exit flag is set ONLY here,
        after the partial exit actually filled (FILLED/PARTIAL), and
        the new bookkeeping is persisted (F-35). Called by the runner's
        exit path; evaluate() never sets the flags. Covers both flags:
        sold_half_at_2x (sell_half_at_2x) and harvested
        (dynamic_partial_harvest); persists when EITHER flag changes."""
        from risk.exit_manager import confirm_partial_exit as _confirm
        was_sold_half = pos.sold_half_at_2x
        was_harvested = pos.harvested
        ok = _confirm(pos, decision, result)
        if ok and (not was_sold_half and pos.sold_half_at_2x
                   or not was_harvested and pos.harvested):
            self.sync_position_bookkeeping(pos)
        return ok

    # ---- order execution --------------------------------------------------
    def execute(self, order: Order) -> FillResult:
        pkey = portfolio_key(order.strategy, order.variant)
        client_id = order.client_order_id or f"paper-{uuid.uuid4().hex}"
        db_order = PaperOrder(client_order_id=client_id, strategy=order.strategy,
                              variant=order.variant,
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
        if side == "BUY" and (pkey, order.mint) in self.positions:
            return finish("REJECTED", "duplicate_position_open")

        decision_state = self.provider.get_state(order.mint, order.decision_time)
        if decision_state is None:
            return finish("FAILED", "stale_or_missing_market_state")
        land_state = landing_state(self.provider, order.mint, decision_state, order)

        # Configurable failure model: a fraction of attempts never land.
        # The attempt still costs its simulated network fees.
        if self.failure_rate > 0 and self._rng.random() < self.failure_rate:
            cost = network_costs()
            self._ledger.append((pkey, -cost))
            return finish("FAILED", "simulated_landing_failure",
                          network_cost_sol=cost)

        priced = price_fill(decision_state, land_state, order)
        if side == "SELL" and priced.status != "FAILED" and priced.sol_received <= DUST_SOL:
            pos = self._sell_position(order, pkey)
            if pos is not None:
                pos.unsellable = True  # dead token: exit simulates to ~0 SOL
            return finish("FAILED", "unsellable_no_exit_liquidity")
        if priced.status == "FAILED":
            if side == "SELL":
                pos = self._sell_position(order, pkey)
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
            self._ledger.append((pkey, -total_cost))
            pos = PositionState(strategy=order.strategy, mint=order.mint,
                                quantity=priced.tokens, entry_price=priced.avg_price,
                                cost_basis_sol=total_cost, opened_at=order.landing_time,
                                venue=venue, peak_price=priced.avg_price,
                                variant=order.variant,
                                original_cost_basis_sol=total_cost)
            db_pos = PaperPosition(strategy=order.strategy, mint=order.mint, status="OPEN",
                                   variant=order.variant,
                                   quantity=priced.tokens, entry_price=priced.avg_price,
                                   opened_at=order.landing_time,
                                   peak_price=priced.avg_price, sold_half_at_2x=0,
                                   cost_basis_sol=total_cost)
            db_trade = PaperTrade(strategy=order.strategy, mint=order.mint, status="OPEN",
                                  variant=order.variant,
                                  entry_price=priced.avg_price, opened_at=order.landing_time)
            self.session.add_all([db_pos, db_trade])
            self.session.commit()
            pos.db_position_id, pos.db_trade_id = db_pos.id, db_trade.id
            self.positions[(pkey, order.mint)] = pos
            self._push_state(order.mint, priced.new_state)
            return finish(priced.status, priced.reason, tokens=priced.tokens,
                          avg_price=priced.avg_price, venue_fee_sol=priced.venue_fee_sol,
                          network_cost_sol=network, slippage_pct=priced.slippage_pct,
                          price_impact_pct=priced.price_impact_pct, position=pos)

        # SELL
        pos = self._sell_position(order, pkey)
        if pos is None:
            return finish("REJECTED", "no_open_position")
        sell_qty = min(priced.tokens, pos.quantity)
        net_proceeds = priced.sol_received - network
        self._ledger.append((pos.portfolio_key, net_proceeds))
        basis_share = pos.cost_basis_sol * (sell_qty / pos.quantity) if pos.quantity else 0.0
        # F-07: accumulate across legs; the trade PnL is only final at
        # close, where it is total proceeds - total original basis.
        if not pos.original_cost_basis_sol:
            # Restored/legacy position whose original basis was not
            # tracked: it is what remains plus what earlier legs removed.
            pos.original_cost_basis_sol = pos.cost_basis_sol + pos.realized_basis_sol
        pos.realized_proceeds_sol += net_proceeds
        pos.realized_basis_sol += basis_share
        pos.quantity -= sell_qty
        pos.cost_basis_sol -= basis_share
        self._push_state(order.mint, priced.new_state)
        closed = pos.quantity <= 1e-12
        if pos.db_position_id:
            db_pos = self.session.get(PaperPosition, pos.db_position_id)
            if db_pos:
                db_pos.quantity = max(pos.quantity, 0.0)
                db_pos.cost_basis_sol = pos.cost_basis_sol
                db_pos.peak_price = pos.peak_price or None
                db_pos.sold_half_at_2x = 1 if pos.sold_half_at_2x else 0
                if closed:
                    db_pos.status, db_pos.closed_at = "CLOSED", order.landing_time
        if closed:
            if pos.db_trade_id:
                db_trade = self.session.get(PaperTrade, pos.db_trade_id)
                if db_trade:
                    db_trade.status = "CLOSED"
                    db_trade.exit_price = priced.avg_price
                    db_trade.net_pnl_sol = (pos.realized_proceeds_sol
                                            - pos.original_cost_basis_sol)
                    db_trade.closed_at = order.landing_time
            # Removal from the live book is unconditional on close —
            # it must not depend on the position having a DB trade row.
            del self.positions[(pos.portfolio_key, order.mint)]
        self.session.commit()
        return finish(priced.status, priced.reason, tokens=sell_qty,
                      avg_price=priced.avg_price, venue_fee_sol=priced.venue_fee_sol,
                      network_cost_sol=network, slippage_pct=priced.slippage_pct,
                      price_impact_pct=priced.price_impact_pct,
                      sol_received=net_proceeds, position=None if closed else pos)

    def _sell_position(self, order: Order, pkey: str) -> PositionState | None:
        """Position a SELL order acts on: its own portfolio's position,
        falling back (unvarianted orders only, e.g. strategy EXIT
        decisions) to the strategy's single position in the mint."""
        pos = self.positions.get((pkey, order.mint))
        if pos is not None:
            return pos
        if order.variant is None:
            return self.open_position(order.strategy, order.mint)
        return None

    def _push_state(self, mint, new_state):
        setter = getattr(self.provider, "set_state", None)
        if callable(setter) and new_state is not None:
            setter(mint, new_state)

    # ---- restart: variant attribution + ledger rebuild (F-10 / F-63) ------

    @staticmethod
    def _journal_variant(session, trade_id) -> str | None:
        """Variant recorded in a trade's journal entry context, if any."""
        if trade_id is None:
            return None
        rows = (session.query(TradeJournal)
                .filter(TradeJournal.trade_id == trade_id)
                .order_by(TradeJournal.id).all())
        for row in rows:
            try:
                ctx = json.loads(row.entry_context or "{}")
            except (ValueError, TypeError):
                continue
            variant = ctx.get("variant")
            if variant:
                return str(variant)
        return None

    @classmethod
    def attribute_variant(cls, session, strategy: str, mint: str,
                          trade_id=None, position_row=None) -> str | None:
        """The recorded variant for a position/trade, or None when no
        recorded data attributes it (caller applies the legacy rule).
        Sources, in order: the row's own variant column, the matching
        paper_trades row's variant, the trade journal entry context."""
        if position_row is not None and getattr(position_row, "variant", None):
            return position_row.variant
        trade = None
        if trade_id is not None:
            trade = session.get(PaperTrade, trade_id)
        if trade is None:
            trade = (session.query(PaperTrade)
                     .filter(PaperTrade.strategy == strategy,
                             PaperTrade.mint == mint)
                     .order_by(PaperTrade.id.desc()).first())
        if trade is not None and getattr(trade, "variant", None):
            return trade.variant
        return cls._journal_variant(session, trade.id if trade else None)

    @classmethod
    def legacy_portfolio_key(cls, strategy: str) -> str:
        """Where unattributable pre-variant activity belongs (F-63)."""
        if strategy in VARIANT_STRATEGIES:
            return portfolio_key(strategy, LEGACY_VARIANT)
        return strategy

    def rebuild_ledger(self) -> dict:
        """Rebuild every portfolio's ledger from recorded fills (F-10).

        Also backfills the additive variant columns on paper_positions /
        paper_trades from the trade journal where they are NULL and a
        variant is recorded there (additive data completion; recorded
        rows are never otherwise rewritten). Returns a summary dict
        {portfolio_key: ledger_delta_sol} plus attribution counts.
        """
        session = self.session
        # 1) Backfill variant columns from journal entry contexts.
        backfilled = 0
        for trade in session.query(PaperTrade).filter(
                PaperTrade.variant.is_(None)).all():
            variant = self._journal_variant(session, trade.id)
            if variant:
                trade.variant = variant
                backfilled += 1
        for row in session.query(PaperPosition).filter(
                PaperPosition.variant.is_(None)).all():
            trade = (session.query(PaperTrade)
                     .filter(PaperTrade.strategy == row.strategy,
                             PaperTrade.mint == row.mint,
                             PaperTrade.opened_at == row.opened_at)
                     .first())
            variant = (trade.variant if trade is not None else None) or \
                self._journal_variant(session, trade.id if trade else None)
            if variant:
                row.variant = variant
                backfilled += 1
        if backfilled:
            session.commit()

        # 2) Attribute every fill to a portfolio and replay it.
        orders = {o.id: o for o in session.query(PaperOrder).all()}
        # (strategy, mint) -> position/trade rows for timing attribution.
        lots: dict[tuple[str, str], list] = {}
        for row in session.query(PaperPosition).all():
            lots.setdefault((row.strategy, row.mint), []).append(row)

        def fill_key(fill) -> str:
            order = orders.get(fill.order_id)
            if order is not None and getattr(order, "variant", None):
                return portfolio_key(fill.strategy, order.variant)
            candidates = lots.get((fill.strategy, fill.mint), [])
            variants = {r.variant for r in candidates if getattr(r, "variant", None)}
            when = naive(fill.filled_at)
            timed = [r for r in candidates if getattr(r, "variant", None)
                     and (naive(r.opened_at) is None or when is None
                          or naive(r.opened_at) <= when)
                     and (naive(r.closed_at) is None or when is None
                          or when <= naive(r.closed_at))]
            if len({r.variant for r in timed}) == 1:
                return portfolio_key(fill.strategy, timed[0].variant)
            if len(variants) == 1:
                return portfolio_key(fill.strategy, next(iter(variants)))
            return self.legacy_portfolio_key(fill.strategy)

        ledger: list[tuple[str, float]] = []
        counts: dict[str, int] = {}
        network = network_costs()
        fills = (session.query(PaperFill)
                 .order_by(PaperFill.filled_at, PaperFill.id).all())
        for fill in fills:
            order = orders.get(fill.order_id)
            if order is None:
                continue
            key = fill_key(fill)
            gross = (fill.price or 0.0) * (fill.quantity or 0.0)
            if (order.side or "").upper() == "BUY":
                delta = -(gross + network)
            elif (order.side or "").upper() == "SELL":
                delta = gross - network
            else:
                continue
            ledger.append((key, delta))
            counts[key] = counts.get(key, 0) + 1
        self._ledger = ledger
        return {
            "portfolios": {k: sum(d for s, d in ledger if s == k)
                           for k in sorted({s for s, _ in ledger})},
            "fills_replayed": len(ledger),
            "fills_by_portfolio": counts,
            "variant_rows_backfilled": backfilled,
            # The stated tolerance source: reconstruction is exact up to
            # float summation order; network costs are a deterministic
            # constant per fill (see module docstring for the failed-
            # attempt gap).
            "tolerance_sol": 1e-6,
        }

    def lot_realized(self, strategy: str, mint: str, opened_at,
                     variant: str | None = None) -> dict:
        """Realized proceeds/basis and sold quantity for one open lot,
        recomputed from its recorded sell fills (F-07/F-35 restore).
        The lot is the position opened at ``opened_at``; its sell fills
        are the SELL fills for (strategy, mint) at/after that time that
        belong to the lot's portfolio."""
        session = self.session
        key = portfolio_key(strategy, variant) if variant else None
        orders = {o.id: o for o in session.query(PaperOrder)
                  .filter(PaperOrder.strategy == strategy,
                          PaperOrder.mint == mint).all()}
        sold_qty = 0.0
        proceeds = 0.0
        network = network_costs()
        opened = naive(opened_at)
        for fill in (session.query(PaperFill)
                     .filter(PaperFill.strategy == strategy,
                             PaperFill.mint == mint)
                     .order_by(PaperFill.filled_at, PaperFill.id).all()):
            order = orders.get(fill.order_id)
            if order is None or (order.side or "").upper() != "SELL":
                continue
            if opened is not None and naive(fill.filled_at) is not None \
                    and naive(fill.filled_at) < opened:
                continue
            if key is not None:
                fill_variant = getattr(order, "variant", None) or variant
                if portfolio_key(strategy, fill_variant) != key \
                        and getattr(order, "variant", None):
                    continue
            sold_qty += fill.quantity or 0.0
            proceeds += (fill.price or 0.0) * (fill.quantity or 0.0) - network
        return {"sold_quantity": sold_qty, "realized_proceeds_sol": proceeds}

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
