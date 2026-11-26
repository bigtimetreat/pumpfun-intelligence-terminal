"""Phase 9 — recovery tests (Document 1, Part 21 Phase 9).

* Backup: scripts/backup.sh honours PUMPFUN_DB_PATH for its SOURCE but
  always writes into the project's data/backups/ directory, so running it
  — even against a temp source — would write into the production tree.
  It is therefore NOT run here. Instead this file tests the underlying
  mechanism backup.sh uses (SQLite's online backup API, the Python
  equivalent of `sqlite3 .backup`) against a temp DB copy, and a restore
  from that backup. See TEST_RESULTS.md for this note.
* Restore: copy a backup file -> open -> trading history intact.
* Corrupted / missing snapshot handling in the auditor: a mint whose
  stored snapshot rows are absent or malformed must audit as
  UNKNOWN/INSUFFICIENT_DATA, never PASS and never raise.
* Runner restart semantics on a temp DB: run the paper-trader loop with
  the scripted fake source (as in tests/test_runner.py), stop it, start a
  SECOND PaperTrader instance on the same temp DB, and assert history is
  preserved and no duplicate token is created.

PAPER TRADING ONLY — temp DBs only; the production DB is never opened
for writing (it is not opened at all by these tests).
"""
import asyncio
import sqlite3
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    AuditResult, Base, PaperFill, PaperOrder, PaperTrade, SystemHealth, Token,
)
from execution import bonding_curve_simulator as curve
from execution.fill_engine import Order, StaticStateProvider
from execution.paper_executor import PaperExecutor
from ingestion.provider_manager import build_session_factory

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _seed_history(db_path):
    """Create a DB file with one token and one closed paper round trip."""
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    s.add(Token(mint="RecMint", creator_wallet="RecCreator", name="Recovery",
                symbol="REC", creation_signature="rec-sig", slot=1,
                status="CREATED", block_time=T0, detected_at=T0))
    s.commit()
    provider = StaticStateProvider()
    provider.set_state("RecMint", curve.launch_state())
    ex = PaperExecutor(s, provider)
    buy = ex.execute(Order(strategy="launch_sniper", mint="RecMint", side="BUY",
                           size_sol=0.5, decision_time=T0))
    assert buy.status == "FILLED"
    pos = ex.open_position("launch_sniper", "RecMint")
    sell = ex.execute(Order(strategy="launch_sniper", mint="RecMint", side="SELL",
                            token_quantity=pos.quantity,
                            decision_time=T0.replace(minute=5)))
    assert sell.status == "FILLED"
    pnl = s.query(PaperTrade).one().net_pnl_sol
    s.close()
    engine.dispose()
    return pnl


def _sqlite_online_backup(src_path, dest_path):
    """The mechanism scripts/backup.sh uses, via Python's sqlite3 backup
    API (equivalent of `sqlite3 src ".backup dest"`): safe against a DB
    with a live writer, produces a consistent standalone copy."""
    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    try:
        dest = sqlite3.connect(str(dest_path))
        try:
            src.backup(dest)
        finally:
            dest.close()
    finally:
        src.close()


def test_backup_and_restore_history_intact(tmp_path):
    """Recovery: backup a temp DB, restore from the backup, history intact."""
    src = tmp_path / "live.db"
    expected_pnl = _seed_history(src)

    backup = tmp_path / "backups" / "pumpfun-test-backup.db"
    backup.parent.mkdir(parents=True)
    _sqlite_online_backup(src, backup)
    assert backup.exists() and backup.stat().st_size > 0

    restored = tmp_path / "restored.db"
    restored.write_bytes(backup.read_bytes())

    engine = create_engine(f"sqlite:///{restored}")
    s = sessionmaker(bind=engine)()
    try:
        assert s.query(Token).filter_by(mint="RecMint").count() == 1
        trade = s.query(PaperTrade).one()
        assert trade.status == "CLOSED"
        assert trade.net_pnl_sol == pytest.approx(expected_pnl)
        assert s.query(PaperFill).count() == 2
        assert s.query(PaperOrder).count() == 2
    finally:
        s.close()
        engine.dispose()


def test_backup_of_missing_db_fails_cleanly(tmp_path):
    """Recovery: backing up a nonexistent DB raises, creates nothing."""
    dest = tmp_path / "should_not_exist.db"
    with pytest.raises(sqlite3.OperationalError):
        _sqlite_online_backup(tmp_path / "nope.db", dest)
    assert not dest.exists() or dest.stat().st_size == 0


# ---- corrupted / missing snapshot handling in the auditor --------------------

@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'rec.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def test_auditor_corrupt_snapshot_payload_does_not_crash_or_pass(session):
    """Recovery: malformed stored snapshot data -> UNKNOWN/WARNING, no PASS,
    no exception. (HolderSnapshot.raw_payload carries delegate data as
    JSON; a corrupt payload must degrade honestly.)"""
    import json  # noqa: F401  (documents the expected format)
    from auditor import token_safety
    from backend.database.schema import AuthoritySnapshot, HolderSnapshot

    session.add(Token(mint="RecCorrupt", creator_wallet="C1",
                      creation_signature="rec-corrupt", status="CREATED"))
    session.add(AuthoritySnapshot(mint="RecCorrupt", mint_authority="revoked",
                                  freeze_authority="revoked", snapshot_at=T0,
                                  source="test"))
    session.add(HolderSnapshot(mint="RecCorrupt", holder_count=100,
                               top10_concentration_pct=10.0,
                               developer_holdings_pct=1.0, snapshot_at=T0,
                               raw_payload="{this is not json"))
    session.commit()
    res = token_safety.audit_token(session, "RecCorrupt")
    assert res["overall_classification"] != "SAFE_FOR_RESEARCH"
    delegation = [c for c in res["checks"] if c["check_name"] == "delegation"]
    assert delegation and delegation[0]["status"] != "PASS"


def test_auditor_unknown_mint_is_insufficient_data(session):
    """Recovery: auditing a mint with no rows at all -> INSUFFICIENT_DATA."""
    from auditor import token_safety
    res = token_safety.audit_token(session, "RecNoSuchMint")
    assert res["overall_classification"] == "INSUFFICIENT_DATA"
    assert all(c["status"] == "UNKNOWN" for c in res["checks"])


# ---- runner restart semantics on a temp DB ------------------------------------

def test_runner_restart_preserves_history(tmp_path, monkeypatch):
    """Recovery: stop the runner, start a new instance on the same temp DB;
    prior tokens/audits/decisions/heartbeats survive and the replayed
    create event does not duplicate the token."""
    from runner import paper_trader as pt
    from tests.test_runner import _counts, _fake_ingestion

    monkeypatch.setattr(pt, "SNIPER_HORIZONS_MS", [50, 150])
    monkeypatch.setattr(pt, "SNIPER_VARIANTS", ["balanced"])

    db_path = tmp_path / "runner_restart.db"
    sf = build_session_factory(db_path)

    def run_once():
        trader = pt.PaperTrader(
            session_factory=sf, ingestion_factory=_fake_ingestion,
            poll_interval=0.05, heartbeat_interval=0.2, sync_interval=3600.0,
            wallet_interval=3600.0, obs_eval_interval=0.0,
            export_dir=tmp_path / "exports",
            controls_path=tmp_path / "emergency_halt.json")

        async def scenario():
            task = asyncio.create_task(trader.run())
            try:
                for _ in range(300):
                    await asyncio.sleep(0.1)
                    c = _counts(sf)
                    if (c["tokens"] >= 1 and c["decisions"] >= 1
                            and trader.stats["observations_processed"] >= 3):
                        break
                trader.stop()
                await asyncio.wait_for(task, timeout=20)
            finally:
                if not task.done():
                    task.cancel()
        asyncio.run(scenario())
        return trader

    from backend.database.schema import TokenEvent

    def event_count():
        s = sf()
        try:
            return s.query(TokenEvent).count()
        finally:
            s.close()

    first = run_once()
    counts_first = _counts(sf)
    events_first = event_count()
    assert counts_first["tokens"] == 1
    assert first.stats["tokens_processed"] == 1

    second = run_once()  # restart: same DB, scripted create replays
    counts_second = _counts(sf)
    # History preserved and not duplicated: still exactly one token row
    # and exactly the same stored events (the replayed create is rejected
    # by persist_token_created as a duplicate signature), with at least as
    # many audits/decisions and strictly more heartbeats than after run 1.
    # NOTE on actual restart semantics: the second instance's in-memory
    # watchlist re-discovers the stored token and re-evaluates it
    # (stats["tokens_processed"] counts that re-evaluation), but storage
    # stays idempotent — no duplicate token or event rows are created.
    assert counts_second["tokens"] == 1
    assert event_count() == events_first
    assert counts_second["audits"] >= counts_first["audits"]
    assert counts_second["decisions"] >= counts_first["decisions"]
    assert counts_second["heartbeats"] > counts_first["heartbeats"]
    s = sf()
    try:
        assert s.query(Token).count() == 1
        assert s.query(AuditResult).count() >= 7
        assert s.query(SystemHealth).filter_by(
            component="paper_trader").count() >= 2
    finally:
        s.close()
