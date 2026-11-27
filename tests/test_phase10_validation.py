"""Phase 10 validation tests — named acceptance items.

Each test exercises the REAL subsystem code paths (provider manager /
listener reprobe orchestration, enrichment limiters, auditor, paper
executor, exit sweep, strategy evaluation, feature engine, scoring /
reputation, health summary) against temp DBs and synthetic fixtures,
in the style of the earlier phase test files. No network, no live DB,
no live runner.

PAPER TRADING ONLY.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    Base, PaperFill, PaperOrder, PaperPosition, PaperTrade,
    StrategyDecision, SystemHealth, Token,
)
from execution import bonding_curve_simulator as curve
from execution.fill_engine import Order, StaticStateProvider
from execution.paper_executor import PaperExecutor
from execution.transaction_costs import (
    CURVE_CREATOR_FEE_RATE, CURVE_FEE_RATE, CURVE_PROTOCOL_FEE_RATE,
    cost_breakdown, network_costs,
)
from ingestion.provider_manager import ProviderManager, build_session_factory

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
PUBLIC_URL = "https://public.example"
SHYFT_URL = "https://rpc.shyft.to?api_key=TESTKEY"
NET = network_costs()


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'p10.db'}")
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'p10s.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


@pytest.fixture()
def manager(factory):
    return ProviderManager(session_factory=factory, providers_config={})


async def _wait_until(pred, timeout=5.0):
    waited = 0.0
    while not pred():
        await asyncio.sleep(0.01)
        waited += 0.01
        if waited > timeout:
            raise AssertionError("condition not met in time")


def _trader(tmp_path, sf, name="trader"):
    from runner.paper_trader import PaperTrader
    return PaperTrader(
        session_factory=sf, enable_ingestion=False, enable_dexscreener=False,
        export_dir=tmp_path / f"exports-{name}",
        controls_path=tmp_path / f"halt-{name}.json")


# ----------------------------------------------------------------------
# 1. Provider disconnect recovery: fallback engages, feed survives
# ----------------------------------------------------------------------

def test_provider_disconnect_recovery(factory, manager, monkeypatch):
    from ingestion.pumpfun_listener import PumpFunListener
    listener = PumpFunListener(manager, factory,
                               reprobe_interval_seconds=0.05,
                               reprobe_probation_seconds=0.05)
    state = {"primary_calls": 0, "fallback_running": False, "processed": 0}

    async def fake_primary(stop_event):
        state["primary_calls"] += 1
        raise ConnectionError("pumpportal disconnected")

    async def fake_fallback(stop_event):
        # The fallback keeps processing events while the primary is down.
        state["fallback_running"] = True
        try:
            while not stop_event.is_set():
                state["processed"] += 1
                await asyncio.sleep(0.01)
        finally:
            state["fallback_running"] = False

    monkeypatch.setattr(listener, "_run_pumpportal_once", fake_primary)
    monkeypatch.setattr(listener, "run_solana_fallback", fake_fallback)
    stop = asyncio.Event()

    async def main():
        task = asyncio.ensure_future(listener.run(stop))
        try:
            await _wait_until(lambda: state["fallback_running"]
                              and state["processed"] >= 3
                              and listener.stats["reprobe_attempts"] >= 1)
            # Feed is alive on the fallback, primary is being re-probed,
            # and the listener task itself has NOT torn down.
            assert not task.done()
            assert listener.stats["reprobe_successes"] == 0
            assert state["primary_calls"] >= 2  # initial + reprobe(s)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=5)

    asyncio.run(main())
    assert state["processed"] >= 3


# ----------------------------------------------------------------------
# 2. Provider reconnect: successful re-probe adopts the primary again
# ----------------------------------------------------------------------

def test_provider_reconnect(factory, manager, monkeypatch):
    from ingestion.pumpfun_listener import PumpFunListener
    listener = PumpFunListener(manager, factory,
                               reprobe_interval_seconds=0.05,
                               reprobe_probation_seconds=0.05)
    state = {"primary_calls": 0, "fallback_cancelled": False}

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
        try:
            await stop_event.wait()
        except asyncio.CancelledError:
            state["fallback_cancelled"] = True
            raise

    monkeypatch.setattr(listener, "_run_pumpportal_once", fake_primary)
    monkeypatch.setattr(listener, "run_solana_fallback", fake_fallback)
    stop = asyncio.Event()

    async def main():
        task = asyncio.ensure_future(listener.run(stop))
        try:
            await _wait_until(lambda: listener.stats["reprobe_successes"] == 1
                              and state["fallback_cancelled"])
            assert state["primary_calls"] == 2  # initial + adopted reprobe
            assert listener.stats["pumpportal_connected"] is True
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=5)
        leftovers = [t for t in asyncio.all_tasks()
                     if t is not asyncio.current_task()]
        assert leftovers == []

    asyncio.run(main())


# ----------------------------------------------------------------------
# 3. HTTP 429 handling: penalizes only that endpoint, falls back
# ----------------------------------------------------------------------

class _Resp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _Client:
    def __init__(self, handler):
        self._handler = handler
        self.calls = []

    async def post(self, url, json=None, timeout=None):
        self.calls.append(url)
        return self._handler(url)


def _collector(factory):
    import ingestion.enrichment_collector as ec
    mgr = ProviderManager(session_factory=factory, providers_config={})
    mgr.solana_http_url = PUBLIC_URL
    mgr.shyft_rpc_url = SHYFT_URL
    collector = ec.EnrichmentCollector(mgr, factory)
    collector.limiter_public.interval = 0.01
    collector.limiter_shyft.interval = 0.01
    return collector


def test_http_429_handling(factory):
    import ingestion.enrichment_collector as ec
    collector = _collector(factory)

    # (a) A 429 on the public endpoint penalizes ONLY that endpoint.
    client = _Client(lambda url: _Resp(429, {}))
    with pytest.raises(ec.RateLimitedError):
        asyncio.run(collector._rpc_via(client, PUBLIC_URL, "getHealth", [], 3))
    assert collector.limiter_public.lockout_remaining > 0
    assert collector.limiter_shyft.lockout_remaining == 0

    # (b) A 429 from the primary (Shyft) falls back to the public
    # endpoint for the same call, without locking the fallback out.
    collector2 = _collector(factory)

    def shyft_429(url):
        if "shyft" in url:
            return _Resp(429, {})
        return _Resp(200, {"result": "via-public"})

    client2 = _Client(shyft_429)
    result = asyncio.run(collector2._rpc(client2, "getHealth", []))
    assert result == "via-public"
    assert client2.calls == [SHYFT_URL, PUBLIC_URL]
    assert collector2.limiter_public.lockout_remaining == 0
    assert collector2._rpc_endpoints() == [PUBLIC_URL]  # shyft suspended


# ----------------------------------------------------------------------
# 4. Malformed incoming events: no crash, no records, no PASS
# ----------------------------------------------------------------------

class _FakePumpPortalWS:
    def __init__(self, messages):
        self._messages = list(messages)
        self.sent = []

    async def send(self, data):
        self.sent.append(data)

    async def recv(self):
        if self._messages:
            return self._messages.pop(0)
        await asyncio.sleep(60)
        raise AssertionError("unreachable")


def test_malformed_incoming_events(factory, manager, monkeypatch, session):
    from ingestion.pumpfun_listener import PumpFunListener

    ws = _FakePumpPortalWS([
        json.dumps({"txType": "create", "signature": "bad1"}),
        json.dumps({"txType": "create", "signature": "good1"}),
    ])

    async def _open():
        return ws

    async def _close():
        pass

    monkeypatch.setattr(manager, "open_pumpportal", _open)
    monkeypatch.setattr(manager, "close_pumpportal", _close)
    monkeypatch.setattr(manager, "record_success", lambda *a, **k: True)
    listener = PumpFunListener(manager, factory, idle_timeout_seconds=0.3)
    handled = []

    def flaky(payload):
        handled.append(payload["signature"])
        if payload["signature"] == "bad1":
            raise RuntimeError("malformed payload boom")

    monkeypatch.setattr(listener, "handle_pumpportal_payload", flaky)
    stop = asyncio.Event()

    async def main():
        with pytest.raises(ConnectionError, match="idle"):
            await asyncio.wait_for(listener._run_pumpportal_once(stop),
                                   timeout=5)

    asyncio.run(main())
    # The bad payload did not tear the feed down: the good one after it
    # was still processed, and the error was counted, not fatal.
    assert handled == ["bad1", "good1"]
    assert listener.stats["payload_errors"] == 1
    assert listener.stats["messages_received"] == 2
    s = factory()
    try:
        assert s.query(Token).count() == 0  # no records from the bad payload
    finally:
        s.close()

    # Corrupt stored snapshot payload: auditor degrades, never PASSes.
    from auditor import token_safety
    from backend.database.schema import AuthoritySnapshot, HolderSnapshot
    session.add(Token(mint="P10Corrupt", creator_wallet="C1",
                      creation_signature="p10-corrupt", status="CREATED"))
    session.add(AuthoritySnapshot(mint="P10Corrupt", mint_authority="revoked",
                                  freeze_authority="revoked", snapshot_at=T0,
                                  source="test"))
    session.add(HolderSnapshot(mint="P10Corrupt", holder_count=100,
                               top10_concentration_pct=10.0,
                               developer_holdings_pct=1.0, snapshot_at=T0,
                               raw_payload="{this is not json"))
    session.commit()
    res = token_safety.audit_token(session, "P10Corrupt")
    assert res["overall_classification"] != "SAFE_FOR_RESEARCH"
    delegation = [c for c in res["checks"] if c["check_name"] == "delegation"]
    assert delegation and delegation[0]["status"] != "PASS"


# ----------------------------------------------------------------------
# 5. Database contention: WAL + busy_timeout lets a second writer finish
# ----------------------------------------------------------------------

def test_database_contention(tmp_path):
    sf = build_session_factory(tmp_path / "contended.db")
    s1 = sf()
    try:
        conn = s1.connection()
        # The factory's pragmas are the contention mechanism under test.
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30000
        s1.add(Token(mint="LockMintA", creator_wallet="WriterA"))
        s1.flush()  # write transaction open, lock held, NOT committed

        done = threading.Event()
        errors = []

        def second_writer():
            s2 = sf()
            try:
                s2.add(Token(mint="LockMintB", creator_wallet="WriterB"))
                s2.commit()
                done.set()
            except Exception as exc:  # noqa: BLE001 - recorded & asserted
                errors.append(exc)
            finally:
                s2.close()

        thread = threading.Thread(target=second_writer, daemon=True)
        thread.start()
        time.sleep(0.5)
        # Blocked by the held lock (busy_timeout), NOT failed fast.
        assert not done.is_set()
        assert errors == []
        s1.commit()  # release the lock
        thread.join(timeout=35)
        assert done.is_set(), "second writer never completed"
        assert errors == []
    finally:
        s1.close()
    check = sf()
    try:
        mints = {t.mint for t in check.query(Token).all()}
        assert mints == {"LockMintA", "LockMintB"}  # nothing corrupted/lost
    finally:
        check.close()


# ----------------------------------------------------------------------
# 6. Runner process termination: supervised task restarts, prompt shutdown
# ----------------------------------------------------------------------

def test_runner_process_termination(tmp_path):
    sf = build_session_factory(tmp_path / "sup.db")
    trader = _trader(tmp_path, sf)
    calls = {"n": 0}
    second_started = asyncio.Event()

    async def _raise():
        raise RuntimeError("supervised task died")

    async def _wait():
        second_started.set()
        await trader.stop_event.wait()

    def factory_fn():
        calls["n"] += 1
        return _raise() if calls["n"] == 1 else _wait()

    async def scenario():
        task = trader._spawn_supervised("flaky", factory_fn)
        try:
            await asyncio.wait_for(second_started.wait(), timeout=10)
            assert trader.stats["task_restarts"] >= 1
            assert calls["n"] >= 2
            start = time.monotonic()
            trader.stop()
            await asyncio.wait_for(task, timeout=5)
            assert time.monotonic() - start < 4.0  # prompt, no hang/hot loop
        finally:
            if not task.done():
                task.cancel()

    asyncio.run(scenario())
    assert trader.stats["task_restarts"] >= 1


# ----------------------------------------------------------------------
# 7. Stale heartbeat detection
# ----------------------------------------------------------------------

def test_stale_heartbeat_detection(tmp_path):
    from monitoring.health import health_summary
    sf = build_session_factory(tmp_path / "health.db")
    now = datetime.now(timezone.utc)
    s = sf()
    try:
        s.add(SystemHealth(component="paper_trader", status="Running",
                           last_heartbeat=now - timedelta(hours=2),
                           detail="old", _ts_=now - timedelta(hours=2)))
        s.commit()
    finally:
        s.close()

    stale = health_summary(sf, now=now)
    assert stale["db_ok"] is True
    assert stale["runner_alive"] is False
    assert stale["components"]["paper_trader"]["stale"] is True
    assert stale["runner_heartbeat_age_seconds"] == pytest.approx(7200, abs=5)

    s = sf()
    try:
        s.add(SystemHealth(component="paper_trader", status="Running",
                           last_heartbeat=now, detail="fresh", _ts_=now))
        s.commit()
    finally:
        s.close()

    fresh = health_summary(sf, now=now)
    assert fresh["runner_alive"] is True
    assert fresh["components"]["paper_trader"]["stale"] is False


# ----------------------------------------------------------------------
# 8. Open position observation priority
# ----------------------------------------------------------------------

def test_open_position_observation(factory, manager):
    from ingestion.historical_collector import HistoricalCollector
    oldest = "OldestPositionMintP10"
    closed = "ClosedPositionMintP10"
    s = factory()
    try:
        s.add(Token(mint=oldest, creator_wallet="CreatorP10"))
        s.add(Token(mint=closed, creator_wallet="CreatorP10"))
        for i in range(40):
            s.add(Token(mint=f"NewerTokenP10-{i:03d}", creator_wallet="CreatorP10"))
        s.add(PaperPosition(strategy="launch_sniper", mint=oldest,
                            status="OPEN", quantity=1.0, entry_price=3.0e-8))
        s.add(PaperPosition(strategy="launch_sniper", mint=closed,
                            status="CLOSED", quantity=1.0, entry_price=3.0e-8))
        s.commit()
    finally:
        s.close()

    collector = HistoricalCollector(manager, factory, max_mints_per_cycle=10)
    assert collector.priority_mints() == [oldest]
    targets = collector.tracked_mints()
    assert targets[0] == oldest and oldest in targets
    assert closed not in collector.priority_mints()
    assert len(targets) == 10


# ----------------------------------------------------------------------
# 9. Scheduled exit evaluation: sweep covers young + aged positions
# ----------------------------------------------------------------------

def test_scheduled_exit_evaluation(tmp_path):
    sf = build_session_factory(tmp_path / "sweep.db")
    trader = _trader(tmp_path, sf)
    now = datetime.now(timezone.utc)

    # Young position, mint never observed: the sweep still evaluates it
    # and records the mark staleness on the position row.
    mint = "YoungMintP10"
    trader.provider.seed_create(mint)
    result = trader.executor.execute(Order(
        strategy="launch_sniper", mint=mint, side="BUY",
        decision_time=now, size_sol=0.05, assumed_latency_ms=0.0))
    assert result.status in ("FILLED", "PARTIAL")
    trader._sweep_time_exits()
    s = sf()
    try:
        row = s.query(PaperPosition).filter_by(mint=mint).one()
        assert row.exit_stale == 1 and row.exit_stale_at is not None
        assert row.status == "OPEN"  # young: evaluated, not time-exited
    finally:
        s.close()
    assert trader.executor.open_position("launch_sniper", mint) is not None

    # Aged 4h: the same sweep fires an exit even though no fresh
    # observation ever arrived. (Dynamic exits, DYNAMIC_EXIT_DESIGN.md
    # §1: the live stack is now the dynamic variant, whose stagnation
    # rule — no new peak for 45 min at < +2% gain — is what closes a
    # dead aged position; peak_at ages with opened_at, as the §3
    # restore fallback sets it for a flat position.)
    pos = trader.executor.open_position("launch_sniper", mint)
    pos.opened_at = now - timedelta(hours=4)
    pos.peak_at = now - timedelta(hours=4)
    trader._sweep_time_exits()
    assert trader.executor.open_position("launch_sniper", mint) is None
    s = sf()
    try:
        trade = s.query(PaperTrade).filter_by(mint=mint).one()
        assert trade.status == "CLOSED"
    finally:
        s.close()


# ----------------------------------------------------------------------
# 10. All five strategies evaluated (decision or explicit status each)
# ----------------------------------------------------------------------

FIVE_IDS = ["launch_sniper", "graduation_dip", "momentum_confirmation",
            "hybrid_adaptive", "wallet_following"]


def _all_strategies():
    from strategies.graduation_dip import GraduationDip
    from strategies.hybrid_adaptive import HybridAdaptive
    from strategies.launch_sniper import LaunchSniper
    from strategies.momentum_confirmation import MomentumConfirmation
    from strategies.wallet_following import WalletFollowing
    return [LaunchSniper(), GraduationDip(), MomentumConfirmation(),
            HybridAdaptive(), WalletFollowing()]


def test_all_five_strategies_evaluated(session):
    from strategies.availability import strategy_availability
    from strategies.base_strategy import StrategyContext
    from strategies.status import strategy_statuses

    # Empty store: availability probes honestly report what is missing;
    # the evaluation cycle must still RECORD a decision per strategy
    # (DATA SOURCE UNAVAILABLE where the strategy gates on it), never
    # silently skip one.
    avail = strategy_availability(session)
    assert set(avail) == set(FIVE_IDS)
    ctx = StrategyContext(
        mint="P10AllFive", decision_time=T0, features={},
        feature_available_at={}, audit=None,
        extra={"data_availability": avail})
    decisions = [s.evaluate(ctx, session=session) for s in _all_strategies()]
    assert [d.strategy_id for d in decisions] == FIVE_IDS

    rows = session.query(StrategyDecision).filter_by(mint="P10AllFive").all()
    assert {r.strategy for r in rows} == set(FIVE_IDS)
    assert len(rows) == 5
    by_id = {d.strategy_id: d for d in decisions}
    for sid in ("graduation_dip", "momentum_confirmation", "wallet_following"):
        assert by_id[sid].decision == "WAIT"
        assert "DATA SOURCE UNAVAILABLE" in by_id[sid].reason

    statuses = strategy_statuses(session)
    assert [s["id"] for s in statuses] == FIVE_IDS
    for entry in statuses:
        assert entry["status"] in ("EVALUATING", "DATA_SOURCE_UNAVAILABLE")
        assert isinstance(entry["decisions_total"], int)


# ----------------------------------------------------------------------
# 11. Independent strategy decisions
# ----------------------------------------------------------------------

def test_independent_strategy_decisions(session):
    from strategies.base_strategy import StrategyContext
    features = {
        "mint_authority": "revoked", "freeze_authority": "revoked",
        "dev_buy_pct": 3.0, "creator_initial_allocation": 3.0,
        "deployer_reputation_score": 80.0, "creator_sample_size": 12,
        "creator_classification": "established",
        "liquidity_locked_pct": 100.0, "liquidity_burned_pct": 0.0,
        "pool_age_minutes": 30.0, "developer_holdings_pct": 2.0,
        "top10_concentration_pct": 10.0, "largest_bundle_group_size": 3,
        "insider_concentration_pct": 5.0, "high_10m_price": 1.0,
        "current_price": 0.85, "unique_sell_buy_ratio_5m": 1.0,
        "sell_pressure_stabilising": True,
        "unique_buyers_series": [10, 25, 45, 60],
        "volume_series": [1.0, 2.0, 3.0, 4.0],
        "buy_sell_imbalance_series": [0.1, 0.3, 0.5],
        "tx_count_series": [10, 12, 15],
        "price_swing_pct": 10.0, "insider_selling_trend": "declining",
    }
    ctx = StrategyContext(mint="P10Indep", decision_time=T0, features=features,
                          feature_available_at={}, audit=None, extra={})
    decisions = [s.evaluate(ctx, session=session) for s in _all_strategies()]
    by_id = {d.strategy_id: d.decision for d in decisions}
    # Same input, genuinely independent calls: the sniper BUYs while
    # wallet_following (no qualified wallet in context) does not copy it.
    assert by_id["launch_sniper"] == "BUY"
    assert by_id["wallet_following"] in ("WAIT", "REJECT")
    assert len(set(by_id.values())) >= 2
    rows = session.query(StrategyDecision).filter_by(mint="P10Indep").all()
    assert len(rows) == 5
    assert {r.strategy for r in rows} == set(FIVE_IDS)
    stored = {r.strategy: r.decision for r in rows}
    assert stored == by_id  # each strategy's own decision persisted as-is


# ----------------------------------------------------------------------
# 12. No future information leakage (point-in-time features)
# ----------------------------------------------------------------------

def test_no_future_information_leakage(session):
    from backend.database.schema import HolderSnapshot
    from scoring.feature_engine import build_features
    session.add(Token(mint="P10Leak", creator_wallet="CLeak",
                      creation_signature="sig-leak", block_time=T0,
                      status="CREATED"))
    session.add(HolderSnapshot(mint="P10Leak", top10_concentration_pct=20.0,
                               developer_holdings_pct=3.0,
                               snapshot_at=T0 + timedelta(hours=1)))
    session.commit()
    as_of = T0 + timedelta(hours=2)
    before = build_features(session, "P10Leak", as_of=as_of, commit=False)
    assert before["features"]["top10_concentration_pct"] == 20.0

    # Insert FUTURE data (after as_of) and recompute as-of the same time:
    # the point-in-time result must be byte-identical for that feature.
    session.add(HolderSnapshot(mint="P10Leak", top10_concentration_pct=90.0,
                               developer_holdings_pct=40.0,
                               snapshot_at=T0 + timedelta(days=5)))
    session.commit()
    after = build_features(session, "P10Leak", as_of=as_of, commit=False)
    assert after["features"]["top10_concentration_pct"] == 20.0
    assert after["features"]["developer_holdings_pct"] == 3.0
    assert after["features"] == before["features"]


# ----------------------------------------------------------------------
# 13. No stale data treated as fresh
# ----------------------------------------------------------------------

def test_no_stale_data_treated_as_fresh(session):
    from risk.emergency_controls import EmergencyControls
    from risk.portfolio_limits import PortfolioLimits
    from runner.market_state import ReconstructedStateProvider

    # (a) Risk limits block entries on stale market data.
    import tempfile, pathlib
    controls = EmergencyControls(path=pathlib.Path(tempfile.mkdtemp()) / "h.json")
    lim = PortfolioLimits(controls=controls)
    stale = lim.check_entry(session, "s", "M", 0.5, [], T0,
                            market_data_age_seconds=10_000)
    assert not stale.allowed and any("stale" in r for r in stale.reasons)
    assert lim.check_entry(session, "s", "M", 0.5, [], T0,
                           market_data_age_seconds=5).allowed

    # (b) Reconstructed state with no observation is stale by definition;
    # a fresh observation is fresh inside the window and stale after it.
    provider = ReconstructedStateProvider()
    provider.seed_create("P10Stale", {})
    assert provider.observation_age_seconds("P10Stale") is None
    assert provider.is_stale("P10Stale", 300) is True
    assert provider.export_state("P10Stale")["data_class"] == "RECONSTRUCTED"
    provider.apply_observation("P10Stale", 1.0, observed_at=T0)
    provider.apply_observation("P10Stale", 1.21, observed_at=T0)
    assert provider.is_stale("P10Stale", 300, now=T0 + timedelta(seconds=120)) is False
    assert provider.is_stale("P10Stale", 60, now=T0 + timedelta(seconds=120)) is True


# ----------------------------------------------------------------------
# 14. Missing data never becomes PASS (auditor)
# ----------------------------------------------------------------------

def test_missing_data_never_becomes_pass(session):
    from auditor import liquidity_auditor, token_safety
    session.add(Token(mint="P10NoData", creator_wallet="C1",
                      creation_signature="sig-nodata", status="CREATED"))
    session.commit()
    liq = liquidity_auditor.check(session, "P10NoData")
    assert liq["status"] == "UNKNOWN"
    res = token_safety.audit_token(session, "P10NoData")
    assert res["overall_classification"] == "INSUFFICIENT_DATA"
    assert all(c["status"] == "UNKNOWN" for c in res["checks"])
    assert not any(c["status"] == "PASS" for c in res["checks"])
    # A mint with no rows at all is also INSUFFICIENT_DATA, never PASS.
    res2 = token_safety.audit_token(session, "P10NoSuchMint")
    assert res2["overall_classification"] == "INSUFFICIENT_DATA"


# ----------------------------------------------------------------------
# 15. No position silently disappears
# ----------------------------------------------------------------------

def test_no_position_silently_disappears(session):
    provider = StaticStateProvider()
    provider.set_state("P10Keep", curve.launch_state())
    provider.set_state("P10Close", curve.launch_state())
    ex = PaperExecutor(session, provider)
    for mint in ("P10Keep", "P10Close"):
        r = ex.execute(Order(strategy="launch_sniper", mint=mint, side="BUY",
                             size_sol=0.5, decision_time=T0))
        assert r.status == "FILLED"
    assert session.query(PaperPosition).count() == 2

    # Failed exit on a dead token: the position stays open and counted.
    pos = ex.open_position("launch_sniper", "P10Keep")
    dead = curve.CurveState(virtual_sol=1e-9, virtual_tokens=1_000_000_000.0,
                            real_tokens_remaining=793_100_000.0)
    provider.set_state("P10Keep", dead)
    failed = ex.execute(Order(strategy="launch_sniper", mint="P10Keep",
                              side="SELL", token_quantity=pos.quantity,
                              decision_time=T0 + timedelta(minutes=10)))
    assert failed.status == "FAILED"
    still = ex.open_position("launch_sniper", "P10Keep")
    assert still is not None and still.unsellable is True

    # A successful exit closes EXPLICITLY: the row remains, marked CLOSED.
    pos2 = ex.open_position("launch_sniper", "P10Close")
    ok = ex.execute(Order(strategy="launch_sniper", mint="P10Close",
                          side="SELL", token_quantity=pos2.quantity,
                          decision_time=T0 + timedelta(minutes=10)))
    assert ok.status == "FILLED"
    # Conservation: total position rows unchanged (2), exactly one OPEN
    # (the failed-exit one) and one CLOSED — nothing vanished.
    rows = session.query(PaperPosition).all()
    assert len(rows) == 2
    by_mint = {r.mint: r.status for r in rows}
    assert by_mint == {"P10Keep": "OPEN", "P10Close": "CLOSED"}


# ----------------------------------------------------------------------
# 16. Correct fee calculations
# ----------------------------------------------------------------------

def test_correct_fee_calculations():
    # Split: 1.25% total = 0.95% protocol + 0.30% creator, exactly.
    assert CURVE_FEE_RATE == pytest.approx(0.0125)
    assert CURVE_PROTOCOL_FEE_RATE == pytest.approx(0.0095)
    assert CURVE_CREATOR_FEE_RATE == pytest.approx(0.0030)
    assert CURVE_PROTOCOL_FEE_RATE + CURVE_CREATOR_FEE_RATE == \
        pytest.approx(CURVE_FEE_RATE)

    for sol_in in (0.047, 0.5):
        bought = curve.simulate_buy(curve.launch_state(), sol_in)
        # Buy side: 1.25% charged exactly once, on the input.
        assert bought.fee_sol == pytest.approx(sol_in * 0.0125, rel=1e-12)
        assert bought.fee_sol * (0.0095 / 0.0125) == pytest.approx(
            sol_in * CURVE_PROTOCOL_FEE_RATE, rel=1e-9)
        assert bought.fee_sol * (0.0030 / 0.0125) == pytest.approx(
            sol_in * CURVE_CREATOR_FEE_RATE, rel=1e-9)
        sold = curve.simulate_sell(bought.new_state, bought.tokens_out)
        gross_out = sold.sol_out + sold.fee_sol
        # Sell side: 1.25% charged exactly once, on the gross output.
        assert sold.fee_sol == pytest.approx(gross_out * 0.0125, rel=1e-12)
        # Round trip restores the curve: no fee taken twice, none skipped.
        assert sold.new_state.virtual_sol == pytest.approx(30.0, rel=1e-12)
        assert sol_in - sold.sol_out <= bought.fee_sol + sold.fee_sol + 1e-12

    # Cost breakdown: venue fee + simulated network ONLY (no platform fee).
    b = cost_breakdown(0.5, CURVE_FEE_RATE)
    assert b.venue_fee_sol == pytest.approx(0.5 * 0.0125)
    assert b.total_cost_sol == pytest.approx(b.venue_fee_sol + NET, rel=1e-15)


# ----------------------------------------------------------------------
# 17. PnL reconciliation with fills and fees
# ----------------------------------------------------------------------

def test_pnl_reconciliation(session):
    provider = StaticStateProvider()
    ex = PaperExecutor(session, provider)
    net_cost = network_costs()
    expected_pnls = []
    for i, mint in enumerate(("P10Rec1", "P10Rec2")):
        provider.set_state(mint, curve.launch_state())
        buy = ex.execute(Order(strategy="launch_sniper", mint=mint, side="BUY",
                               size_sol=0.5,
                               decision_time=T0 + timedelta(minutes=10 * i)))
        assert buy.status == "FILLED"
        pos = ex.open_position("launch_sniper", mint)
        sell = ex.execute(Order(strategy="launch_sniper", mint=mint, side="SELL",
                                token_quantity=pos.quantity,
                                decision_time=T0 + timedelta(minutes=10 * i + 5)))
        assert sell.status == "FILLED"
        fills = (session.query(PaperFill).filter_by(mint=mint)
                 .order_by(PaperFill.id).all())
        assert len(fills) == 2
        buy_fill, sell_fill = fills
        # Stored fill fee = venue fee + simulated network cost.
        assert buy_fill.fee_sol == pytest.approx(
            buy_fill.price * buy_fill.quantity * curve.CURVE_FEE_RATE
            + net_cost, rel=1e-6)
        sell_venue = (sell_fill.price * sell_fill.quantity
                      * curve.CURVE_FEE_RATE / (1 - curve.CURVE_FEE_RATE))
        assert sell_fill.fee_sol == pytest.approx(sell_venue + net_cost, rel=1e-6)
        # Net PnL derived ONLY from fills: proceeds - basis - network x2
        # (venue fees are already inside the fill prices).
        expected = ((sell_fill.price * sell_fill.quantity - net_cost)
                    - (buy_fill.price * buy_fill.quantity + net_cost))
        trade = session.query(PaperTrade).filter_by(mint=mint).one()
        assert trade.status == "CLOSED"
        assert trade.net_pnl_sol == pytest.approx(expected, abs=1e-6)
        expected_pnls.append(expected)

    assert ex.balance("launch_sniper") == pytest.approx(
        10.0 + sum(expected_pnls), abs=1e-6)
    total = session.query(PaperTrade).filter_by(strategy="launch_sniper").all()
    assert sum(t.net_pnl_sol for t in total) == pytest.approx(
        sum(expected_pnls), abs=1e-6)


# ----------------------------------------------------------------------
# 18. Strategy threshold reachability (shrinkage reputation)
# ----------------------------------------------------------------------

def test_strategy_threshold_reachability():
    from intelligence.reputation_engine import reputation_score
    # Perfect creator: graduation 1.0, survival 1.0, avg performance +1
    # (perf_score 1.0), no insider concentration -> raw reputation 100.
    # Real shrinkage: (n*100 + 5*50) / (n+5).
    rep1, _ = reputation_score(1.0, 1.0, 1.0, 0.0, 1)
    rep2, _ = reputation_score(1.0, 1.0, 1.0, 0.0, 2)
    rep4, _ = reputation_score(1.0, 1.0, 1.0, 0.0, 4)
    assert rep1 == pytest.approx(58.33, abs=0.01)
    assert rep1 < 60.0  # a single perfect launch does NOT reach 60
    assert rep2 == pytest.approx(64.29, abs=0.01)
    assert rep2 >= 60.0  # reachable at n=2
    assert rep4 == pytest.approx(72.22, abs=0.01)
    assert rep4 >= 70.0  # reachable at n=4
    # No samples at all: neutral prior, neither threshold reached.
    rep0, risk0 = reputation_score(1.0, 1.0, 1.0, 0.0, 0)
    assert rep0 == 50.0 and risk0 == 50.0


# ----------------------------------------------------------------------
# 19. Failed simulated fills leave nothing behind
# ----------------------------------------------------------------------

def test_failed_simulated_fills(session):
    # (a) Missing market state: explicit FAILED, no position/fill/trade,
    # and no charge at all.
    ex_missing = PaperExecutor(session, StaticStateProvider())
    r0 = ex_missing.execute(Order(strategy="launch_sniper", mint="P10None",
                                  side="BUY", size_sol=0.5, decision_time=T0))
    assert r0.status == "FAILED" and "stale" in r0.reason
    assert session.query(PaperPosition).count() == 0
    assert ex_missing.balance("launch_sniper") == pytest.approx(10.0)

    # (b) Simulated landing failure (failure rate 1.0): explicit FAILED
    # recorded on the order row, no position, no fill, no trade/PnL —
    # only the simulated network cost of the attempt is charged.
    provider = StaticStateProvider()
    provider.set_state("P10Fail", curve.launch_state())
    ex = PaperExecutor(session, provider, simulated_failure_rate=1.0)
    r = ex.execute(Order(strategy="launch_sniper", mint="P10Fail", side="BUY",
                         size_sol=0.5, decision_time=T0))
    assert r.status == "FAILED" and r.reason == "simulated_landing_failure"
    assert ex.open_position("launch_sniper", "P10Fail") is None
    assert session.query(PaperPosition).count() == 0
    assert session.query(PaperFill).count() == 0
    assert session.query(PaperTrade).count() == 0
    order = session.query(PaperOrder).filter_by(mint="P10Fail").one()
    assert order.status == "FAILED"  # the failure itself is recorded
    assert ex.balance("launch_sniper") == pytest.approx(10.0 - NET)


# ----------------------------------------------------------------------
# 20. Recovery after restart: positions + ledger restored & reconciled
# ----------------------------------------------------------------------

def test_recovery_after_restart(tmp_path):
    db_path = tmp_path / "restart.db"
    sf = build_session_factory(db_path)
    trader = _trader(tmp_path, sf, name="one")
    now = datetime.now(timezone.utc)
    mint_closed, mint_open = "P10RestartClosed", "P10RestartOpen"
    for mint in (mint_closed, mint_open):
        trader.provider.seed_create(mint)
        r = trader.executor.execute(Order(
            strategy="momentum_confirmation", mint=mint, side="BUY",
            decision_time=now, size_sol=0.05, assumed_latency_ms=0.0))
        assert r.status in ("FILLED", "PARTIAL")
    pos = trader.executor.open_position("momentum_confirmation", mint_closed)
    r = trader.executor.execute(Order(
        strategy="momentum_confirmation", mint=mint_closed, side="SELL",
        token_quantity=pos.quantity,
        decision_time=now + timedelta(minutes=5)))
    assert r.status == "FILLED"
    open_qty = trader.executor.open_position(
        "momentum_confirmation", mint_open).quantity
    balance_before = trader.executor.balance("momentum_confirmation")

    # "Restart": a brand-new trader + session factory over the same file.
    sf2 = build_session_factory(db_path)
    trader2 = _trader(tmp_path, sf2, name="two")
    trader2._restore_positions()
    restored = trader2.executor.open_position("momentum_confirmation", mint_open)
    assert restored is not None
    assert restored.quantity == pytest.approx(open_qty)
    assert trader2.executor.open_position(
        "momentum_confirmation", mint_closed) is None

    summary = trader2.executor.rebuild_ledger()
    assert summary["fills_replayed"] == 3  # 2 buys + 1 sell
    assert trader2.executor.balance("momentum_confirmation") == pytest.approx(
        balance_before, abs=summary["tolerance_sol"])

    s = sf2()
    try:
        assert s.query(PaperFill).count() == 3
        assert s.query(PaperOrder).count() == 3
        trades = {t.mint: t for t in s.query(PaperTrade).all()}
        assert trades[mint_closed].status == "CLOSED"
        assert trades[mint_closed].net_pnl_sol is not None
        assert trades[mint_open].status == "OPEN"
        positions = {p.mint: p.status for p in s.query(PaperPosition).all()}
        assert positions == {mint_closed: "CLOSED", mint_open: "OPEN"}
    finally:
        s.close()
