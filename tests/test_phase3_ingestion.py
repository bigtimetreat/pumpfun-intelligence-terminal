"""Phase 3 data-ingestion tests.

Covers:
* Data classification rules (CONFIRMED / OBSERVED / RECONSTRUCTED /
  INFERRED / UNKNOWN) for events and observations.
* Event provenance at persistence (F-41): provider observation time
  and local processing time stored separately; migrations included.
* Additive schema migration (ensure_added_columns) — idempotent,
  works on a pre-Phase-3 database.
* Bounded priority queue: priority ordering + receipt/processing
  timestamps flowing from the receive loop to the stored row.
* F-59: PumpPortal health "ok" is re-asserted on data delivery,
  throttled — not only at connect/subscribe.
* Trade-log classifier for the Solana fallback stream (counting
  prototype; trades are never attributed from logs).
* DexScreener txn-count extraction (counts, never unique buyers) and
  classified observation storage.
* Reconstructed-state staleness (age / is_stale / export labelling).
* ingestion_quality measurements on a seeded database.

Synthetic fixtures only: no network, no real PumpPortal connection,
tmp DBs only.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.database.migrations import ensure_added_columns
from backend.database.schema import (
    Base, MarketObservation, PaperPosition, Token, TokenEvent,
)
from ingestion.data_classification import (
    CONFIRMED, OBSERVED, RECONSTRUCTED, UNKNOWN,
    classify_market_observation, classify_token_event,
)
from ingestion.data_quality import ingestion_quality
from ingestion.historical_collector import (
    HistoricalCollector, parse_market_observation,
)
from ingestion.provider_manager import ProviderManager
from ingestion.pumpfun_listener import PumpFunListener, payload_priority
from ingestion.transaction_parser import (
    MigrationRecord, TokenCreated, is_pump_trade_logs,
    persist_migration, persist_token_created,
)
from runner.market_state import ReconstructedStateProvider

UTC = timezone.utc


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'p3.db'}")
    Base.metadata.create_all(bind=engine)
    ensure_added_columns(engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


@pytest.fixture()
def manager(factory):
    return ProviderManager(session_factory=factory, providers_config={})


# ----------------------------------------------------------------------
# Classification rules
# ----------------------------------------------------------------------

def test_classify_token_event_rules():
    # Decoded from a fetched transaction -> chain-verified.
    assert classify_token_event(
        "solana_rpc_ws", "CREATE", mint_known=True, has_chain_time=True,
        decoded_from_transaction=True) == CONFIRMED
    # Log-only stub (tx fetch failed) -> observed, not confirmed.
    assert classify_token_event(
        "solana_rpc_ws", "CREATE", mint_known=False) == OBSERVED
    # Provider-reported (PumpPortal / DexScreener) -> observed.
    assert classify_token_event("pumpportal", "CREATE") == OBSERVED
    assert classify_token_event("pumpportal", "MIGRATION") == OBSERVED
    assert classify_token_event("dexscreener", "MIGRATION") == OBSERVED
    # Unknown source -> UNKNOWN, never upgraded by optimism.
    assert classify_token_event("mystery", "CREATE") == UNKNOWN
    assert classify_token_event(None, "CREATE") == UNKNOWN


def test_classify_market_observation_rules():
    assert classify_market_observation("dexscreener") == OBSERVED
    assert classify_market_observation("mystery") == UNKNOWN


# ----------------------------------------------------------------------
# Additive migration: idempotent, upgrades a pre-Phase-3 database
# ----------------------------------------------------------------------

def test_ensure_added_columns_upgrades_old_schema(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE token_events (id INTEGER PRIMARY KEY, "
            "signature VARCHAR)"))
        conn.execute(text(
            "CREATE TABLE market_observations (id INTEGER PRIMARY KEY)"))
        conn.execute(text(
            "CREATE TABLE market_state_snapshots (id INTEGER PRIMARY KEY)"))
    added = ensure_added_columns(engine)
    assert "token_events.processed_at" in added
    assert "token_events.data_class" in added
    assert "market_observations.txns_h24_buys" in added
    assert "market_state_snapshots.last_observation_at" in added
    # Second run is a no-op (idempotent).
    assert ensure_added_columns(engine) == []
    engine.dispose()


# ----------------------------------------------------------------------
# Provenance at persistence (F-41)
# ----------------------------------------------------------------------

def _one_event(factory):
    session = factory()
    try:
        return session.query(TokenEvent).one()
    finally:
        session.close()


def test_persist_pumpportal_create_provenance_and_class(factory):
    observed = datetime(2026, 11, 26, 10, 0, 0, tzinfo=UTC)
    processed = datetime(2026, 11, 26, 10, 0, 2, tzinfo=UTC)
    record = TokenCreated(
        mint="MintA", signature="sigA", source="pumpportal",
        event_type="CREATE",
        provider_observation_time=observed,
        local_processing_time=processed,
    )
    assert persist_token_created(factory, record) is True
    event = _one_event(factory)
    # Observation and processing times are stored SEPARATELY.
    assert event.observed_at.replace(tzinfo=UTC) == observed
    assert event.processed_at.replace(tzinfo=UTC) == processed
    # PumpPortal reports are OBSERVED, and carry no chain time.
    assert event.data_class == OBSERVED
    assert event.event_time is None


def test_persist_solana_decoded_create_is_confirmed(factory):
    block_time = datetime(2026, 11, 26, 9, 59, 58, tzinfo=UTC)
    record = TokenCreated(
        mint="MintB", signature="sigB", source="solana_rpc_ws",
        event_type="CREATE", slot=12345, event_time=block_time,
        provider_observation_time=datetime(2026, 11, 26, 10, 0, 1, tzinfo=UTC),
        local_processing_time=datetime(2026, 11, 26, 10, 0, 3, tzinfo=UTC),
    )
    assert persist_token_created(factory, record) is True
    event = _one_event(factory)
    assert event.data_class == CONFIRMED
    assert event.slot == 12345


def test_persist_solana_stub_is_observed_not_confirmed(factory):
    record = TokenCreated(
        mint=None, signature="sigC", source="solana_rpc_ws",
        event_type="CREATE",
        provider_observation_time=datetime(2026, 11, 26, 10, 0, 1, tzinfo=UTC),
        local_processing_time=datetime(2026, 11, 26, 10, 0, 3, tzinfo=UTC),
    )
    assert persist_token_created(factory, record) is True
    event = _one_event(factory)
    assert event.data_class == OBSERVED
    assert event.mint is None  # never guessed


def test_persist_migration_provenance_and_class(factory):
    processed = datetime(2026, 11, 26, 10, 5, 0, tzinfo=UTC)
    record = MigrationRecord(
        mint="MintA", signature="sigM", source="pumpportal",
        provider_observation_time=datetime(2026, 11, 26, 10, 4, 59, tzinfo=UTC),
        local_processing_time=processed,
    )
    assert persist_migration(factory, record) is True
    event = _one_event(factory)
    assert event.event_type == "MIGRATION"
    assert event.data_class == OBSERVED
    assert event.processed_at.replace(tzinfo=UTC) == processed


def test_listener_passes_receipt_and_processing_times(factory, manager):
    listener = PumpFunListener(manager, factory)
    receipt = datetime(2026, 11, 26, 11, 0, 0, tzinfo=UTC)
    processing = datetime(2026, 11, 26, 11, 0, 1, tzinfo=UTC)
    listener.handle_pumpportal_payload(
        {"txType": "create", "signature": "sigQ", "mint": "MintQ",
         "traderPublicKey": "CreatorQ", "name": "Q", "symbol": "Q"},
        provider_observation_time=receipt,
        local_processing_time=processing,
    )
    event = _one_event(factory)
    assert event.observed_at.replace(tzinfo=UTC) == receipt
    assert event.processed_at.replace(tzinfo=UTC) == processing


# ----------------------------------------------------------------------
# Bounded priority queue
# ----------------------------------------------------------------------

def test_payload_priority_ordering():
    assert payload_priority({"txType": "create"}) == 0
    assert payload_priority({"txType": "migrate"}) == 1
    assert payload_priority({"txType": "complete"}) == 1
    assert payload_priority({"message": "subscribed"}) == 2
    assert payload_priority({}) == 2


def test_queue_worker_processes_creates_before_migrations(factory, manager):
    listener = PumpFunListener(manager, factory)
    handled = []
    listener.handle_pumpportal_payload = (  # type: ignore[method-assign]
        lambda payload, **kw: handled.append(payload.get("txType")))
    queue: asyncio.PriorityQueue = asyncio.PriorityQueue(maxsize=10)

    async def main():
        # Enqueued migration-first; the create must be handled first.
        await queue.put((1, 1, {"txType": "migrate"}, None))
        await queue.put((0, 2, {"txType": "create"}, None))
        worker = asyncio.ensure_future(listener._queue_worker(queue))
        for _ in range(100):
            if len(handled) == 2:
                break
            await asyncio.sleep(0.01)
        worker.cancel()
        try:
            await worker
        except (asyncio.CancelledError, Exception):
            pass

    asyncio.run(main())
    assert handled == ["create", "migrate"]


# ----------------------------------------------------------------------
# F-59: delivery-backed PumpPortal health, throttled
# ----------------------------------------------------------------------

def test_note_message_records_delivery_health_throttled(factory):
    class _RecordingManager:
        def __init__(self):
            self.successes = []

        def record_success(self, provider, detail=None):
            self.successes.append((provider, detail))
            return True

    recording = _RecordingManager()
    listener = PumpFunListener(recording, factory,
                               delivery_health_interval_seconds=3600.0)
    listener._note_message()
    listener._note_message()
    listener._note_message()
    assert len(recording.successes) == 1  # throttled to one row
    provider, detail = recording.successes[0]
    assert provider == "pumpportal"
    assert "data flowing" in detail
    # After the interval, delivery re-asserts health.
    listener._last_delivery_health_wall = 0.0
    listener._note_message()
    assert len(recording.successes) == 2
    assert listener.stats["messages_received"] == 4


# ----------------------------------------------------------------------
# Trade-log classifier (fallback stream prototype)
# ----------------------------------------------------------------------

_PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"


def test_is_pump_trade_logs():
    buy_logs = [
        f"Program {_PUMP} invoke [1]",
        "Program log: Instruction: Buy",
        f"Program {_PUMP} success",
    ]
    assert is_pump_trade_logs(buy_logs) is True
    sell_logs = [
        f"Program {_PUMP} invoke [1]",
        "Program log: Instruction: Sell",
    ]
    assert is_pump_trade_logs(sell_logs) is True
    create_logs = [
        f"Program {_PUMP} invoke [1]",
        "Program log: Instruction: CreateV2",
    ]
    assert is_pump_trade_logs(create_logs) is False
    # A buy from another program is not a pump.fun trade.
    other = ["Program TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA invoke [1]",
             "Program log: Instruction: Buy"]
    assert is_pump_trade_logs(other) is False
    assert is_pump_trade_logs(None) is False
    assert is_pump_trade_logs("not-a-list") is False


# ----------------------------------------------------------------------
# DexScreener txn counts: extracted as counts, stored classified
# ----------------------------------------------------------------------

def _dex_payload():
    return {"pairs": [{
        "chainId": "solana", "dexId": "pumpswap",
        "baseToken": {"address": "MintD"},
        "priceUsd": "0.001", "marketCap": 12345,
        "volume": {"h24": 999.0},
        "liquidity": {"usd": 5000},
        "txns": {"h1": {"buys": 12, "sells": 3},
                 "h24": {"buys": 100, "sells": 40},
                 "m5": {"buys": 1, "sells": 0}},
    }]}


def test_parse_market_observation_extracts_txn_counts():
    obs = parse_market_observation(_dex_payload(), "MintD")
    assert obs["txns_h1_buys"] == 12
    assert obs["txns_h1_sells"] == 3
    assert obs["txns_h24_buys"] == 100
    assert obs["txns_h24_sells"] == 40


def test_parse_market_observation_missing_txns_stay_none():
    payload = _dex_payload()
    del payload["pairs"][0]["txns"]
    obs = parse_market_observation(payload, "MintD")
    assert obs["txns_h1_buys"] is None
    assert obs["txns_h24_sells"] is None


def test_store_observation_persists_txns_and_class(factory, manager):
    collector = HistoricalCollector(manager, factory)
    obs = parse_market_observation(_dex_payload(), "MintD")
    collector.store_observation(obs)
    session = factory()
    try:
        row = session.query(MarketObservation).one()
        assert row.txns_h24_buys == 100
        assert row.data_class == OBSERVED
    finally:
        session.close()


# ----------------------------------------------------------------------
# Reconstructed state: staleness + export labelling
# ----------------------------------------------------------------------

def test_market_state_staleness_and_export_class():
    provider = ReconstructedStateProvider()
    provider.seed_create("MintS", {})
    # No observation ever: age unknown, stale by definition.
    assert provider.observation_age_seconds("MintS") is None
    assert provider.is_stale("MintS", 300) is True
    t0 = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)
    provider.apply_observation("MintS", 1.0, observed_at=t0)
    provider.apply_observation("MintS", 1.21, observed_at=t0)
    age = provider.observation_age_seconds(
        "MintS", now=t0 + timedelta(seconds=120))
    assert age == 120.0
    assert provider.is_stale("MintS", 300, now=t0 + timedelta(seconds=120)) is False
    assert provider.is_stale("MintS", 60, now=t0 + timedelta(seconds=120)) is True
    exported = provider.export_state("MintS")
    assert exported["data_class"] == RECONSTRUCTED
    assert exported["last_observation_at"] is not None


# ----------------------------------------------------------------------
# ingestion_quality measurements
# ----------------------------------------------------------------------

def test_ingestion_quality_measurements(factory):
    session = factory()
    try:
        session.add(Token(mint="MintQ1", status="CREATED"))
        session.add(PaperPosition(strategy="s", mint="MintQ1",
                                  status="OPEN"))
        base = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)
        for i, (slot, cls) in enumerate([(10, CONFIRMED), (12, OBSERVED),
                                         (11, OBSERVED)]):
            session.add(TokenEvent(
                event_id=f"e{i}", mint="MintQ1", signature=f"sig{i}",
                event_type="CREATE", slot=slot,
                event_time=base, observed_at=base + timedelta(seconds=2),
                processed_at=base + timedelta(seconds=3),
                data_class=cls, source="solana_rpc_ws"))
        session.commit()
    finally:
        session.close()

    quality = ingestion_quality(
        factory, now=datetime(2026, 11, 26, 13, 0, 0, tzinfo=UTC))
    assert quality["events_total"] == 3
    assert quality["events_by_data_class"][CONFIRMED] == 1
    assert quality["provenance_completeness"]["slot_pct"] == 100.0
    assert quality["provider_latency_seconds"]["n"] == 3
    assert quality["processing_delay_seconds"]["p50"] == 1.0
    # Slot 11 arriving after slot 12 (by id order) is one regression.
    assert quality["out_of_order_events"] == 1
    # Open position with no market observation at all.
    staleness = quality["open_position_observation_staleness"]
    assert staleness["open_mints"] == 1
    assert staleness["no_observation"] == 1
    assert quality["slot_coverage_pct"] == 0.0  # token row has no slot
