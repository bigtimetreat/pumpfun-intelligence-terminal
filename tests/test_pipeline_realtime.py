"""Data-pipeline programme (2026-11-26): real-time bonding-curve stream.

Covers:
* the BondingCurve account decoder (exact layout, verified against
  live chain data at implementation time — the two structural
  invariants are re-asserted here on synthetic accounts);
* ReconstructedStateProvider.apply_chain_state and the rule that
  DexScreener ratio rescaling stands down while stream state is
  fresh and resumes when it goes stale;
* CurveStream message handling: subscription confirmation,
  notification -> persist (provenance-stamped) + callback, slot
  ordering, decode/subscribe error accounting;
* CurveStream subscription reconciliation against a fake websocket;
* runner wiring: curve-key registration, desired-set priority, and
  _on_curve_update driving state + exit/strategy hooks.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
from datetime import datetime, timedelta, timezone

import pytest

from backend.database.schema import CurveStateUpdate
from execution import bonding_curve_simulator as curve
from execution import pumpswap_simulator as pumpswap
from ingestion.curve_stream import (
    CurveStream, curve_state_from_decoded, decode_bonding_curve_account,
    decode_multiple_accounts,
)
from ingestion.provider_manager import build_session_factory
from runner.market_state import ReconstructedStateProvider
from runner.paper_trader import PaperTrader

T0 = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)

DISC = hashlib.sha256(b"account:BondingCurve").digest()[:8]


def account_bytes(*, vsol_sol=57.300119272, vtok=1_015_367_554.333103,
                  rtok=735_467_554.333103, rsol=1.380817779,
                  supply=10**15, complete=0, length=166) -> bytes:
    body = struct.pack(
        "<QQQQQB",
        int(vtok * 1e6), int(vsol_sol * 1e9), int(rtok * 1e6),
        int(rsol * 1e9), supply, complete)
    data = DISC + body
    if length > len(data):
        data += bytes(length - len(data))
    return data


def notification(sub_id: int, slot: int, data: bytes) -> dict:
    return {
        "jsonrpc": "2.0", "method": "accountNotification",
        "params": {
            "result": {
                "context": {"slot": slot},
                "value": {
                    "data": [base64.b64encode(data).decode(), "base64"],
                    "executable": False, "lamports": 10**7,
                    "owner": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
                    "rentEpoch": 0, "space": len(data),
                },
            },
            "subscription": sub_id,
        },
    }


# ----------------------------------------------------------------------
# Decoder
# ----------------------------------------------------------------------

def test_decode_bonding_curve_account_exact():
    decoded = decode_bonding_curve_account(account_bytes())
    assert decoded is not None
    assert decoded["virtual_sol"] == pytest.approx(57.300119272)
    assert decoded["virtual_tokens"] == pytest.approx(1_015_367_554.333103)
    assert decoded["real_tokens_remaining"] == pytest.approx(735_467_554.333103)
    assert decoded["complete"] is False
    # Structural invariants verified against live chain data.
    assert decoded["virtual_tokens"] - decoded["real_tokens_remaining"] \
        == pytest.approx(279_900_000.0)


def test_decode_rejects_non_curve_and_short_data():
    assert decode_bonding_curve_account(b"") is None
    assert decode_bonding_curve_account(DISC + b"\x00" * 10) is None
    wrong = b"\x00" * 8 + account_bytes()[8:]
    assert decode_bonding_curve_account(wrong) is None


def test_decode_minimal_49_byte_account_and_complete_flag():
    decoded = decode_bonding_curve_account(
        account_bytes(complete=1, length=49))
    assert decoded is not None and decoded["complete"] is True


def test_curve_state_from_decoded_matches_simulator_units():
    state = curve_state_from_decoded(decode_bonding_curve_account(
        account_bytes()))
    assert isinstance(state, curve.CurveState)
    assert state.virtual_sol == pytest.approx(57.300119272)
    assert state.spot_price == pytest.approx(
        57.300119272 / 1_015_367_554.333103)


# ----------------------------------------------------------------------
# State provider: chain state + DexScreener stand-down/resume
# ----------------------------------------------------------------------

def test_apply_chain_state_installs_exact_state():
    provider = ReconstructedStateProvider()
    state = curve.launch_state()
    assert provider.apply_chain_state("M", state, T0) is True
    got = provider.get_state("M")
    assert got.virtual_sol == state.virtual_sol
    assert provider.state_source("M") == "chain_stream"
    assert provider.stream_fresh("M", T0 + timedelta(seconds=30)) is True
    assert provider.stream_fresh("M", T0 + timedelta(seconds=300)) is False


def test_apply_chain_state_refuses_to_overwrite_pool():
    provider = ReconstructedStateProvider()
    provider.seed_create("M")
    provider._states["M"] = pumpswap.PoolState(
        sol_reserve=10.0, token_reserve=1000.0, canonical=True)
    assert provider.apply_chain_state("M", curve.launch_state(), T0) is False
    assert isinstance(provider.get_state("M"), pumpswap.PoolState)


def test_observation_rescale_stands_down_while_stream_fresh():
    provider = ReconstructedStateProvider()
    provider.seed_create("M")
    streamed = curve.CurveState(virtual_sol=60.0,
                                virtual_tokens=900_000_000.0,
                                real_tokens_remaining=620_100_000.0)
    assert provider.apply_chain_state("M", streamed, T0) is True
    # A DexScreener observation 30 s later must NOT rescale chain state.
    assert provider.apply_observation(
        "M", 2.0, observed_at=T0 + timedelta(seconds=30)) is False
    assert provider.get_state("M").virtual_sol == 60.0
    # ...but the USD baseline anchor is kept for a later fallback.
    assert provider.last_usd_price("M") == 2.0


def test_observation_rescale_resumes_when_stream_stale():
    provider = ReconstructedStateProvider()
    provider.seed_create("M")
    streamed = curve.CurveState(virtual_sol=60.0,
                                virtual_tokens=900_000_000.0,
                                real_tokens_remaining=620_100_000.0)
    provider.apply_chain_state("M", streamed, T0)
    provider.apply_observation("M", 2.0, observed_at=T0 + timedelta(seconds=30))
    # 300 s after the last stream update the poller owns the mint again:
    # this observation rescales from the recorded USD baseline (2.0 -> 2.42
    # is a 1.21 ratio, the same shape as the pre-stream tests).
    assert provider.apply_observation(
        "M", 2.42, observed_at=T0 + timedelta(seconds=300)) is True
    assert provider.get_state("M").virtual_sol == pytest.approx(
        60.0 * (1.21 ** 0.5))


# ----------------------------------------------------------------------
# CurveStream message handling
# ----------------------------------------------------------------------

class _FakeManager:
    def __init__(self, session_factory):
        self.session_factory = session_factory
        self.solana_ws_url = "wss://example.invalid"
        self.successes = []
        self.outages = []

    def record_success(self, provider, detail=None):
        self.successes.append((provider, detail))

    def record_outage(self, provider, detail):
        self.outages.append((provider, detail))


def _stream(tmp_path, on_update=None):
    sf = build_session_factory(tmp_path / "stream.db")
    manager = _FakeManager(sf)
    stream = CurveStream(manager, sf, on_update=on_update,
                         desired_provider=lambda: {"MINT1": "ACCT1"})
    return stream, sf


async def _confirm(stream: CurveStream, account="ACCT1", sub_id=42):
    """Drive one reconcile against a fake ws and confirm the sub."""
    sent = []

    class FakeWS:
        async def send(self, raw):
            sent.append(json.loads(raw))

    await stream._reconcile(FakeWS())
    assert sent and sent[0]["method"] == "accountSubscribe"
    req_id = sent[0]["id"]
    assert sent[0]["params"][0] == account
    assert sent[0]["params"][1]["commitment"] == "processed"
    assert stream.handle_message(
        {"jsonrpc": "2.0", "result": sub_id, "id": req_id}) is True
    return sent


def test_stream_notification_persists_and_calls_back(tmp_path):
    updates = []
    stream, sf = _stream(tmp_path, on_update=lambda *a: updates.append(a))
    asyncio.run(_confirm(stream))
    msg = notification(42, 1000, account_bytes())
    assert stream.handle_message(msg, received_at=T0) is True
    assert stream.drain_pending() == 1
    assert len(updates) == 1
    mint, state, slot, received_at, complete = updates[0]
    assert mint == "MINT1" and slot == 1000 and complete is False
    assert state.virtual_sol == pytest.approx(57.300119272)
    session = sf()
    try:
        rows = session.query(CurveStateUpdate).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.mint == "MINT1" and row.account == "ACCT1"
        assert row.slot == 1000
        assert row.source == "solana_rpc_ws"
        assert row.data_class == "CONFIRMED"
        assert row.spot_price_sol == pytest.approx(state.spot_price)
    finally:
        session.close()


def test_stream_drops_out_of_order_slots(tmp_path):
    stream, _sf = _stream(tmp_path)
    asyncio.run(_confirm(stream))
    assert stream.handle_message(notification(42, 1000, account_bytes()),
                                 received_at=T0)
    assert stream.handle_message(notification(42, 999, account_bytes()),
                                 received_at=T0)
    assert stream.stats["out_of_order_dropped"] == 1
    assert stream.drain_pending() == 1  # only the newer update applies


def test_stream_ignores_unknown_subscriptions_and_bad_data(tmp_path):
    stream, _sf = _stream(tmp_path)
    asyncio.run(_confirm(stream))
    assert stream.handle_message(notification(999, 1, account_bytes()),
                                 received_at=T0) is False
    bad = notification(42, 1001, b"\x01\x02\x03")
    assert stream.handle_message(bad, received_at=T0) is True
    assert stream.stats["decode_errors"] == 1
    assert stream.drain_pending() == 0


def test_stream_subscribe_error_is_counted(tmp_path):
    stream, _sf = _stream(tmp_path)
    sent = []

    class FakeWS:
        async def send(self, raw):
            sent.append(json.loads(raw))

    asyncio.run(stream._reconcile(FakeWS()))
    req_id = sent[0]["id"]
    assert stream.handle_message(
        {"jsonrpc": "2.0", "id": req_id,
         "error": {"code": -32602, "message": "invalid"}}) is True
    assert stream.stats["subscribe_errors"] == 1


def test_stream_reconcile_unsubscribes_dropped_accounts(tmp_path):
    stream, _sf = _stream(tmp_path)
    asyncio.run(_confirm(stream))
    stream.set_desired({})
    stream.desired_provider = None
    sent = []

    class FakeWS:
        async def send(self, raw):
            sent.append(json.loads(raw))

    asyncio.run(stream._reconcile(FakeWS()))
    methods = [m["method"] for m in sent]
    assert methods == ["accountUnsubscribe"]
    assert sent[0]["params"] == [42]
    assert stream.stats["active_subscriptions"] == 0


def test_decode_multiple_accounts_parses_and_skips():
    good = base64.b64encode(account_bytes()).decode()
    body = {"result": {"context": {"slot": 777}, "value": [
        {"data": [good, "base64"]}, None, {"data": ["!!!", "base64"]},
        {"data": [base64.b64encode(b"\x00" * 60).decode(), "base64"]},
    ]}}
    out = decode_multiple_accounts(body, ["A1", "A2", "A3", "A4"])
    assert len(out) == 1
    account, decoded, slot = out[0]
    assert account == "A1" and slot == 777
    assert decoded["virtual_sol"] == pytest.approx(57.300119272)


def test_offer_slot_guard_rejects_stale_sync_snapshot(tmp_path):
    stream, _sf = _stream(tmp_path)
    asyncio.run(_confirm(stream))
    assert stream.handle_message(notification(42, 1000, account_bytes()),
                                 received_at=T0)
    decoded = decode_bonding_curve_account(account_bytes(vsol_sol=99.0))
    # A confirmed initial-sync snapshot from an older slot must not
    # overwrite the fresher processed update...
    assert stream._offer("MINT1", "ACCT1", decoded, 999, T0) is False
    # ...while a newer one applies.
    assert stream._offer("MINT1", "ACCT1", decoded, 1001, T0) is True
    stream.drain_pending()
    session = _sf()
    try:
        rows = session.query(CurveStateUpdate).all()
        assert rows[-1].virtual_sol == pytest.approx(99.0)
    finally:
        session.close()


def test_stream_rejects_implausible_classic_state(tmp_path):
    stream, _sf = _stream(tmp_path)
    asyncio.run(_confirm(stream))
    # The live-observed anomaly class (2026-11-26): a never-traded
    # classic account carrying an impossible virtual-SOL value from
    # creation (75,806 SOL; token reserves at pristine launch state).
    bad = notification(42, 1000, account_bytes(vsol_sol=75_806.349230029))
    assert stream.handle_message(bad, received_at=T0) is True
    assert stream.stats["rejected_implausible"] == 1
    assert stream.drain_pending() == 0
    # A rejected state must not consume the slot guard: a sane update
    # at the same slot still applies.
    good = notification(42, 1000, account_bytes())
    assert stream.handle_message(good, received_at=T0) is True
    assert stream.drain_pending() == 1


def test_stream_mayhem_drained_state_needs_mayhem_flag(tmp_path):
    # Mayhem-mode live sample (2026-11-26): the agent's second
    # billion tokens sold in — virtual token reserves above the
    # classic launch figure and virtual SOL drained toward zero.
    # Real state, but only plausible under the mayhem envelope.
    drained = account_bytes(vsol_sol=0.051, vtok=1_151_678_986.0,
                            rtok=871_778_986.0)
    stream, _sf = _stream(tmp_path)
    asyncio.run(_confirm(stream))
    assert stream.handle_message(notification(42, 1000, drained),
                                 received_at=T0) is True
    assert stream.stats["rejected_implausible"] == 1
    assert stream.drain_pending() == 0
    stream.set_mayhem_flags({"MINT1": True})
    assert stream.handle_message(notification(42, 1001, drained),
                                 received_at=T0) is True
    assert stream.drain_pending() == 1


def test_stream_rejects_wrong_supply(tmp_path):
    stream, _sf = _stream(tmp_path)
    asyncio.run(_confirm(stream))
    bad = notification(42, 1000, account_bytes(supply=2 * 10**15))
    assert stream.handle_message(bad, received_at=T0) is True
    assert stream.stats["rejected_implausible"] == 1
    assert stream.drain_pending() == 0


def test_stream_desired_cap_preserves_priority_order(tmp_path):
    sf = build_session_factory(tmp_path / "cap.db")
    manager = _FakeManager(sf)
    desired = {f"M{i}": f"A{i}" for i in range(10)}
    stream = CurveStream(manager, sf, desired_provider=lambda: desired,
                         max_subscriptions=3)
    assert list(stream._current_desired()) == ["M0", "M1", "M2"]


# ----------------------------------------------------------------------
# Runner wiring
# ----------------------------------------------------------------------

def _trader(tmp_path):
    sf = build_session_factory(tmp_path / "runner.db")
    trader = PaperTrader(session_factory=sf, enable_ingestion=False,
                         enable_dexscreener=False,
                         export_dir=tmp_path / "exports",
                         controls_path=tmp_path / "halt.json")
    return trader, sf


def test_runner_registers_curve_keys_and_prioritises_positions(tmp_path):
    trader, _sf = _trader(tmp_path)
    trader._register_curve_key("OLD", "ACCT_OLD")
    trader._register_curve_key("PENDING", "ACCT_PENDING")
    trader._register_curve_key("NOPAYLOAD", None)
    assert "NOPAYLOAD" not in trader._curve_keys
    trader._sniper_pending["PENDING"] = T0.replace(tzinfo=None)
    desired = trader._curve_desired()
    # Pending launches outrank merely-registered mints.
    assert list(desired)[0] == "PENDING"
    assert desired["OLD"] == "ACCT_OLD"


def test_runner_curve_mayhem_flags_follow_registration(tmp_path):
    trader, _sf = _trader(tmp_path)
    trader._register_curve_key("CLASSIC", "ACCT_C")
    trader._register_curve_key("MAYHEM", "ACCT_M", mayhem=True)
    assert trader._curve_mayhem() == {"CLASSIC": False, "MAYHEM": True}


def test_runner_on_curve_update_drives_state_and_hooks(tmp_path):
    trader, _sf = _trader(tmp_path)
    calls = []
    trader._manage_exits = lambda mint, when, **kw: calls.append(
        ("exits", mint))
    trader._evaluate_observation_strategies = (
        lambda mint, when, **kw: calls.append(("strategies", mint)))
    state = curve.CurveState(virtual_sol=44.0,
                             virtual_tokens=950_000_000.0,
                             real_tokens_remaining=670_100_000.0)
    trader._on_curve_update("MINTX", state, 1234, T0, False)
    got = trader.provider.get_state("MINTX")
    assert got is not None and got.virtual_sol == 44.0
    assert trader.provider.state_source("MINTX") == "chain_stream"
    assert trader.stats["curve_updates_processed"] == 1
    assert calls == [("exits", "MINTX"), ("strategies", "MINTX")]
    assert "MINTX" in trader._state_dirty


def test_runner_status_snapshot_reports_curve_stream(tmp_path):
    trader, _sf = _trader(tmp_path)
    snap = trader.status_snapshot()
    assert snap["curve_stream"] == {"enabled": False}
