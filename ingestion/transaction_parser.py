"""Transaction / event parsing for Phase 2 ingestion.

Parses token-creation (and migration) events from BOTH sources into common
records:

* PumpPortal websocket JSON messages  -> source ``"pumpportal"``
* Solana public RPC websocket ``logsSubscribe`` notifications about the
  pump.fun program, enriched (best-effort) with a ``getTransaction`` fetch
  over HTTP RPC -> source ``"solana_rpc_ws"``

Honesty rules (spec Part 4):
* RAW payloads are stored on ``token_events`` BEFORE interpretation.
* Fields that cannot be decoded are left as ``None`` — never guessed.
* Timestamps are tracked separately: ``event_time``, ``slot_time``,
  ``provider_observation_time`` and ``local_processing_time``.
  ``decision_time`` / ``submission_time`` / ``landing_time`` belong to the
  paper-trading simulator (a later phase); they exist on the record as
  ``None``-able fields and are never fabricated here.
* Deduplication is by transaction signature (unique constraints in the
  schema); ``IntegrityError`` is handled gracefully and reported as a
  duplicate, not an error.

PAPER TRADING ONLY: parsing/observation code only — no wallet, keypair,
signing or transaction submission anywhere in this module.
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.exc import IntegrityError

from backend.database.schema import Token, TokenEvent
from ingestion.data_classification import classify_token_event

# pump.fun program ID (spec Part 4: verify program IDs; this is the
# well-known pump.fun program address used by the public RPC fallback).
PUMP_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"

SOURCE_PUMPPORTAL = "pumpportal"
SOURCE_SOLANA_WS = "solana_rpc_ws"
SOURCE_DEXSCREENER = "dexscreener"

# Anchor discriminator for the pump.fun `create` instruction:
# first 8 bytes of sha256("global:create").
CREATE_DISCRIMINATOR = bytes([24, 30, 200, 40, 5, 28, 7, 119])
# Anchor discriminator for `create_v2` (the instruction pump.fun
# currently emits, verified against live mainnet transactions):
# first 8 bytes of sha256("global:create_v2").
CREATE_V2_DISCRIMINATOR = bytes([214, 144, 76, 236, 95, 139, 49, 180])
CREATE_DISCRIMINATORS = (CREATE_DISCRIMINATOR, CREATE_V2_DISCRIMINATOR)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# Common records
# --------------------------------------------------------------------------

@dataclass
class TokenCreated:
    """A parsed token-creation event, common to both sources."""

    mint: Optional[str] = None
    creator_wallet: Optional[str] = None
    name: Optional[str] = None
    symbol: Optional[str] = None
    metadata_uri: Optional[str] = None
    signature: Optional[str] = None
    slot: Optional[int] = None
    source: str = SOURCE_SOLANA_WS
    event_type: str = "CREATE"
    bonding_curve_key: Optional[str] = None
    pool: Optional[str] = None
    raw_payload: dict = field(default_factory=dict)
    # --- Part 4 timestamps, tracked separately; never conflated. ---
    event_time: Optional[datetime] = None            # when the event occurred (if known)
    slot_time: Optional[datetime] = None             # block time of the slot (if known)
    provider_observation_time: Optional[datetime] = None  # when the provider showed it to us
    local_processing_time: Optional[datetime] = None      # when we processed it locally
    # --- Simulator-only timestamps (later phase). Always None in ingestion. ---
    decision_time: Optional[datetime] = None
    submission_time: Optional[datetime] = None
    landing_time: Optional[datetime] = None


@dataclass
class MigrationRecord:
    """A parsed graduation / migration event (pump.fun -> PumpSwap etc.)."""

    mint: Optional[str] = None
    signature: Optional[str] = None
    slot: Optional[int] = None
    pool: Optional[str] = None          # e.g. "pumpswap" / "raydium" when the source says so
    source: str = SOURCE_PUMPPORTAL
    raw_payload: dict = field(default_factory=dict)
    event_time: Optional[datetime] = None
    provider_observation_time: Optional[datetime] = None
    local_processing_time: Optional[datetime] = None


# --------------------------------------------------------------------------
# Base58 (pure-python; needed to decode Solana instruction data)
# --------------------------------------------------------------------------

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58_ALPHABET)}


def b58decode(text: str) -> bytes:
    if not text:
        return b""
    num = 0
    for ch in text:
        if ch not in _B58_INDEX:
            raise ValueError(f"invalid base58 character: {ch!r}")
        num = num * 58 + _B58_INDEX[ch]
    body = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\x00" * pad + body


def b58encode(data: bytes) -> str:
    num = int.from_bytes(data, "big") if data else 0
    out = ""
    while num:
        num, rem = divmod(num, 58)
        out = _B58_ALPHABET[rem] + out
    pad = len(data) - len(data.lstrip(b"\x00"))
    return "1" * pad + (out or "")


# --------------------------------------------------------------------------
# PumpPortal parsing
# --------------------------------------------------------------------------

def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def parse_pumpportal_message(
    msg: dict,
    *,
    provider_observation_time: Optional[datetime] = None,
    local_processing_time: Optional[datetime] = None,
) -> Optional[TokenCreated]:
    """Parse a PumpPortal websocket message into a TokenCreated record.

    Returns None for messages that are not token creations (acks,
    trade messages, migrations — migrations go through
    :func:`parse_pumpportal_migration`). Missing fields stay None.
    """
    if not isinstance(msg, dict):
        return None
    tx_type = str(msg.get("txType") or "").lower()
    if tx_type != "create":
        return None
    observed = provider_observation_time or utcnow()
    processed = local_processing_time or utcnow()
    return TokenCreated(
        mint=msg.get("mint") or None,
        creator_wallet=msg.get("traderPublicKey") or None,
        name=msg.get("name") or None,
        symbol=msg.get("symbol") or None,
        metadata_uri=msg.get("uri") or None,
        signature=msg.get("signature") or None,
        slot=_as_int(msg.get("slot")),
        source=SOURCE_PUMPPORTAL,
        event_type="CREATE",
        bonding_curve_key=msg.get("bondingCurveKey") or None,
        pool=msg.get("pool") or None,
        raw_payload=msg,
        provider_observation_time=observed,
        local_processing_time=processed,
    )


def parse_pumpportal_migration(
    msg: dict,
    *,
    provider_observation_time: Optional[datetime] = None,
    local_processing_time: Optional[datetime] = None,
) -> Optional[MigrationRecord]:
    """Parse a PumpPortal migration message. Returns None if not one."""
    if not isinstance(msg, dict):
        return None
    tx_type = str(msg.get("txType") or "").lower()
    if tx_type not in ("migrate", "migration", "complete"):
        return None
    return MigrationRecord(
        mint=msg.get("mint") or None,
        signature=msg.get("signature") or None,
        slot=_as_int(msg.get("slot")),
        pool=msg.get("pool") or None,
        source=SOURCE_PUMPPORTAL,
        raw_payload=msg,
        provider_observation_time=provider_observation_time or utcnow(),
        local_processing_time=local_processing_time or utcnow(),
    )


# --------------------------------------------------------------------------
# Solana RPC websocket (logsSubscribe) parsing
# --------------------------------------------------------------------------

def is_pump_create_logs(logs: Any) -> bool:
    """True when a log set looks like a pump.fun create instruction.

    Anchor programs log ``Program log: Instruction: Create`` (and
    ``CreateV2`` on the current instruction). The instruction name must
    match EXACTLY: a loose substring match also fires on unrelated
    instructions such as ``CreateAtaWithCloseAuthority`` or
    ``CreateIdempotent`` from other programs in the same transaction
    (observed live — those are buys/swaps, not creations).
    """
    if not isinstance(logs, (list, tuple)):
        return False
    text = [str(line) for line in logs]
    mentions_program = any(PUMP_PROGRAM_ID in line for line in text)
    is_create = any(
        line.strip() in (
            "Program log: Instruction: Create",
            "Program log: Instruction: CreateV2",
        )
        for line in text
    )
    return mentions_program and is_create


# Exact Anchor log lines for the pump.fun trade instructions. As with
# creates, the match must be EXACT: a substring match fires on
# unrelated instructions from other programs in the same transaction.
_TRADE_LOG_LINES = (
    "Program log: Instruction: Buy",
    "Program log: Instruction: BuyExactSolIn",
    "Program log: Instruction: Sell",
    "Program log: Instruction: SellExactTokensOut",
)


def is_pump_trade_logs(logs: Any) -> bool:
    """True when a log set looks like a pump.fun buy/sell instruction.

    Phase 3 prototype evidence: the Solana ``logsSubscribe`` fallback
    stream already carries these notifications for EVERY pump.fun
    trade, for free — but a log notification names no mint and no
    trader, so trades can be COUNTED from it, never attributed. Buyer
    attribution would need a ``getTransaction`` fetch per trade, which
    the shared, rate-limited public RPC cannot sustain at firehose
    volume (see DATA_PROVIDER_AUDIT.md).
    """
    if not isinstance(logs, (list, tuple)):
        return False
    text = [str(line) for line in logs]
    mentions_program = any(PUMP_PROGRAM_ID in line for line in text)
    is_trade = any(line.strip() in _TRADE_LOG_LINES for line in text)
    return mentions_program and is_trade


def parse_solana_logs_notification(
    payload: dict,
    *,
    provider_observation_time: Optional[datetime] = None,
    local_processing_time: Optional[datetime] = None,
) -> Optional[TokenCreated]:
    """Extract signature/slot from a logsNotification payload.

    Returns a partially-filled TokenCreated (mint/name/etc. are None until
    the transaction itself is fetched and decoded — see
    :func:`parse_solana_transaction`), or None when the payload is not a
    pump.fun create notification.
    """
    if not isinstance(payload, dict):
        return None
    params = payload.get("params") or {}
    result = params.get("result") or {}
    value = result.get("value") or {}
    logs = value.get("logs") or []
    if value.get("err") is not None:
        return None
    if not is_pump_create_logs(logs):
        return None
    signature = value.get("signature") or None
    if not signature:
        return None
    context = result.get("context") or {}
    slot = _as_int(context.get("slot"))
    observed = provider_observation_time or utcnow()
    processed = local_processing_time or utcnow()
    return TokenCreated(
        signature=signature,
        slot=slot,
        source=SOURCE_SOLANA_WS,
        event_type="CREATE",
        raw_payload=payload,
        provider_observation_time=observed,
        local_processing_time=processed,
    )


def _decode_borsh_string(data: bytes, offset: int) -> tuple[Optional[str], int]:
    """Decode one borsh string (u32 LE length + utf8 bytes) at offset."""
    if offset + 4 > len(data):
        return None, offset
    (length,) = struct.unpack_from("<I", data, offset)
    offset += 4
    if length == 0 or length > 512 or offset + length > len(data):
        return None, offset
    try:
        text = data[offset:offset + length].decode("utf-8")
    except UnicodeDecodeError:
        return None, offset
    if not text.isprintable():
        return None, offset
    return text, offset + length


def decode_create_instruction_data(data_b58: str) -> dict[str, Optional[str]]:
    """Best-effort decode of a pump.fun create instruction's data.

    Layout (Anchor): 8-byte discriminator, then borsh strings
    ``name``, ``symbol``, ``uri`` (newer variants append a creator
    pubkey, which we do not need — creator comes from account keys).
    Any field that does not decode cleanly is returned as None.
    """
    out: dict[str, Optional[str]] = {"name": None, "symbol": None, "metadata_uri": None}
    if not data_b58:
        return out
    try:
        raw = b58decode(data_b58)
    except (ValueError, TypeError):
        return out
    if len(raw) <= 8:
        return out
    # If the discriminator is present and is NOT create's, do not guess.
    if raw[:8] != CREATE_DISCRIMINATOR and len(raw) > 8:
        # Still attempt: some deployments use CreateV2 with a different
        # discriminator but the same string layout. The strict string
        # validation below is what keeps this honest.
        pass
    offset = 8
    name, offset = _decode_borsh_string(raw, offset)
    if name is None:
        return out
    symbol, offset = _decode_borsh_string(raw, offset)
    if symbol is None:
        out["name"] = name
        return out
    uri, offset = _decode_borsh_string(raw, offset)
    out.update({"name": name, "symbol": symbol, "metadata_uri": uri})
    return out


def _combined_account_keys(tx: dict) -> list:
    """All account keys a transaction's indices refer to.

    With plain ``json`` encoding, instructions reference accounts by
    INDEX (``programIdIndex`` / ``accounts``), and versioned (v0)
    transactions extend the static ``accountKeys`` with the lookup-table
    addresses in ``meta.loadedAddresses`` (writable, then readonly).
    """
    message = (tx.get("transaction") or {}).get("message") or {}
    keys = list(message.get("accountKeys") or [])
    loaded = (tx.get("meta") or {}).get("loadedAddresses") or {}
    keys += list(loaded.get("writable") or [])
    keys += list(loaded.get("readonly") or [])
    return keys


def _key_str(key: Any) -> Optional[str]:
    if isinstance(key, dict):  # parsed encoding wraps keys in {"pubkey": ...}
        return key.get("pubkey") or None
    return str(key) if key else None


def _account_at(account_keys: list, idx: Any) -> Optional[str]:
    try:
        key = account_keys[int(idx)]
    except (TypeError, ValueError, IndexError):
        return None
    return _key_str(key)


def _instruction_program_id(ix: dict, account_keys: list) -> Optional[str]:
    """Program ID for an instruction in either encoding style."""
    if ix.get("programId"):
        return ix["programId"]
    return _account_at(account_keys, ix.get("programIdIndex"))


def _iter_instructions(tx: dict):
    """Yield (instruction, combined_account_keys) for outer + inner ixs."""
    message = (tx.get("transaction") or {}).get("message") or {}
    account_keys = _combined_account_keys(tx)
    for ix in message.get("instructions") or []:
        yield ix, account_keys
    meta = tx.get("meta") or {}
    for group in meta.get("innerInstructions") or []:
        for ix in group.get("instructions") or []:
            yield ix, account_keys


def _select_mint(
    resolved_accounts: list[Optional[str]], tx: dict
) -> Optional[str]:
    """Pick the created mint from a create instruction's accounts.

    Evidence-based, in order (verified against live mainnet creates):
    1. an instruction account that is a mint in the transaction's
       post-token-balances AND carries pump.fun's vanity ``pump`` suffix;
    2. the only instruction account that is a post-balance mint;
    3. the first instruction account (the classic create layout, where
       account 0 is the mint).
    """
    balance_mints = {
        entry.get("mint")
        for entry in (tx.get("meta") or {}).get("postTokenBalances") or []
        if isinstance(entry, dict) and entry.get("mint")
    }
    present = [a for a in resolved_accounts if a]
    in_balances = [a for a in present if a in balance_mints]
    for candidate in in_balances:
        if candidate.endswith("pump"):
            return candidate
    if len(in_balances) == 1:
        return in_balances[0]
    return present[0] if present else None


def parse_solana_transaction(
    tx: dict,
    *,
    signature: Optional[str] = None,
    slot: Optional[int] = None,
    source: str = SOURCE_SOLANA_WS,
    raw_payload: Optional[dict] = None,
    provider_observation_time: Optional[datetime] = None,
    local_processing_time: Optional[datetime] = None,
) -> Optional[TokenCreated]:
    """Parse a getTransaction (json encoding) result for a pump.fun create.

    Mint and creator come from the create instruction's account list
    (account 0 = mint, account 7 = user/creator in the pump.fun create
    layout); name/symbol/uri come from the instruction data. Anything not
    found stays None.
    """
    if not isinstance(tx, dict):
        return None
    record = TokenCreated(
        signature=signature,
        slot=_as_int(tx.get("slot")) if slot is None else slot,
        source=source,
        event_type="CREATE",
        raw_payload=raw_payload if raw_payload is not None else tx,
        provider_observation_time=provider_observation_time or utcnow(),
        local_processing_time=local_processing_time or utcnow(),
    )
    block_time = tx.get("blockTime")
    if block_time:
        try:
            record.slot_time = datetime.fromtimestamp(int(block_time), tz=timezone.utc)
            record.event_time = record.slot_time
        except (TypeError, ValueError, OSError):
            record.slot_time = None
    for ix, account_keys in _iter_instructions(tx):
        if _instruction_program_id(ix, account_keys) != PUMP_PROGRAM_ID:
            continue
        # Only a genuine create instruction counts: its data must start
        # with the create / create_v2 Anchor discriminator. (Buy/sell
        # instruction data must never be misread as creation fields.)
        data_b58 = ix.get("data") or ""
        try:
            raw_data = b58decode(data_b58) if data_b58 else b""
        except (ValueError, TypeError):
            raw_data = b""
        if raw_data[:8] not in CREATE_DISCRIMINATORS:
            continue
        accounts = ix.get("accounts") or []
        resolved = [_account_at(account_keys, idx) for idx in accounts]
        record.mint = _select_mint(resolved, tx) or record.mint
        # Creator: the create instruction's user account is, in practice,
        # the transaction fee payer (account key 0) when it appears in
        # the instruction's accounts; otherwise the classic create
        # layout carries the user at position 7.
        fee_payer = _account_at(account_keys, 0)
        if fee_payer and fee_payer in resolved:
            record.creator_wallet = fee_payer
        elif len(resolved) > 7:
            record.creator_wallet = resolved[7] or record.creator_wallet
        decoded = decode_create_instruction_data(data_b58)
        record.name = decoded["name"]
        record.symbol = decoded["symbol"]
        record.metadata_uri = decoded["metadata_uri"]
        break
    return record


# --------------------------------------------------------------------------
# Persistence — RAW event first, interpretation second; dedupe by signature
# --------------------------------------------------------------------------

def persist_token_created(session_factory, record: TokenCreated) -> bool:
    """Store a TokenCreated. Returns True if newly stored, False if duplicate.

    The raw payload is written to ``token_events`` before the interpreted
    ``tokens`` row. A duplicate signature (unique constraint) is handled
    gracefully and reported as ``False``.

    Phase 3 provenance (F-41): ``observed_at`` is the PROVIDER
    observation time and ``processed_at`` is OUR local processing time
    — previously the two were merged into ``observed_at``. The row's
    ``data_class`` records how the event is known (CONFIRMED when the
    transaction itself was fetched and decoded, OBSERVED when a
    provider merely reported it — see ingestion/data_classification).
    """
    if not record.signature:
        return False
    session = session_factory()
    try:
        existing = (
            session.query(TokenEvent).filter_by(signature=record.signature).first()
        )
        if existing is not None:
            return False
        event_id = f"{record.source}:{record.event_type}:{record.signature}"
        session.add(TokenEvent(
            event_id=event_id,
            mint=record.mint,
            signature=record.signature,
            event_type=record.event_type,
            slot=record.slot,
            event_time=record.event_time,
            observed_at=record.provider_observation_time or record.local_processing_time,
            processed_at=record.local_processing_time,
            data_class=classify_token_event(
                record.source, record.event_type,
                mint_known=record.mint is not None,
                has_chain_time=record.event_time is not None,
                decoded_from_transaction=(
                    record.source == SOURCE_SOLANA_WS
                    and record.mint is not None
                    and record.event_time is not None),
            ),
            source=record.source,
            raw_payload=json.dumps(record.raw_payload, default=str),
        ))
        session.flush()  # raw observation lands before interpretation
        if record.mint:
            token = session.query(Token).filter_by(mint=record.mint).first()
            if token is None:
                session.add(Token(
                    mint=record.mint,
                    creator_wallet=record.creator_wallet,
                    name=record.name,
                    symbol=record.symbol,
                    metadata_uri=record.metadata_uri,
                    creation_signature=record.signature,
                    slot=record.slot,
                    block_time=record.slot_time,
                    status="CREATED",
                    source=record.source,
                    detected_at=record.local_processing_time,
                ))
        session.commit()
        return True
    except IntegrityError:
        session.rollback()
        return False
    finally:
        session.close()


def persist_migration(session_factory, record: MigrationRecord) -> bool:
    """Store a migration event and advance the token's progression state.

    Progression (Part 4): CREATED -> ... -> GRADUATED -> PUMPSWAP_ACTIVE.
    A pool explicitly named pumpswap lands on PUMPSWAP_ACTIVE; any other
    confirmed migration lands on GRADUATED (we never claim a specific AMM
    the source did not name). Returns True if newly stored.
    """
    if not record.signature and not record.mint:
        return False
    session = session_factory()
    try:
        if record.signature:
            existing = (
                session.query(TokenEvent).filter_by(signature=record.signature).first()
            )
            if existing is not None:
                return False
            session.add(TokenEvent(
                event_id=f"{record.source}:MIGRATION:{record.signature}",
                mint=record.mint,
                signature=record.signature,
                event_type="MIGRATION",
                slot=record.slot,
                event_time=record.event_time,
                observed_at=record.provider_observation_time or record.local_processing_time,
                processed_at=record.local_processing_time,
                data_class=classify_token_event(
                    record.source, "MIGRATION",
                    mint_known=record.mint is not None,
                    has_chain_time=record.event_time is not None),
                source=record.source,
                raw_payload=json.dumps(record.raw_payload, default=str),
            ))
            session.flush()
        target_status = (
            "PUMPSWAP_ACTIVE" if (record.pool or "").lower() == "pumpswap"
            else "GRADUATED"
        )
        if record.mint:
            token = session.query(Token).filter_by(mint=record.mint).first()
            if token is None:
                session.add(Token(
                    mint=record.mint,
                    status=target_status,
                    source=record.source,
                    detected_at=record.local_processing_time,
                ))
            else:
                token.status = target_status
        session.commit()
        return True
    except IntegrityError:
        session.rollback()
        return False
    finally:
        session.close()
