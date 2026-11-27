"""Phase 7 runner tests — scripted fake ingestion, no network.

Ingestion is replaced by a fake in-memory event source that writes a
scripted sequence (create event -> DexScreener-style observations)
straight into a temp DB through the real persistence functions. The
DexScreener poller and all real providers are disabled. The trader loop
must: store the token, audit it, write a feature snapshot (with launch
score), persist at least one strategy decision, write heartbeats,
generate a daily report, and stop cleanly on request.

PAPER TRADING ONLY — everything here is simulated.
"""
import asyncio
from datetime import datetime, timezone

import pytest

from backend.database.schema import (
    AuditResult, FeatureSnapshot, MarketObservation, StrategyDecision,
    SystemHealth, Token, TradeJournal,
)
from ingestion.provider_manager import build_session_factory
from ingestion.transaction_parser import TokenCreated, persist_token_created
from runner import paper_trader as pt
from runner.paper_trader import PaperTrader

MINT = "FakeMintPhase7RunnerTest1111111111111111111"
CREATOR = "FakeCreatorWallet11111111111111111111111111"


async def _fake_ingestion(trader: PaperTrader, stop_event: asyncio.Event):
    """Scripted event source standing in for PumpPortal/Solana/DexScreener."""

    async def _script():
        sf = trader.session_factory
        now = datetime.now(timezone.utc)
        record = TokenCreated(
            mint=MINT, creator_wallet=CREATOR, name="Fake Phase7",
            symbol="FAKE7", signature="fake-create-signature-phase7",
            slot=1, source="fake",
            event_time=now, provider_observation_time=now,
            local_processing_time=now,
            raw_payload={"txType": "create", "mint": MINT,
                         "traderPublicKey": CREATOR},
        )
        assert persist_token_created(sf, record)
        # A short observation series (price up, then a dip).
        for price in (3.1e-5, 3.4e-5, 2.9e-5):
            await asyncio.sleep(0.25)
            if stop_event.is_set():
                return
            session = sf()
            try:
                session.add(MarketObservation(
                    mint=MINT, mark_price=price, market_cap=price * 1e9,
                    volume=250.0, observed_at=datetime.now(timezone.utc),
                    source="fake"))
                session.commit()
            finally:
                session.close()
        await stop_event.wait()

    return [asyncio.create_task(_script())]


def _counts(sf):
    session = sf()
    try:
        return {
            "tokens": session.query(Token).count(),
            "audits": session.query(AuditResult).count(),
            "snapshots": session.query(FeatureSnapshot).count(),
            "scored": session.query(FeatureSnapshot).filter(
                FeatureSnapshot.launch_score.isnot(None)).count(),
            "decisions": session.query(StrategyDecision).count(),
            "heartbeats": session.query(SystemHealth).filter_by(
                component="paper_trader").count(),
            "journal": session.query(TradeJournal).count(),
        }
    finally:
        session.close()


def test_runner_processes_scripted_sequence(tmp_path, monkeypatch):
    # Shrink the sniper timing grid so the test does not wait 3 s/horizon.
    monkeypatch.setattr(pt, "SNIPER_HORIZONS_MS", [50, 150])
    monkeypatch.setattr(pt, "SNIPER_VARIANTS", ["balanced"])

    db_path = tmp_path / "runner.db"
    export_dir = tmp_path / "exports"
    sf = build_session_factory(db_path)
    trader = PaperTrader(
        session_factory=sf,
        ingestion_factory=_fake_ingestion,
        poll_interval=0.05,
        heartbeat_interval=0.2,
        sync_interval=3600.0,          # no dashboard push during the test
        wallet_interval=3600.0,
        obs_eval_interval=0.0,         # evaluate on every observation
        export_dir=export_dir,
        controls_path=tmp_path / "emergency_halt.json",
    )

    async def scenario():
        task = asyncio.create_task(trader.run())
        ready = False
        try:
            for _ in range(300):  # up to ~30 s
                await asyncio.sleep(0.1)
                counts = _counts(sf)
                if (counts["tokens"] >= 1 and counts["audits"] >= 1
                        and counts["snapshots"] >= 1 and counts["scored"] >= 1
                        and counts["decisions"] >= 1
                        and counts["heartbeats"] >= 1
                        and trader.stats["observations_processed"] == 3):
                    ready = True
                    break
            trader.stop()
            await asyncio.wait_for(task, timeout=20)
        finally:
            if not task.done():
                task.cancel()
        return ready

    ready = asyncio.run(scenario())

    counts = _counts(sf)
    assert ready, f"runner did not reach the expected state: {counts}"
    assert counts["tokens"] == 1
    assert counts["audits"] >= 7  # one row per auditor check
    assert counts["snapshots"] >= 1
    assert counts["scored"] >= 1  # launch score stored on the snapshot
    assert counts["decisions"] >= 1
    assert counts["heartbeats"] >= 1

    # Daily report generated at startup into the export dir.
    reports = list(export_dir.glob("daily-*.md"))
    assert reports, "no daily report generated"
    assert "SIMULATED" in reports[0].read_text(encoding="utf-8")

    # Runner lifecycle was written to the audit log.
    from backend.database.schema import AuditLog
    session = sf()
    try:
        actions = [r.action for r in session.query(AuditLog).all()]
    finally:
        session.close()
    assert "runner_start" in actions and "runner_stop" in actions

    # Reconstructed state exists for the mint and the loop stopped cleanly
    # (run() returned stats rather than raising).
    assert trader.provider.has_state(MINT)
    assert trader.stats["tokens_processed"] == 1
    assert trader.stats["observations_processed"] == 3


def test_time_exit_sweep_closes_aged_position_with_stale_mark(tmp_path):
    """Round-3 regression: a scheduled time-based exit must fire on
    schedule even when NO fresh observation ever arrives for the mint.
    The scheduled sweep evaluates aged positions against the best
    available state and the trade journal records the mark's
    staleness. (Dynamic exits, DYNAMIC_EXIT_DESIGN.md §1: the live
    stack is now the dynamic variant, so the closing rule for a dead
    aged position is dynamic_stagnation, not the old 3h time_exit;
    peak_at ages with opened_at, as the §3 restore fallback sets it
    for a flat position.)"""
    import json
    from datetime import timedelta

    from backend.database.schema import PaperTrade, TradeJournal
    from execution.fill_engine import Order

    mint = "SweepMint1111111111111111111111111111111111"
    sf = build_session_factory(tmp_path / "sweep.db")
    trader = PaperTrader(
        session_factory=sf,
        enable_ingestion=False,
        enable_dexscreener=False,
        export_dir=tmp_path / "exports",
        controls_path=tmp_path / "emergency_halt.json",
    )
    trader.provider.seed_create(mint)
    now = datetime.now(timezone.utc)
    result = trader.executor.execute(Order(
        strategy="launch_sniper", mint=mint, side="BUY",
        decision_time=now, size_sol=0.05, assumed_latency_ms=0.0))
    assert result.status in ("FILLED", "PARTIAL")
    pos = trader.executor.open_position("launch_sniper", mint)
    assert pos is not None

    # A young position is untouched by the sweep.
    trader._sweep_time_exits()
    assert trader.executor.open_position("launch_sniper", mint) is not None

    # Age it 4h. No observation ever lands for the mint
    # (last_observation_at is None), so the mark is stale by definition.
    pos.opened_at = now - timedelta(hours=4)
    pos.peak_at = now - timedelta(hours=4)
    trader._sweep_time_exits()
    assert trader.executor.open_position("launch_sniper", mint) is None

    session = sf()
    try:
        trade = session.query(PaperTrade).filter_by(mint=mint).first()
        assert trade is not None and trade.status == "CLOSED"
        journal = (session.query(TradeJournal)
                   .filter_by(trade_id=trade.id).first())
        assert journal is not None
        notes = json.loads(journal.outcome_notes)
        assert notes["exit_rule"] == "dynamic_stagnation"
        assert notes["exit_trigger"] == "scheduled_time_exit_check"
        assert notes["mark_stale"] is True
        assert notes["last_observation_at"] is None
    finally:
        session.close()


def test_runner_honours_emergency_halt(tmp_path, monkeypatch):
    """With a global halt set, check_alerts surfaces the halt alert."""
    monkeypatch.setattr(pt, "SNIPER_HORIZONS_MS", [50])
    monkeypatch.setattr(pt, "SNIPER_VARIANTS", ["balanced"])
    sf = build_session_factory(tmp_path / "halt.db")
    trader = PaperTrader(
        session_factory=sf, enable_ingestion=False,
        export_dir=tmp_path / "exports",
        controls_path=tmp_path / "emergency_halt.json",
    )
    trader.controls.set_global_halt(True, "test halt")
    alerts = pt.alerts_module.check_alerts(
        sf, controls=trader.controls, limits=trader.limits)
    kinds = {a["kind"] for a in alerts}
    assert "emergency_halt" in kinds
    check = trader.limits_engine.check_entry(
        None, "launch_sniper", MINT, 0.1, [], datetime.now(timezone.utc))
    assert check.allowed is False
    assert any("emergency_halt" in r for r in check.reasons)


def test_restore_positions_reanchors_usd_baseline(tmp_path):
    """Round-3 regression: the reconstructed state rescales by the
    RATIO between consecutive observations, so after a restart the
    first fresh observation would silently become the baseline and
    the whole entry->now move would be invisible (marks frozen at
    entry despite observations flowing). _restore_positions must
    re-anchor the baseline at the mint's latest stored observation."""
    from datetime import timedelta

    from backend.database.schema import PaperPosition, PaperTrade

    mint = "AnchorMint111111111111111111111111111111111"
    sf = build_session_factory(tmp_path / "anchor.db")
    now = datetime.now(timezone.utc)
    session = sf()
    try:
        session.add(Token(mint=mint, creator_wallet=CREATOR,
                          detected_at=now))
        session.add(PaperPosition(
            strategy="launch_sniper", mint=mint, status="OPEN",
            quantity=1_000_000.0, entry_price=3.0e-8,
            opened_at=now - timedelta(hours=2)))
        session.add(PaperTrade(
            strategy="launch_sniper", mint=mint, status="OPEN",
            entry_price=3.0e-8,
            opened_at=now - timedelta(hours=2)))
        # Entry-era observation (the last known price level).
        session.add(MarketObservation(
            mint=mint, mark_price=6.0e-6, source="dexscreener",
            observed_at=now - timedelta(hours=2)))
        session.commit()
    finally:
        session.close()

    trader = PaperTrader(
        session_factory=sf,
        enable_ingestion=False,
        enable_dexscreener=False,
        export_dir=tmp_path / "exports",
        controls_path=tmp_path / "emergency_halt.json",
    )
    trader._restore_positions()
    assert trader.executor.open_position("launch_sniper", mint) is not None
    # Baseline anchored at the stored entry-era price, not left empty.
    assert trader.provider.last_usd_price(mint) == pytest.approx(6.0e-6)

    # The next fresh observation (price halved since entry) must
    # RESCALE the reconstructed state, not re-anchor the baseline.
    trader.provider.seed_create(mint)
    before = trader.provider.get_state(mint).spot_price
    assert trader.provider.apply_observation(mint, 3.0e-6, now) is True
    after = trader.provider.get_state(mint).spot_price
    assert after == pytest.approx(before * 0.5, rel=1e-6)
