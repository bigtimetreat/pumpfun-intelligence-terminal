"""Phase 2 ingestion tests — synthetic fixtures only, no network.

Covers:
* PumpPortal create-message parsing extracts fields correctly.
* Solana logsSubscribe notification parsing + getTransaction decoding
  (create instruction data carries name/symbol/uri; mint and creator are
  account keys).
* A duplicate signature does not create a duplicate row.
* Missing fields become None, never invented values.
* The provider manager refuses a second PumpPortal connection.
* Migration handling advances token progression to GRADUATED /
  PUMPSWAP_ACTIVE.
* DexScreener payload parsing keeps absent values as None.
"""
import struct

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import Base, MarketObservation, Token, TokenEvent
from ingestion.historical_collector import parse_market_observation
from ingestion.provider_manager import ProviderManager
from ingestion.pumpfun_listener import PumpFunListener
from ingestion.pumpswap_listener import PumpSwapListener
from ingestion.transaction_parser import (
    CREATE_DISCRIMINATOR, PUMP_PROGRAM_ID, b58encode,
    parse_pumpportal_message, parse_pumpportal_migration,
    parse_solana_logs_notification, parse_solana_transaction,
    persist_token_created,
)

CREATOR = "CreatorWa11et1111111111111111111111111111111"
MINT = "MintAddress1111111111111111111111111111111111"
BONDING_CURVE = "BondingCurve11111111111111111111111111111111"


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ingest.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield factory
    engine.dispose()


@pytest.fixture()
def manager(session_factory):
    return ProviderManager(session_factory=session_factory, providers_config={})


# ---------------------------------------------------------------------------
# Fixtures: recorded-style payloads
# ---------------------------------------------------------------------------

PUMPPORTAL_CREATE = {
    "signature": "ppSigCreate111",
    "mint": MINT,
    "traderPublicKey": CREATOR,
    "txType": "create",
    "initialBuy": 1250000000,
    "solAmount": 1.25,
    "bondingCurveKey": BONDING_CURVE,
    "vTokensInBondingCurve": 793100000000000,
    "vSolInBondingCurve": 30.0,
    "marketCapSol": 27.5,
    "name": "Test Rocket",
    "symbol": "TRKT",
    "uri": "https://ipfs.io/ipfs/QmTestRocket",
    "pool": "pump",
}

SOLANA_LOGS_NOTIFICATION = {
    "jsonrpc": "2.0",
    "method": "logsNotification",
    "params": {
        "result": {
            "context": {"slot": 301234567},
            "value": {
                "signature": "solSigCreate222",
                "err": None,
                "logs": [
                    f"Program {PUMP_PROGRAM_ID} invoke [1]",
                    "Program log: Instruction: Create",
                    "Program log: CreateIdempotent",
                    f"Program {PUMP_PROGRAM_ID} success",
                ],
            },
        },
        "subscription": 42,
    },
}


def _borsh_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def make_create_instruction_data(name="Sol Rocket", symbol="SRKT",
                                 uri="https://ipfs.io/ipfs/QmSolRocket") -> str:
    data = (
        CREATE_DISCRIMINATOR
        + _borsh_string(name)
        + _borsh_string(symbol)
        + _borsh_string(uri)
        + bytes(32)  # trailing creator pubkey arg on newer variants
    )
    return b58encode(data)


def make_solana_transaction() -> dict:
    """A getTransaction (json) result for a pump.fun create."""
    account_keys = [
        CREATOR,          # 0 fee payer / user
        MINT,             # 1 mint
        "MintAuthority111111111111111111111111111111",
        BONDING_CURVE,
        "AssociatedBondingCurve1111111111111111111111",
        "GlobalConfig11111111111111111111111111111111",
        "MplTokenMetadata111111111111111111111111111",
        "Metadata111111111111111111111111111111111111",
        "SystemProgram111111111111111111111111111111",
        "TokenProgram1111111111111111111111111111111",
    ]
    # pump.fun create account order: mint, mintAuthority, bondingCurve,
    # associatedBondingCurve, global, mplTokenMetadata, metadata, user, ...
    accounts = [1, 2, 3, 4, 5, 6, 7, 0, 8, 9]
    return {
        "slot": 301234567,
        "blockTime": 1732464000,
        "transaction": {
            "signatures": ["solSigCreate222"],
            "message": {
                "accountKeys": account_keys,
                "instructions": [
                    {
                        "programId": PUMP_PROGRAM_ID,
                        "accounts": accounts,
                        "data": make_create_instruction_data(),
                    }
                ],
            },
        },
        "meta": {"err": None, "innerInstructions": []},
    }


# ---------------------------------------------------------------------------
# PumpPortal parsing
# ---------------------------------------------------------------------------

def test_pumpportal_create_parsing():
    record = parse_pumpportal_message(PUMPPORTAL_CREATE)
    assert record is not None
    assert record.mint == MINT
    assert record.creator_wallet == CREATOR
    assert record.name == "Test Rocket"
    assert record.symbol == "TRKT"
    assert record.metadata_uri == "https://ipfs.io/ipfs/QmTestRocket"
    assert record.signature == "ppSigCreate111"
    assert record.bonding_curve_key == BONDING_CURVE
    assert record.source == "pumpportal"
    # Simulator timestamps are never fabricated by ingestion.
    assert record.decision_time is None
    assert record.submission_time is None
    assert record.landing_time is None
    assert record.provider_observation_time is not None
    assert record.local_processing_time is not None


def test_pumpportal_non_create_returns_none():
    assert parse_pumpportal_message({"txType": "buy", "mint": MINT}) is None
    assert parse_pumpportal_message({"message": "subscribed"}) is None


def test_pumpportal_missing_fields_become_none():
    record = parse_pumpportal_message({"txType": "create", "signature": "sigX"})
    assert record is not None
    assert record.mint is None
    assert record.creator_wallet is None
    assert record.name is None
    assert record.symbol is None
    assert record.metadata_uri is None


# ---------------------------------------------------------------------------
# Solana fallback parsing
# ---------------------------------------------------------------------------

def test_solana_logs_notification_parsing():
    stub = parse_solana_logs_notification(SOLANA_LOGS_NOTIFICATION)
    assert stub is not None
    assert stub.signature == "solSigCreate222"
    assert stub.slot == 301234567
    assert stub.source == "solana_rpc_ws"
    # Not yet decoded: fields stay None rather than being guessed.
    assert stub.mint is None
    assert stub.name is None


def test_solana_logs_notification_ignores_buys():
    payload = {
        "jsonrpc": "2.0", "method": "logsNotification",
        "params": {"result": {"context": {"slot": 1}, "value": {
            "signature": "buySig", "err": None,
            "logs": [f"Program {PUMP_PROGRAM_ID} invoke [1]",
                     "Program log: Instruction: Buy"],
        }}, "subscription": 1},
    }
    assert parse_solana_logs_notification(payload) is None


def test_solana_transaction_decoding():
    record = parse_solana_transaction(
        make_solana_transaction(), signature="solSigCreate222"
    )
    assert record is not None
    assert record.mint == MINT
    assert record.creator_wallet == CREATOR
    assert record.name == "Sol Rocket"
    assert record.symbol == "SRKT"
    assert record.metadata_uri == "https://ipfs.io/ipfs/QmSolRocket"
    assert record.slot == 301234567
    assert record.slot_time is not None
    assert record.event_time == record.slot_time


def test_solana_logs_notification_rejects_ata_create_false_positive():
    """Live-observed false positive: a swap whose logs contain
    'Instruction: CreateAtaWithCloseAuthority' is NOT a token creation."""
    payload = {
        "jsonrpc": "2.0", "method": "logsNotification",
        "params": {"result": {"context": {"slot": 9}, "value": {
            "signature": "swapSig", "err": None,
            "logs": [
                f"Program {PUMP_PROGRAM_ID} invoke [1]",
                "Program log: Instruction: BuyExactQuoteInV3",
                "Program log: Instruction: CreateAtaWithCloseAuthority",
            ],
        }}, "subscription": 1},
    }
    assert parse_solana_logs_notification(payload) is None


def make_solana_transaction_v0() -> dict:
    """A versioned (v0) getTransaction result, mirroring live mainnet
    creates: instructions reference accounts by programIdIndex, the mint
    (vanity 'pump' suffix) sits deep in the create_v2 account list, and
    meta carries loadedAddresses + postTokenBalances."""
    from ingestion.transaction_parser import CREATE_V2_DISCRIMINATOR
    real_mint = "FFXtjuyoeMhKT8yCpXdDwee9yftW9u71zggWxQgBpump"
    other_mint = "8d9VynVnNUNpvCu4jcxnuuswq8xhoYA5c7y4kKkyfQqD"
    account_keys = [CREATOR, other_mint, "SomeAccount111111111111111111111111111111"]
    data = (
        CREATE_V2_DISCRIMINATOR
        + _borsh_string("Lets Get Rich")
        + _borsh_string("LGR")
        + _borsh_string("https://ipfs.io/ipfs/QmLetsGetRich")
        + bytes(32)
    )
    return {
        "slot": 301234999,
        "blockTime": 1732464100,
        "transaction": {
            "signatures": ["solSigCreate333"],
            "message": {
                "accountKeys": account_keys,
                "instructions": [
                    {   # combined keys: 0 creator, 1 other_mint, 2 other,
                        # 3 pump program (loaded), 4 real_mint (loaded)
                        "programIdIndex": 3,
                        "accounts": [1, 0, 4, 3],
                        "data": b58encode(data),
                    }
                ],
            },
        },
        "meta": {
            "err": None,
            "innerInstructions": [],
            "loadedAddresses": {"writable": [], "readonly": [PUMP_PROGRAM_ID, real_mint]},
            "postTokenBalances": [
                {"accountIndex": 1, "mint": other_mint, "owner": CREATOR},
                {"accountIndex": 4, "mint": real_mint, "owner": CREATOR},
            ],
        },
    }


def test_solana_transaction_v0_decoding():
    record = parse_solana_transaction(
        make_solana_transaction_v0(), signature="solSigCreate333"
    )
    assert record is not None
    # The created mint is the 'pump'-suffixed post-balance mint, not the
    # first instruction account (an unrelated token in this layout).
    assert record.mint == "FFXtjuyoeMhKT8yCpXdDwee9yftW9u71zggWxQgBpump"
    assert record.creator_wallet == CREATOR
    assert record.name == "Lets Get Rich"
    assert record.symbol == "LGR"
    assert record.metadata_uri == "https://ipfs.io/ipfs/QmLetsGetRich"


def test_solana_transaction_undecodable_data_stays_none():
    """Data that is not a create instruction (no create discriminator)
    must not be misread as one: every interpreted field stays None."""
    tx = make_solana_transaction()
    tx["transaction"]["message"]["instructions"][0]["data"] = b58encode(b"\x01\x02\x03")
    record = parse_solana_transaction(tx, signature="solSigCreate222")
    assert record is not None
    assert record.name is None
    assert record.symbol is None
    assert record.metadata_uri is None
    assert record.mint is None
    assert record.creator_wallet is None


# ---------------------------------------------------------------------------
# Persistence: dedupe + raw storage
# ---------------------------------------------------------------------------

def test_persist_and_duplicate_signature(session_factory):
    record = parse_pumpportal_message(PUMPPORTAL_CREATE)
    assert persist_token_created(session_factory, record) is True
    # Same signature again (e.g. reconnect replay) -> duplicate, no new rows.
    again = parse_pumpportal_message(PUMPPORTAL_CREATE)
    assert persist_token_created(session_factory, again) is False

    session = session_factory()
    try:
        assert session.query(TokenEvent).count() == 1
        assert session.query(Token).count() == 1
        event = session.query(TokenEvent).one()
        assert event.source == "pumpportal"
        assert event.raw_payload is not None and "ppSigCreate111" in event.raw_payload
        token = session.query(Token).one()
        assert token.status == "CREATED"
        assert token.name == "Test Rocket"
    finally:
        session.close()


def test_listener_duplicate_counting(session_factory, manager):
    listener = PumpFunListener(manager, session_factory)
    listener.handle_pumpportal_payload(PUMPPORTAL_CREATE)
    listener.handle_pumpportal_payload(PUMPPORTAL_CREATE)
    assert listener.stats["creates_captured"] == 1
    assert listener.stats["duplicates"] == 1


# ---------------------------------------------------------------------------
# Provider manager: single PumpPortal connection rule
# ---------------------------------------------------------------------------

def test_provider_manager_refuses_second_pumpportal_connection(manager):
    ProviderManager.release_pumpportal_slot()
    try:
        assert ProviderManager.acquire_pumpportal_slot() is True
        # Second acquisition — by any manager instance — is refused.
        assert ProviderManager.acquire_pumpportal_slot() is False
        other = ProviderManager(session_factory=manager.session_factory,
                                providers_config={})
        assert other.acquire_pumpportal_slot() is False
        assert ProviderManager.pumpportal_slot_taken() is True
    finally:
        ProviderManager.release_pumpportal_slot()
    assert ProviderManager.acquire_pumpportal_slot() is True
    ProviderManager.release_pumpportal_slot()


def test_provider_health_and_outage_recording(session_factory, manager):
    from backend.database.schema import ProviderHealth
    manager.record_outage("pumpportal", "test outage")
    manager.record_success("pumpportal", "recovered")
    manager.heartbeat("ingestion", "Running", "test")
    session = session_factory()
    try:
        rows = session.query(ProviderHealth).all()
        assert [r.status for r in rows] == ["outage", "ok"]
        assert rows[1].last_success_at is not None
    finally:
        session.close()


class _FakeHttpResponse:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


class _FakeHttpClient:
    def __init__(self, body=None, exc=None):
        self._body = body
        self._exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, timeout=None):
        if self._exc is not None:
            raise self._exc
        return _FakeHttpResponse(self._body)


def test_solana_probe_records_success_and_clears_stale_outage(
        session_factory, manager, monkeypatch):
    """Regression: a stale fallback outage must not be permanent.

    The WS fallback only writes solana_public_rpc health while PumpPortal
    is down; the periodic HTTP probe is what recovers the row.
    """
    import asyncio

    import ingestion.provider_manager as pm
    from backend.database.schema import ProviderHealth

    manager.record_outage("solana_public_rpc",
                          "fallback failed: TimeoutError: timed out during handshake")
    monkeypatch.setattr(
        pm, "make_http_client",
        lambda **kw: _FakeHttpClient(body={"jsonrpc": "2.0", "id": 1,
                                            "result": "ok"}))
    assert asyncio.run(manager.probe_solana_health()) is True
    session = session_factory()
    try:
        rows = (session.query(ProviderHealth)
                .filter(ProviderHealth.provider == "solana_public_rpc")
                .order_by(ProviderHealth.id).all())
        assert [r.status for r in rows] == ["outage", "ok"]
        assert rows[-1].last_success_at is not None
    finally:
        session.close()


def test_solana_probe_records_outage_on_failure(
        session_factory, manager, monkeypatch):
    import asyncio

    import ingestion.provider_manager as pm
    from backend.database.schema import ProviderHealth

    monkeypatch.setattr(
        pm, "make_http_client",
        lambda **kw: _FakeHttpClient(exc=TimeoutError("timed out")))
    assert asyncio.run(manager.probe_solana_health()) is False
    session = session_factory()
    try:
        rows = (session.query(ProviderHealth)
                .filter(ProviderHealth.provider == "solana_public_rpc")
                .all())
        assert [r.status for r in rows] == ["outage"]
        assert rows[0].last_success_at is None
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Migration / graduation progression
# ---------------------------------------------------------------------------

def test_migration_advances_to_pumpswap_active(session_factory, manager):
    listener = PumpFunListener(manager, session_factory)
    listener.handle_pumpportal_payload(PUMPPORTAL_CREATE)
    pumpswap = PumpSwapListener(manager, session_factory)
    migration = parse_pumpportal_migration({
        "txType": "migrate", "mint": MINT, "signature": "migSig1",
        "pool": "pumpswap",
    })
    assert migration is not None
    assert pumpswap.handle_migration(migration) is True
    # Duplicate migration signature does not duplicate the event.
    assert pumpswap.handle_migration(migration) is False
    session = session_factory()
    try:
        token = session.query(Token).filter_by(mint=MINT).one()
        assert token.status == "PUMPSWAP_ACTIVE"
        types = [e.event_type for e in session.query(TokenEvent).all()]
        assert types.count("MIGRATION") == 1
    finally:
        session.close()


def test_migration_without_pool_is_graduated_not_pumpswap(session_factory, manager):
    pumpswap = PumpSwapListener(manager, session_factory)
    migration = parse_pumpportal_migration({
        "txType": "migrate", "mint": MINT, "signature": "migSig2",
    })
    assert pumpswap.handle_migration(migration) is True
    session = session_factory()
    try:
        token = session.query(Token).filter_by(mint=MINT).one()
        assert token.status == "GRADUATED"
    finally:
        session.close()


# ---------------------------------------------------------------------------
# DexScreener parsing
# ---------------------------------------------------------------------------

def test_dexscreener_observation_parsing():
    payload = {"pairs": [{
        "chainId": "solana", "dexId": "pumpswap", "pairAddress": "Pair1",
        "baseToken": {"address": MINT, "name": "Test Rocket", "symbol": "TRKT"},
        "priceUsd": "0.000123", "marketCap": 123456,
        "liquidity": {"usd": 45678}, "volume": {"h24": 9999.5},
    }]}
    obs = parse_market_observation(payload, MINT)
    assert obs is not None
    assert obs["mark_price"] == pytest.approx(0.000123)
    assert obs["market_cap"] == 123456.0
    assert obs["volume"] == 9999.5
    assert obs["estimated_exit_price"] is None  # never fabricated


def test_dexscreener_missing_values_stay_none():
    payload = {"pairs": [{
        "chainId": "solana", "dexId": "raydium",
        "baseToken": {"address": MINT},
        "liquidity": {"usd": 10},
    }]}
    obs = parse_market_observation(payload, MINT)
    assert obs is not None
    assert obs["mark_price"] is None
    assert obs["market_cap"] is None
    assert obs["volume"] is None
    assert parse_market_observation({"pairs": []}, MINT) is None
    assert parse_market_observation({}, MINT) is None


# ---------------------------------------------------------------------------
# Enrichment collector parsing (offline fixtures)
# ---------------------------------------------------------------------------

def test_parse_mint_info_authorities():
    from ingestion.enrichment_collector import parse_mint_info
    revoked = parse_mint_info({"mintAuthority": None, "freezeAuthority": None,
                               "supply": "1000000000000000", "decimals": 6})
    assert revoked["mint_authority"] == "revoked"
    assert revoked["freeze_authority"] == "revoked"
    assert revoked["supply"] == 1e15
    active = parse_mint_info({"mintAuthority": "Auth111", "freezeAuthority": "Auth222",
                              "supply": "5000", "decimals": 6})
    assert active["mint_authority"] == "active"
    assert active["freeze_authority"] == "active"
    # Malformed / missing data -> None (UNKNOWN), never a fabricated pass.
    assert parse_mint_info(None) is None
    assert parse_mint_info({}) is None
    assert parse_mint_info({"supply": "0"}) is None


def test_top10_concentration_pct():
    from ingestion.enrichment_collector import top10_concentration_pct
    largest = [{"uiAmount": 100.0}, {"uiAmount": 50.0}, {"uiAmount": 25.0}]
    assert top10_concentration_pct(largest, 1000.0) == 17.5
    assert top10_concentration_pct([], 1000.0) is None
    assert top10_concentration_pct(largest, 0) is None


# ---------------------------------------------------------------------------
# DexScreener scheduler priority (round-3 regression)
# ---------------------------------------------------------------------------

def test_open_position_mint_always_in_observation_priority(session_factory):
    """A mint with an open paper position is ALWAYS in the DexScreener
    scheduler's priority set and in every cycle's targets — even when it
    is the oldest tracked token and the per-cycle budget is far smaller
    than the token count. (Regression: the rotation used to be the
    newest N tokens only, so position mints aged out of the window,
    their marks froze at entry, and exits never evaluated.)"""
    from backend.database.schema import PaperPosition
    from ingestion.historical_collector import HistoricalCollector

    oldest = "OldestPositionMint111111111111111111111111"
    closed = "ClosedPositionMint111111111111111111111111"
    session = session_factory()
    try:
        session.add(Token(mint=oldest, creator_wallet=CREATOR))
        session.add(Token(mint=closed, creator_wallet=CREATOR))
        # 40 newer tokens push both position mints far out of any
        # newest-first window.
        for i in range(40):
            session.add(Token(mint=f"NewerToken{i:039d}", creator_wallet=CREATOR))
        session.add(PaperPosition(strategy="launch_sniper", mint=oldest,
                                  status="OPEN", quantity=1.0,
                                  entry_price=3.0e-8))
        session.add(PaperPosition(strategy="launch_sniper", mint=closed,
                                  status="CLOSED", quantity=1.0,
                                  entry_price=3.0e-8))
        session.commit()
    finally:
        session.close()

    collector = HistoricalCollector(manager, session_factory,
                                    max_mints_per_cycle=10)
    assert collector.priority_mints() == [oldest]
    assert closed not in collector.priority_mints()
    targets = collector.tracked_mints()
    assert targets[0] == oldest
    assert oldest in targets
    assert len(targets) == 10  # budget still respected overall
