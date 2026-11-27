"""Phase 2 reliability tests — supervised tasks, heartbeat failure
detection, single-instance lock, and health metrics.

Temp DBs / test doubles only; the production DB is never touched.

PAPER TRADING ONLY.
"""
import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest

from backend.database.schema import ProviderHealth, SystemHealth, TokenEvent
from ingestion.provider_manager import build_session_factory
from monitoring.health import format_summary, health_summary
from runner import paper_trader as pt
from runner.paper_trader import PaperTrader


def _trader(tmp_path, sf, **kw):
    kw.setdefault("enable_ingestion", False)
    kw.setdefault("enable_dexscreener", False)
    kw.setdefault("export_dir", tmp_path / "exports")
    kw.setdefault("controls_path", tmp_path / "emergency_halt.json")
    return PaperTrader(session_factory=sf, **kw)


# ----------------------------------------------------------------------
# F-29: supervised tasks
# ----------------------------------------------------------------------

def test_supervised_task_raises_once_is_restarted_and_shutdown_prompt(tmp_path):
    sf = build_session_factory(tmp_path / "sup1.db")
    trader = _trader(tmp_path, sf)
    calls = {"n": 0}
    second_started = asyncio.Event()

    async def _raise():
        raise RuntimeError("boom")

    async def _wait():
        second_started.set()
        await trader.stop_event.wait()

    def factory():
        calls["n"] += 1
        return _raise() if calls["n"] == 1 else _wait()

    async def scenario():
        task = trader._spawn_supervised("flaky", factory)
        try:
            await asyncio.wait_for(second_started.wait(), timeout=10)
            assert trader.stats["task_restarts"] >= 1
            assert calls["n"] >= 2
            start = time.monotonic()
            trader.stop()
            await asyncio.wait_for(task, timeout=5)
            assert time.monotonic() - start < 4.0
        finally:
            if not task.done():
                task.cancel()

    asyncio.run(scenario())
    assert trader.stats["task_restarts"] >= 1


def test_supervised_task_returning_immediately_is_not_hot_looped(tmp_path):
    sf = build_session_factory(tmp_path / "sup2.db")
    trader = _trader(tmp_path, sf)
    calls = {"n": 0}

    async def _noop():
        return None

    def factory():
        calls["n"] += 1
        return _noop()

    async def scenario():
        task = trader._spawn_supervised("returner", factory)
        try:
            await asyncio.sleep(2.5)
            # Backoff (1s, then 2s, ...) must apply: a hot loop would
            # produce thousands of calls in 2.5s.
            assert 2 <= calls["n"] <= 4
            assert trader.stats["task_restarts"] >= 1
            start = time.monotonic()
            trader.stop()
            await asyncio.wait_for(task, timeout=5)
            # Stop during the backoff wait must be prompt, not wait it out
            # beyond the current (<=2s) delay by much / hang.
            assert time.monotonic() - start < 4.0
        finally:
            if not task.done():
                task.cancel()

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# Heartbeat robustness / DB write failure detection
# ----------------------------------------------------------------------

def test_heartbeat_loop_survives_failures_and_counts_them(tmp_path):
    sf = build_session_factory(tmp_path / "hb.db")
    trader = _trader(tmp_path, sf, heartbeat_interval=0.05)
    calls = {"n": 0}
    details = []

    def fake_heartbeat(component, status="Running", detail=None):
        calls["n"] += 1
        details.append(detail)
        if calls["n"] == 1:
            raise RuntimeError("db write blew up")
        if calls["n"] == 2:
            return False
        return None

    trader.manager.heartbeat = fake_heartbeat

    async def scenario():
        task = asyncio.create_task(trader._heartbeat_loop(trader.stop_event))
        try:
            for _ in range(200):  # up to ~10s
                await asyncio.sleep(0.05)
                if calls["n"] >= 5:
                    break
            assert calls["n"] >= 5, "heartbeat loop died on a failure"
            assert trader.stats["db_write_failures"] >= 2
            trader.stop()
            await asyncio.wait_for(task, timeout=5)
        finally:
            if not task.done():
                task.cancel()

    asyncio.run(scenario())
    assert trader.stats["db_write_failures"] >= 2
    # Detail string carries the new counters additively.
    good = [d for d in details if d and "task_restarts=" in d]
    assert good
    assert "db_write_failures=" in good[-1]
    assert "sniper_pending=0" in good[-1]


# ----------------------------------------------------------------------
# F-30: single-instance lock
# ----------------------------------------------------------------------

def test_instance_lock_second_acquire_returns_none(tmp_path):
    lock_path = tmp_path / "logs" / "runner.lock"
    first = pt.acquire_instance_lock(lock_path)
    assert first is not None
    try:
        second = pt.acquire_instance_lock(lock_path)
        assert second is None
    finally:
        first.close()
    # After release the lock can be taken again.
    third = pt.acquire_instance_lock(lock_path)
    assert third is not None
    third.close()


# ----------------------------------------------------------------------
# Health summary metrics (F-48 + Phase 2 monitoring)
# ----------------------------------------------------------------------

def test_health_summary_metrics_on_seeded_db(tmp_path):
    sf = build_session_factory(tmp_path / "health.db")
    now = datetime.now(timezone.utc)
    session = sf()
    try:
        # Previous run (ends across a >300s gap) then the current run:
        # heartbeats at -1000, -900 | -100, -50, -10 seconds.
        for offset, status in ((1000, "Running"), (900, "Running"),
                               (100, "Running"), (50, "Running"),
                               (10, "Running")):
            session.add(SystemHealth(
                component="paper_trader", status=status,
                last_heartbeat=now - timedelta(seconds=offset),
                detail="hb", _ts_=now - timedelta(seconds=offset)))
        session.add(SystemHealth(
            component="ingestion", status="Running",
            last_heartbeat=now - timedelta(seconds=5),
            detail="ing", _ts_=now - timedelta(seconds=5)))
        # Providers: latest dexscreener row is an outage, but an earlier
        # success must survive as last_success_at. One old ok row (>24h)
        # must not count in the 24h metrics.
        # Insertion order matters: the latest row is the highest id.
        session.add(ProviderHealth(
            provider="dexscreener", status="ok",
            last_success_at=now - timedelta(hours=48), detail="old",
            _ts_=now - timedelta(hours=48)))
        session.add(ProviderHealth(
            provider="dexscreener", status="ok",
            last_success_at=now - timedelta(hours=1), detail="ok",
            _ts_=now - timedelta(hours=1)))
        session.add(ProviderHealth(
            provider="dexscreener", status="outage",
            last_success_at=None, detail="down",
            _ts_=now - timedelta(minutes=30)))
        session.add(TokenEvent(
            mint="MetricMint", signature="metric-sig", event_id="metric-e1",
            event_type="CREATE", _ts_=now - timedelta(seconds=20)))
        session.commit()
    finally:
        session.close()

    summary = health_summary(sf, now=now)

    # Existing shape unchanged.
    assert summary["paper_only"] is True
    assert summary["db_ok"] is True
    assert summary["runner_alive"] is True
    assert summary["runner_heartbeat_age_seconds"] == pytest.approx(10.0, abs=2.0)
    assert summary["components"]["paper_trader"]["status"] == "Running"
    assert summary["components"]["ingestion"]["status"] == "Running"
    assert summary["providers"]["dexscreener"]["status"] == "outage"
    assert summary["providers"]["dexscreener"]["last_success_at"] is not None
    assert "tokens_tracked" in summary and "open_paper_positions" in summary

    metrics = summary["metrics"]
    # Uptime walk stops at the 800s gap: newest (-10) back to -100 = 90s.
    assert metrics["runner_uptime_seconds"] == pytest.approx(90.0, abs=2.0)
    assert metrics["last_event_at"] is not None
    assert metrics["last_event_age_seconds"] == pytest.approx(20.0, abs=2.0)
    assert metrics["provider_ok_events_24h"] == 1
    assert metrics["provider_outage_events_24h"] == 1
    assert metrics["db_query_latency_ms"] is not None
    assert metrics["db_query_latency_ms"] >= 0

    text = format_summary(summary)
    assert "database: OK" in text
    assert "runner (paper_trader): ALIVE" in text
    assert "metrics:" in text
    assert "provider_ok_24h=1" in text
    assert "provider_outage_24h=1" in text


def test_health_summary_metrics_empty_db(tmp_path):
    sf = build_session_factory(tmp_path / "empty.db")
    summary = health_summary(sf)
    assert summary["db_ok"] is True
    assert summary["metrics"]["runner_uptime_seconds"] is None
    assert summary["metrics"]["last_event_at"] is None
    assert summary["metrics"]["last_event_age_seconds"] is None
    assert summary["metrics"]["provider_ok_events_24h"] == 0
    assert summary["metrics"]["provider_outage_events_24h"] == 0
