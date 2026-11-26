"""Phase 2 reliability tests — ingestion (worker A).

Covers:
* F-38: backoff_delay equal jitter bounds.
* DB write failure visibility: heartbeat()/record_health() return
  True/False instead of swallowing failures.
* F-22: build_session_factory applies WAL / busy_timeout /
  synchronous=NORMAL pragmas per connection.
* F-03: PumpPortal idle-data watchdog raises after idle_timeout.
* F-25: one bad payload cannot tear down either feed.
* F-02: PumpPortal re-probe while the fallback is healthy
  (adoption on success, discard on failure, clean stop, fallback
  failure falling through to the outer retry loop).
* F-05/F-23/F-24: per-endpoint enrichment limiters — lockouts and
  rewards are isolated per endpoint; transport / HTTP-status errors
  retry in place WITHOUT penalizing.
* F-21: a Stage A failure does not abort the enrichment cycle.
* F-04: Stage D is reached when the Stage A–C queues are empty.

Synthetic fixtures only: no network, no real PumpPortal connection
(the live runner owns the single allowed one), tmp DBs only.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    AuthoritySnapshot, Base, HolderSnapshot, ProviderHealth,
    SystemHealth, Token,
)
from ingestion.provider_manager import (
    ProviderManager, backoff_delay, build_session_factory,
)
from ingestion.pumpfun_listener import PumpFunListener

PUBLIC_URL = "https://public.example"
SHYFT_URL = "https://rpc.shyft.to?api_key=TESTKEY"


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'p2.db'}")
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


@pytest.fixture()
def manager(factory):
    return ProviderManager(session_factory=factory, providers_config={})


async def _wait_until(pred, timeout=3.0):
    waited = 0.0
    while not pred():
        await asyncio.sleep(0.01)
        waited += 0.01
        if waited > timeout:
            raise AssertionError("condition not met in time")


# ----------------------------------------------------------------------
# F-38: backoff jitter
# ----------------------------------------------------------------------

def test_backoff_delay_equal_jitter_bounds():
    for attempt, raw in [(0, 1.0), (1, 2.0), (3, 8.0), (10, 30.0)]:
        values = [backoff_delay(attempt) for _ in range(60)]
        # Equal jitter: raw/2 + uniform(0, raw/2) — never below half
        # the raw delay, never above it (cap applies to the raw value).
        assert all(raw / 2 <= v <= raw for v in values)
        assert min(values) < max(values)  # jitter actually varies


def test_backoff_delay_custom_base_and_cap():
    values = [backoff_delay(5, base=0.5, cap=3.0) for _ in range(40)]
    assert all(1.5 <= v <= 3.0 for v in values)


# ----------------------------------------------------------------------
# DB write failure visibility + F-22 pragmas
# ----------------------------------------------------------------------

def test_heartbeat_and_record_health_return_true_on_success(factory):
    mgr = ProviderManager(session_factory=factory, providers_config={})
    assert mgr.record_health("pumpportal", "ok", "fine", success=True) is True
    assert mgr.record_outage("pumpportal", "down") is None  # wrapper unchanged
    assert mgr.heartbeat("ingestion", "Running", "tick") is True
    session = factory()
    try:
        assert session.query(ProviderHealth).count() == 2
        assert session.query(SystemHealth).count() == 1
    finally:
        session.close()


class _BrokenSession:
    def add(self, _obj):
        pass

    def commit(self):
        raise RuntimeError("database is locked / disk full")

    def rollback(self):
        pass

    def close(self):
        pass


def test_heartbeat_and_record_health_return_false_on_write_failure():
    mgr = ProviderManager(session_factory=lambda: _BrokenSession(),
                          providers_config={})
    assert mgr.record_health("pumpportal", "ok", "x", success=True) is False
    assert mgr.heartbeat("ingestion") is False


def test_build_session_factory_applies_sqlite_pragmas(tmp_path):
    sf = build_session_factory(tmp_path / "wal.db")
    session = sf()
    try:
        conn = session.connection()
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30000
        # synchronous: 1 == NORMAL
        assert conn.exec_driver_sql("PRAGMA synchronous").scalar() == 1
    finally:
        session.close()


# ----------------------------------------------------------------------
# F-03 / F-25: PumpPortal idle watchdog + payload isolation
# ----------------------------------------------------------------------

class _FakePumpPortalWS:
    """Scripted websocket: yields queued messages, then goes silent."""

    def __init__(self, messages):
        self._messages = list(messages)
        self.sent = []

    async def send(self, data):
        self.sent.append(data)

    async def recv(self):
        if self._messages:
            return self._messages.pop(0)
        await asyncio.sleep(60)  # silent connection (wait_for cancels)
        raise AssertionError("unreachable")


def _stub_manager_ws(monkeypatch, manager, ws):
    async def _open():
        return ws

    async def _close():
        pass

    monkeypatch.setattr(manager, "open_pumpportal", _open)
    monkeypatch.setattr(manager, "close_pumpportal", _close)
    monkeypatch.setattr(manager, "record_success", lambda *a, **k: True)


def test_pumpportal_idle_timeout_raises(factory, manager, monkeypatch):
    ws = _FakePumpPortalWS([json.dumps({"message": "subscribed"})])
    _stub_manager_ws(monkeypatch, manager, ws)
    listener = PumpFunListener(manager, factory, idle_timeout_seconds=0.3)
    stop = asyncio.Event()

    async def main():
        with pytest.raises(ConnectionError, match="idle"):
            await asyncio.wait_for(listener._run_pumpportal_once(stop),
                                   timeout=5)

    asyncio.run(main())
    assert listener.stats["messages_received"] == 1
    assert listener.messages_received == 1
    assert listener.stats["last_message_monotonic"] is not None
    assert listener.last_message_monotonic is not None
    assert listener.stats["pumpportal_connected"] is False


def test_pumpportal_bad_payload_does_not_tear_down_feed(
        factory, manager, monkeypatch):
    ws = _FakePumpPortalWS([
        json.dumps({"txType": "create", "signature": "bad1"}),
        json.dumps({"txType": "create", "signature": "good1"}),
    ])
    _stub_manager_ws(monkeypatch, manager, ws)
    listener = PumpFunListener(manager, factory, idle_timeout_seconds=0.3)
    handled = []

    def flaky(payload):
        handled.append(payload["signature"])
        if payload["signature"] == "bad1":
            raise RuntimeError("malformed payload boom")

    monkeypatch.setattr(listener, "handle_pumpportal_payload", flaky)
    stop = asyncio.Event()

    async def main():
        # The loop survives the bad payload and only ends via the
        # idle watchdog once the scripted messages are exhausted.
        with pytest.raises(ConnectionError, match="idle"):
            await asyncio.wait_for(listener._run_pumpportal_once(stop),
                                   timeout=5)

    asyncio.run(main())
    assert handled == ["bad1", "good1"]  # loop continued past the error
    assert listener.stats["payload_errors"] == 1
    assert listener.stats["messages_received"] == 2


# ----------------------------------------------------------------------
# F-25: Solana fallback payload isolation
# ----------------------------------------------------------------------

class _FakeAsyncCM:
    def __init__(self, inner):
        self._inner = inner

    async def __aenter__(self):
        return self._inner

    async def __aexit__(self, *exc):
        return False


class _FakeFallbackWS:
    def __init__(self):
        self._count = 0

    async def send(self, _data):
        pass

    async def recv(self):
        self._count += 1
        if self._count <= 2:
            return json.dumps({"method": "logsNotification"})
        await asyncio.sleep(0.02)
        return json.dumps({"jsonrpc": "2.0", "id": 1, "result": 1})


def test_fallback_bad_notification_does_not_tear_down_feed(
        factory, manager, monkeypatch):
    import ingestion.pumpfun_listener as pl

    async def fake_connect(_url, **_kw):
        return _FakeAsyncCM(_FakeFallbackWS())

    monkeypatch.setattr(pl, "connect_websocket", fake_connect)
    monkeypatch.setattr(pl, "make_http_client",
                        lambda **kw: _FakeAsyncCM(object()))
    parse_calls = {"n": 0}

    def flaky_parse(_payload):
        parse_calls["n"] += 1
        if parse_calls["n"] == 1:
            raise RuntimeError("malformed notification boom")
        return None

    monkeypatch.setattr(pl, "parse_solana_logs_notification", flaky_parse)
    listener = PumpFunListener(manager, factory)
    stop = asyncio.Event()

    async def main():
        task = asyncio.ensure_future(listener.run_solana_fallback(stop))
        await _wait_until(lambda: parse_calls["n"] >= 2)
        assert listener.stats["payload_errors"] == 1
        assert listener.stats["fallback_active"] is True  # still alive
        stop.set()
        await asyncio.wait_for(task, timeout=5)
        assert listener.stats["fallback_active"] is False

    asyncio.run(main())


# ----------------------------------------------------------------------
# F-02: re-probe orchestration
# ----------------------------------------------------------------------

def _reprobe_listener(factory, manager, **kw):
    kw.setdefault("reprobe_interval_seconds", 0.05)
    kw.setdefault("reprobe_probation_seconds", 0.05)
    return PumpFunListener(manager, factory, **kw)


def test_reprobe_success_adopts_pumpportal_and_cancels_fallback(
        factory, manager, monkeypatch):
    listener = _reprobe_listener(factory, manager)
    state = {"primary_calls": 0, "fallback_running": False,
             "fallback_cancelled": False}

    async def fake_primary(stop_event):
        state["primary_calls"] += 1
        if state["primary_calls"] == 1:
            raise ConnectionError("pumpportal down")
        listener.stats["pumpportal_connected"] = True
        try:
            await stop_event.wait()
        finally:
            listener.stats["pumpportal_connected"] = False

    async def fake_fallback(stop_event):
        state["fallback_running"] = True
        try:
            await stop_event.wait()
        except asyncio.CancelledError:
            state["fallback_cancelled"] = True
            raise
        finally:
            state["fallback_running"] = False

    monkeypatch.setattr(listener, "_run_pumpportal_once", fake_primary)
    monkeypatch.setattr(listener, "run_solana_fallback", fake_fallback)
    stop = asyncio.Event()

    async def main():
        task = asyncio.ensure_future(listener.run(stop))
        await _wait_until(
            lambda: listener.stats["reprobe_successes"] == 1
            and state["fallback_cancelled"])
        assert listener.stats["reprobe_attempts"] >= 1
        assert state["fallback_running"] is False
        assert state["primary_calls"] == 2  # initial + adopted reprobe
        stop.set()
        await asyncio.wait_for(task, timeout=5)
        leftovers = [t for t in asyncio.all_tasks()
                     if t is not asyncio.current_task()]
        assert leftovers == []  # no orphan tasks

    asyncio.run(main())


def test_reprobe_failure_keeps_fallback_running(factory, manager,
                                                monkeypatch):
    listener = _reprobe_listener(factory, manager)
    state = {"primary_calls": 0, "fallback_running": False}

    async def fake_primary(stop_event):
        state["primary_calls"] += 1
        raise ConnectionError("pumpportal still down")

    async def fake_fallback(stop_event):
        state["fallback_running"] = True
        try:
            await stop_event.wait()
        finally:
            state["fallback_running"] = False

    monkeypatch.setattr(listener, "_run_pumpportal_once", fake_primary)
    monkeypatch.setattr(listener, "run_solana_fallback", fake_fallback)
    stop = asyncio.Event()

    async def main():
        task = asyncio.ensure_future(listener.run(stop))
        await _wait_until(lambda: listener.stats["reprobe_attempts"] >= 2)
        assert listener.stats["reprobe_successes"] == 0
        assert state["fallback_running"] is True  # fallback kept the feed
        assert state["primary_calls"] >= 3  # initial + >=2 reprobes
        stop.set()
        await asyncio.wait_for(task, timeout=5)
        leftovers = [t for t in asyncio.all_tasks()
                     if t is not asyncio.current_task()]
        assert leftovers == []

    asyncio.run(main())


def test_stop_during_fallback_exits_cleanly(factory, manager, monkeypatch):
    listener = _reprobe_listener(factory, manager,
                                 reprobe_interval_seconds=30.0)
    state = {"fallback_running": False}

    async def fake_primary(stop_event):
        raise ConnectionError("pumpportal down")

    async def fake_fallback(stop_event):
        state["fallback_running"] = True
        try:
            await stop_event.wait()
        finally:
            state["fallback_running"] = False

    monkeypatch.setattr(listener, "_run_pumpportal_once", fake_primary)
    monkeypatch.setattr(listener, "run_solana_fallback", fake_fallback)
    stop = asyncio.Event()

    async def main():
        task = asyncio.ensure_future(listener.run(stop))
        await _wait_until(lambda: state["fallback_running"])
        stop.set()
        # Prompt exit despite the 30 s reprobe interval.
        await asyncio.wait_for(task, timeout=5)
        assert listener.stats["reprobe_attempts"] == 0
        leftovers = [t for t in asyncio.all_tasks()
                     if t is not asyncio.current_task()]
        assert leftovers == []

    asyncio.run(main())


def test_fallback_failure_falls_through_to_pumpportal_retry(
        factory, manager, monkeypatch):
    listener = _reprobe_listener(factory, manager,
                                 reprobe_interval_seconds=30.0)
    state = {"primary_calls": 0}

    async def fake_primary(stop_event):
        state["primary_calls"] += 1
        if state["primary_calls"] == 1:
            raise ConnectionError("pumpportal down")
        await stop_event.wait()

    async def fake_fallback(stop_event):
        raise RuntimeError("fallback exploded")

    monkeypatch.setattr(listener, "_run_pumpportal_once", fake_primary)
    monkeypatch.setattr(listener, "run_solana_fallback", fake_fallback)
    stop = asyncio.Event()

    async def main():
        task = asyncio.ensure_future(listener.run(stop))
        # Fallback failure is recorded by _run_fallback_safely and the
        # outer loop retries PumpPortal after backoff (<= ~1 s jitter).
        await _wait_until(lambda: state["primary_calls"] >= 2, timeout=5)
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(main())
    session = factory()
    try:
        rows = session.query(ProviderHealth).filter_by(
            provider="solana_public_rpc").all()
        assert rows and "fallback failed" in (rows[-1].detail or "")
    finally:
        session.close()


# ----------------------------------------------------------------------
# F-05 / F-23 / F-24: per-endpoint enrichment limiters
# ----------------------------------------------------------------------

def _collector(factory):
    import ingestion.enrichment_collector as ec

    mgr = ProviderManager(session_factory=factory, providers_config={})
    mgr.solana_http_url = PUBLIC_URL
    mgr.shyft_rpc_url = SHYFT_URL
    collector = ec.EnrichmentCollector(mgr, factory)
    # Speed up pacing for tests; penalize() doubling stays observable.
    collector.limiter_public.interval = 0.01
    collector.limiter_shyft.interval = 0.01
    return collector


class _Resp:
    def __init__(self, status_code=200, body=None, status_exc=None):
        self.status_code = status_code
        self._body = body or {}
        self._status_exc = status_exc

    def json(self):
        return self._body

    def raise_for_status(self):
        if self._status_exc is not None:
            raise self._status_exc


class _Client:
    def __init__(self, handler):
        self._handler = handler
        self.calls = []

    async def post(self, url, json=None, timeout=None):
        self.calls.append(url)
        return self._handler(url)


def _ok_client():
    return _Client(lambda url: _Resp(200, {"result": "ok"}))


def test_public_lockout_does_not_block_shyft(factory):
    collector = _collector(factory)
    collector.limiter_public.penalize()
    assert collector.limiter_public.lockout_remaining > 0
    # A Shyft call flows despite the public lockout (F-05).
    result = asyncio.run(collector._rpc_via(
        _ok_client(), SHYFT_URL, "getHealth", [], 1))
    assert result == "ok"
    assert collector.limiter_shyft.lockout_remaining == 0
    # ...and the public lockout is untouched by the Shyft traffic.
    assert collector.limiter_public.lockout_remaining > 0


def test_shyft_success_does_not_clear_public_lockout(factory):
    collector = _collector(factory)
    collector.limiter_public.penalize()
    before = collector.limiter_public.lockout_remaining
    asyncio.run(collector._rpc_via(_ok_client(), SHYFT_URL,
                                   "getHealth", [], 1))
    # F-23: reward() applied only to Shyft's limiter.
    assert collector.limiter_public.lockout_remaining > 0
    assert collector.limiter_public.lockout_remaining <= before


def test_public_success_does_not_clear_shyft_lockout(factory):
    collector = _collector(factory)
    collector.limiter_shyft.penalize()
    assert collector.limiter_shyft.lockout_remaining > 0
    result = asyncio.run(collector._rpc_via(
        _ok_client(), PUBLIC_URL, "getHealth", [], 1))
    assert result == "ok"
    assert collector.limiter_shyft.lockout_remaining > 0


def test_transport_error_retries_without_penalizing(factory):
    collector = _collector(factory)

    def boom(_url):
        raise ConnectionError("proxy hiccup")

    with pytest.raises(ConnectionError):
        asyncio.run(collector._rpc_via(
            _Client(boom), PUBLIC_URL, "getHealth", [], 2))
    # F-24: no lockout, no interval doubling.
    assert collector.limiter_public.lockout_remaining == 0
    assert collector.limiter_public.interval == 0.01


def test_http_status_error_retries_without_penalizing(factory):
    collector = _collector(factory)
    request = httpx.Request("POST", PUBLIC_URL)
    response = httpx.Response(500, request=request)
    exc = httpx.HTTPStatusError("server error", request=request,
                                response=response)
    client = _Client(lambda url: _Resp(500, {}, status_exc=exc))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(collector._rpc_via(
            client, PUBLIC_URL, "getHealth", [], 2))
    assert len(client.calls) == 2  # retried in place
    assert collector.limiter_public.lockout_remaining == 0
    assert collector.limiter_public.interval == 0.01


def test_rate_limit_penalizes_only_that_endpoint(factory):
    import ingestion.enrichment_collector as ec

    collector = _collector(factory)
    client = _Client(lambda url: _Resp(429, {}))
    with pytest.raises(ec.RateLimitedError):
        asyncio.run(collector._rpc_via(
            client, PUBLIC_URL, "getHealth", [], 3))
    assert collector.limiter_public.lockout_remaining > 0
    assert collector.limiter_shyft.lockout_remaining == 0


# ----------------------------------------------------------------------
# F-21 / F-04: enrichment cycle staging
# ----------------------------------------------------------------------

def _add_token(factory, mint, **kw):
    session = factory()
    try:
        session.add(Token(mint=mint, creator_wallet="CreatorP2", **kw))
        session.commit()
    finally:
        session.close()


def _bundle_ready_token(factory, mint="MintBundleP2"):
    """A token invisible to Stages A–C (authority + holder snapshots
    banked, slot known) but with no bundle observation yet."""
    _add_token(factory, mint, slot=777, creation_signature="sigBundleP2")
    now = datetime.now(timezone.utc)
    session = factory()
    try:
        session.add(AuthoritySnapshot(
            mint=mint, mint_authority="revoked", freeze_authority="revoked",
            snapshot_at=now, source="test"))
        session.add(HolderSnapshot(mint=mint, snapshot_at=now))
        session.commit()
    finally:
        session.close()
    return mint


def _patch_cycle_io(monkeypatch, collector, bundle_calls):
    import ingestion.enrichment_collector as ec

    monkeypatch.setattr(ec, "make_http_client",
                        lambda **kw: _FakeAsyncCM(object()))

    async def fake_bundle(_client, token):
        bundle_calls.append(token.mint)
        return True

    monkeypatch.setattr(collector, "bundle_one", fake_bundle)


def test_stage_a_failure_does_not_abort_cycle(factory, monkeypatch):
    import ingestion.enrichment_collector as ec

    mgr = ProviderManager(session_factory=factory, providers_config={})
    collector = ec.EnrichmentCollector(mgr, factory)
    _add_token(factory, "MintStageAP2")  # Stage A work, nothing else
    bundle_mint = _bundle_ready_token(factory)
    bundle_calls = []
    _patch_cycle_io(monkeypatch, collector, bundle_calls)

    async def boom(_client, _mints):
        raise RuntimeError("getMultipleAccounts exploded")

    monkeypatch.setattr(collector, "_fetch_mint_facts", boom)
    # F-21: the cycle completes instead of raising, Stage D still runs.
    asyncio.run(collector._cycle())
    assert collector.stats["failed"] == 1  # the one-mint Stage A batch
    assert bundle_calls == [bundle_mint]
    assert collector.stats["bundled"] == 1


def test_stage_d_reached_when_stage_queues_empty(factory, monkeypatch):
    import ingestion.enrichment_collector as ec

    mgr = ProviderManager(session_factory=factory, providers_config={})
    collector = ec.EnrichmentCollector(mgr, factory)
    bundle_mint = _bundle_ready_token(factory)
    authority_q, holder_q, create_q = collector._stage_queues()
    assert authority_q == [] and holder_q == [] and create_q == []
    bundle_calls = []
    _patch_cycle_io(monkeypatch, collector, bundle_calls)
    # F-04: with A–C empty the cycle used to return before Stage D.
    asyncio.run(collector._cycle())
    assert bundle_calls == [bundle_mint]
    assert collector.stats["bundled"] == 1
