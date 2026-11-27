"""Database schema — spec Part 18 (local SQLite research database).

Design notes
------------
* RAW OBSERVATIONS are stored separately from DERIVED METRICS, as Part 18
  requires. Raw observation tables: ``tokens``, ``token_events``,
  ``funding_events``, ``bundle_observations``, ``holder_snapshots``,
  ``authority_snapshots``, ``liquidity_snapshots``, ``market_observations``.
  Derived/interpreted tables: ``deployer_metrics``, ``feature_snapshots``,
  ``audit_results``, ``strategy_decisions`` and the paper-trading /
  backtesting / operations tables. Never overwrite a raw observation with a
  derived value.
* Unique constraints on transaction signatures and event identifiers
  (``token_events.signature``, ``token_events.event_id``,
  ``funding_events.signature``, ``paper_orders.client_order_id``) so a
  duplicate event can never create duplicate records.
* Indexes on mint address, creator wallet, slot, timestamp, strategy and
  trade status, per Part 18.
* PAPER TRADING ONLY: these tables record simulated orders/fills/trades.
  There is no wallet, key or signing concept anywhere in this schema.
"""
from __future__ import annotations

from sqlalchemy import (
    Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


def _ts(name="created_at"):
    return Column(name, DateTime(timezone=True), server_default=func.now(), index=True)


class Token(Base):
    __tablename__ = "tokens"
    id = Column(Integer, primary_key=True)
    mint = Column(String, nullable=False, unique=True, index=True)
    creator_wallet = Column(String, index=True)
    name = Column(String)
    symbol = Column(String)
    metadata_uri = Column(Text)
    creation_signature = Column(String, unique=True)
    slot = Column(Integer, index=True)
    block_time = Column(DateTime(timezone=True))
    status = Column(String, default="CREATED", index=True)
    source = Column(String)
    detected_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class TokenEvent(Base):
    __tablename__ = "token_events"
    __table_args__ = (UniqueConstraint("signature", name="uq_token_events_signature"),
                      UniqueConstraint("event_id", name="uq_token_events_event_id"))
    id = Column(Integer, primary_key=True)
    event_id = Column(String, nullable=False)
    mint = Column(String, index=True)
    signature = Column(String, nullable=False)
    event_type = Column(String, index=True)
    slot = Column(Integer, index=True)
    event_time = Column(DateTime(timezone=True))
    observed_at = Column(DateTime(timezone=True), index=True)
    # Phase 3 provenance: local processing time, kept SEPARATE from
    # observed_at (provider observation time) — the two were conflated
    # before (F-41). data_class: CONFIRMED / OBSERVED / RECONSTRUCTED /
    # INFERRED / UNKNOWN (ingestion/data_classification.py).
    processed_at = Column(DateTime(timezone=True))
    data_class = Column(String)
    source = Column(String)
    raw_payload = Column(Text)  # raw observation, stored before interpretation
    _ts_ = _ts()


class Creator(Base):
    __tablename__ = "creators"
    id = Column(Integer, primary_key=True)
    wallet = Column(String, nullable=False, unique=True, index=True)
    first_seen_at = Column(DateTime(timezone=True))
    last_seen_at = Column(DateTime(timezone=True))
    total_launches = Column(Integer, default=0)
    classification = Column(String)  # new / established / high-frequency / suspicious / insufficient-data
    _ts_ = _ts()


class DeployerMetric(Base):
    __tablename__ = "deployer_metrics"
    id = Column(Integer, primary_key=True)
    creator_wallet = Column(String, index=True)
    as_of = Column(DateTime(timezone=True), index=True)  # point-in-time: no future data
    launches_24h = Column(Integer)
    launches_7d = Column(Integer)
    historical_graduation_rate = Column(Float)
    historical_survival_rate = Column(Float)
    deployer_reputation_score = Column(Float)
    deployer_risk_score = Column(Float)
    developer_dump_probability = Column(Float)
    historical_insider_concentration = Column(Float)
    sample_size = Column(Integer)
    _ts_ = _ts()


class Wallet(Base):
    __tablename__ = "wallets"
    id = Column(Integer, primary_key=True)
    address = Column(String, nullable=False, unique=True, index=True)
    first_seen_at = Column(DateTime(timezone=True))
    last_seen_at = Column(DateTime(timezone=True))
    is_fresh = Column(Integer)  # boolean-ish; fresh is not automatically malicious
    reputation_score = Column(Float)
    _ts_ = _ts()


class WalletRelationship(Base):
    __tablename__ = "wallet_relationships"
    id = Column(Integer, primary_key=True)
    wallet_a = Column(String, index=True)
    wallet_b = Column(String, index=True)
    relationship_type = Column(String)  # e.g. shared_funding — "potentially related", never asserted identity
    signature = Column(String)
    evidence_source = Column(String)
    confidence = Column(Float)
    supporting_observations = Column(Integer, default=1)
    observed_at = Column(DateTime(timezone=True), index=True)
    # Phase 6: every relationship carries an explicit evidence class —
    # CONFIRMED LINK / STRONG INFERENCE / WEAK INFERENCE / UNKNOWN —
    # plus the full observation window (first/last seen). observed_at is
    # kept in sync with last_observed_at for backwards compatibility.
    classification = Column(String)
    first_observed_at = Column(DateTime(timezone=True))
    last_observed_at = Column(DateTime(timezone=True))
    _ts_ = _ts()


class FundingEvent(Base):
    __tablename__ = "funding_events"
    __table_args__ = (UniqueConstraint("signature", name="uq_funding_events_signature"),)
    id = Column(Integer, primary_key=True)
    signature = Column(String, nullable=False)
    from_wallet = Column(String, index=True)
    to_wallet = Column(String, index=True)
    amount_sol = Column(Float)
    slot = Column(Integer, index=True)
    observed_at = Column(DateTime(timezone=True), index=True)
    source = Column(String)
    _ts_ = _ts()


class BundleObservation(Base):
    __tablename__ = "bundle_observations"
    id = Column(Integer, primary_key=True)
    mint = Column(String, index=True)
    slot = Column(Integer, index=True)
    observed_grouping = Column(Text)   # actually observed transaction grouping (fact)
    inferred_relationship = Column(Text)  # inferred wallet relationship (kept separate from fact)
    bundle_wallet_count = Column(Integer)
    estimated_bundle_concentration = Column(Float)
    creator_initial_allocation = Column(Float)
    related_wallet_allocation = Column(Float)
    fresh_wallet_percentage = Column(Float)
    insider_sell_pressure = Column(Float)
    calculation_method = Column(Text)
    observed_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class HolderSnapshot(Base):
    __tablename__ = "holder_snapshots"
    id = Column(Integer, primary_key=True)
    mint = Column(String, index=True)
    slot = Column(Integer, index=True)
    holder_count = Column(Integer)
    top10_concentration_pct = Column(Float)
    developer_holdings_pct = Column(Float)
    snapshot_at = Column(DateTime(timezone=True), index=True)
    raw_payload = Column(Text)
    _ts_ = _ts()


class AuthoritySnapshot(Base):
    __tablename__ = "authority_snapshots"
    id = Column(Integer, primary_key=True)
    mint = Column(String, index=True)
    mint_authority = Column(String)    # revoked / active / unknown — unknown never counts as a pass
    freeze_authority = Column(String)
    snapshot_at = Column(DateTime(timezone=True), index=True)
    source = Column(String)
    _ts_ = _ts()


class LiquiditySnapshot(Base):
    __tablename__ = "liquidity_snapshots"
    id = Column(Integer, primary_key=True)
    mint = Column(String, index=True)
    pool_address = Column(String)
    liquidity_sol = Column(Float)
    locked_pct = Column(Float)
    burned_pct = Column(Float)
    pool_age_minutes = Column(Float)
    snapshot_at = Column(DateTime(timezone=True), index=True)
    source = Column(String)
    _ts_ = _ts()


class MarketObservation(Base):
    __tablename__ = "market_observations"
    id = Column(Integer, primary_key=True)
    mint = Column(String, index=True)
    slot = Column(Integer, index=True)
    mark_price = Column(Float)
    estimated_exit_price = Column(Float)  # accounts for size/impact; distinct from mark price
    market_cap = Column(Float)
    volume = Column(Float)
    # Phase 3: DexScreener buy/sell TRANSACTION COUNTS per window
    # (activity counts from the pair payload — never unique buyers,
    # which no free provider reports) + data classification.
    txns_h1_buys = Column(Integer)
    txns_h1_sells = Column(Integer)
    txns_h24_buys = Column(Integer)
    txns_h24_sells = Column(Integer)
    data_class = Column(String)
    observed_at = Column(DateTime(timezone=True), index=True)
    source = Column(String)
    _ts_ = _ts()


class MarketStateSnapshot(Base):
    """Point-in-time export of the runner's reconstructed market state.

    The paper executor prices positions against in-memory reconstructed
    curve/pool states (see runner/market_state.py); those states live only
    in the runner process. The runner periodically persists them here so
    read-only consumers (the dashboard) can price open positions with the
    exact same simulator math instead of showing blanks. All prices are
    SOL-denominated simulated values — paper trading only.
    """
    __tablename__ = "market_state_snapshots"
    id = Column(Integer, primary_key=True)
    mint = Column(String, index=True)
    venue = Column(String)  # "curve" | "pumpswap"
    virtual_sol = Column(Float)
    virtual_tokens = Column(Float)
    real_tokens_remaining = Column(Float)
    sol_reserve = Column(Float)
    token_reserve = Column(Float)
    spot_price_sol = Column(Float)
    seed_source = Column(String)
    # Phase 3: snapshots are RECONSTRUCTED model state, never
    # measurements; last_observation_at is when the state last absorbed
    # a real observation — the basis for staleness, so a stale state is
    # never silently presented as current.
    data_class = Column(String)
    last_observation_at = Column(DateTime(timezone=True))
    exported_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class CurveStateUpdate(Base):
    """One real-time bonding-curve state update from the Solana
    websocket ``accountSubscribe`` stream (ingestion/curve_stream.py,
    data-pipeline programme 2026-11-26).

    RAW OBSERVATION table: the account data is chain state read
    directly (data_class CONFIRMED), stamped with the slot it was
    observed at and our local receipt time. Before this stream, curve
    state existed only as an in-memory reconstruction rescaled by
    ~74 s DexScreener polls; these rows are the durable record that
    the real-time path delivered, and the basis for before/after
    latency measurement. Values are in whole units (SOL / tokens),
    matching execution.bonding_curve_simulator.CurveState.
    """
    __tablename__ = "curve_state_updates"
    id = Column(Integer, primary_key=True)
    mint = Column(String, nullable=False, index=True)
    account = Column(String, index=True)  # bonding-curve account address
    slot = Column(Integer, index=True)
    virtual_sol = Column(Float)
    virtual_tokens = Column(Float)
    real_tokens_remaining = Column(Float)
    spot_price_sol = Column(Float)
    complete = Column(Integer)  # 1 when the curve reports complete (graduated)
    source = Column(String)
    data_class = Column(String)
    received_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class FeatureSnapshot(Base):
    __tablename__ = "feature_snapshots"
    id = Column(Integer, primary_key=True)
    mint = Column(String, index=True)
    features_json = Column(Text)       # raw features as available at decision time
    feature_available_at = Column(DateTime(timezone=True), index=True)
    model_version = Column(String)
    launch_score = Column(Float)
    _ts_ = _ts()


class AuditResult(Base):
    __tablename__ = "audit_results"
    id = Column(Integer, primary_key=True)
    mint = Column(String, index=True)
    check_name = Column(String, index=True)  # one of the eight layers
    status = Column(String)                  # PASS / WARNING / FAIL / UNKNOWN
    overall_classification = Column(String)  # SAFE_FOR_RESEARCH / WARNING / HIGH_RISK / REJECTED / INSUFFICIENT_DATA
    evidence = Column(Text)
    audited_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class StrategyDecision(Base):
    __tablename__ = "strategy_decisions"
    id = Column(Integer, primary_key=True)
    strategy = Column(String, index=True)
    mint = Column(String, index=True)
    decision = Column(String)  # BUY / WAIT / REJECT / EXIT / HOLD
    reason = Column(Text)
    confidence = Column(Float)
    decided_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class PaperPosition(Base):
    __tablename__ = "paper_positions"
    id = Column(Integer, primary_key=True)
    strategy = Column(String, index=True)
    mint = Column(String, index=True)
    status = Column(String, default="OPEN", index=True)  # trade status
    quantity = Column(Float)
    entry_price = Column(Float)
    opened_at = Column(DateTime(timezone=True), index=True)
    closed_at = Column(DateTime(timezone=True))
    # Phase 7 (additive, nullable — see backend/database/migrations.py):
    # variant = strategy variant that opened the position (F-63 variant-
    # independent portfolios; NULL on pre-Phase-7 rows = unattributed,
    # resolved to the documented legacy portfolio at restore time).
    # peak_price / sold_half_at_2x / cost_basis_sol = exit-manager
    # bookkeeping persisted so a restart does not reset it (F-35);
    # NULL on pre-Phase-7 rows = documented approximation at restore.
    # exit_stale / exit_stale_at / exit_stale_age_seconds = recorded,
    # queryable staleness fact for exit evaluation (F-34); NULL/false
    # until the exit sweep flags the position.
    variant = Column(String, index=True)
    peak_price = Column(Float)
    sold_half_at_2x = Column(Integer)  # boolean-ish
    cost_basis_sol = Column(Float)
    # Dynamic exits (additive, nullable — see
    # backend/database/migrations.py): peak_at = when the current
    # peak_price was set (DYNAMIC_EXIT_DESIGN.md §1/§3; NULL on
    # pre-dynamic rows = the documented restore fallback);
    # dynamic_harvested = the dynamic variant's one-shot partial
    # harvest has filled (F-08 confirm discipline).
    peak_at = Column(DateTime(timezone=True))
    dynamic_harvested = Column(Integer)  # boolean-ish
    exit_stale = Column(Integer)  # boolean-ish
    exit_stale_at = Column(DateTime(timezone=True))
    exit_stale_age_seconds = Column(Float)
    _ts_ = _ts()


class PaperOrder(Base):
    __tablename__ = "paper_orders"
    __table_args__ = (UniqueConstraint("client_order_id", name="uq_paper_orders_client_order_id"),)
    id = Column(Integer, primary_key=True)
    client_order_id = Column(String, nullable=False)  # duplicate-order prevention
    strategy = Column(String, index=True)
    mint = Column(String, index=True)
    # Phase 7 (additive, nullable): variant that originated the order
    # (F-63); NULL on pre-Phase-7 rows.
    variant = Column(String, index=True)
    side = Column(String)  # BUY / SELL (simulated only)
    status = Column(String, default="PENDING", index=True)
    requested_amount_sol = Column(Float)
    ordered_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class PaperFill(Base):
    __tablename__ = "paper_fills"
    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("paper_orders.id"), index=True)
    strategy = Column(String, index=True)
    mint = Column(String, index=True)
    price = Column(Float)
    quantity = Column(Float)
    fee_sol = Column(Float)
    slippage_pct = Column(Float)
    filled_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class PaperTrade(Base):
    __tablename__ = "paper_trades"
    id = Column(Integer, primary_key=True)
    strategy = Column(String, index=True)
    mint = Column(String, index=True)
    status = Column(String, default="OPEN", index=True)  # trade status
    # Phase 7 (additive, nullable): variant that opened the trade (F-63);
    # NULL on pre-Phase-7 rows.
    variant = Column(String, index=True)
    entry_price = Column(Float)
    exit_price = Column(Float)
    net_pnl_sol = Column(Float)
    opened_at = Column(DateTime(timezone=True), index=True)
    closed_at = Column(DateTime(timezone=True))
    _ts_ = _ts()


class TradeJournal(Base):
    __tablename__ = "trade_journal"
    id = Column(Integer, primary_key=True)
    trade_id = Column(Integer, ForeignKey("paper_trades.id"), index=True)
    strategy = Column(String, index=True)
    mint = Column(String, index=True)
    entry_context = Column(Text)   # what was known at entry, filters passed/failed
    outcome_notes = Column(Text)
    net_realized_simulated_sol = Column(Float)
    journaled_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class BacktestRun(Base):
    __tablename__ = "backtest_runs"
    id = Column(Integer, primary_key=True)
    strategy = Column(String, index=True)
    config_json = Column(Text)
    dataset_range = Column(String)
    status = Column(String, default="CREATED", index=True)
    started_at = Column(DateTime(timezone=True), index=True)
    finished_at = Column(DateTime(timezone=True))
    _ts_ = _ts()


class BacktestResult(Base):
    __tablename__ = "backtest_results"
    id = Column(Integer, primary_key=True)
    run_id = Column(Integer, ForeignKey("backtest_runs.id"), index=True)
    strategy = Column(String, index=True)
    split = Column(String)  # training / validation / test (untouched holdout)
    trade_count = Column(Integer)
    win_rate = Column(Float)
    net_expectancy = Column(Float)
    profit_factor = Column(Float)
    max_drawdown = Column(Float)
    net_pnl_sol = Column(Float)
    _ts_ = _ts()


class ExperimentConfig(Base):
    __tablename__ = "experiment_configs"
    id = Column(Integer, primary_key=True)
    name = Column(String, unique=True, index=True)
    strategy = Column(String, index=True)
    parameters_json = Column(Text)
    version = Column(String)
    approved = Column(Integer, default=0)  # changes require human approval + versioning
    _ts_ = _ts()


class SystemHealth(Base):
    __tablename__ = "system_health"
    id = Column(Integer, primary_key=True)
    component = Column(String, index=True)
    status = Column(String)  # Running / Stopped / Degraded / Error
    last_heartbeat = Column(DateTime(timezone=True), index=True)
    detail = Column(Text)
    _ts_ = _ts()


class ProviderHealth(Base):
    __tablename__ = "provider_health"
    id = Column(Integer, primary_key=True)
    provider = Column(String, index=True)
    status = Column(String)
    last_success_at = Column(DateTime(timezone=True), index=True)
    detail = Column(Text)
    _ts_ = _ts()


class AgentActivity(Base):
    __tablename__ = "agent_activity"
    id = Column(Integer, primary_key=True)
    agent = Column(String, index=True)  # SCANNER / INTELLIGENCE / AUDITOR / ANALYST / BRAIN / EXECUTOR / RISK
    action = Column(String)
    detail = Column(Text)
    acted_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True)
    actor = Column(String, index=True)
    action = Column(String, index=True)
    detail = Column(Text)
    logged_at = Column(DateTime(timezone=True), index=True)
    _ts_ = _ts()


# Composite indexes explicitly required by Part 18 (mint / creator / slot /
# timestamp / strategy / trade status are also covered by column indexes above).
Index("ix_tokens_mint_slot", Token.mint, Token.slot)
Index("ix_paper_trades_strategy_status", PaperTrade.strategy, PaperTrade.status)

ALL_TABLES = sorted(Base.metadata.tables.keys())
