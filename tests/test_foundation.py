"""Phase 1 foundation smoke tests.

Creates a temp SQLite DB from the Part 18 schema, asserts all tables exist,
inserts a token + token_event, asserts the unique-signature constraint fires
on a duplicate, and checks /health reports paper_only true.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.database.schema import ALL_TABLES, Base, Token, TokenEvent

EXPECTED_TABLES = {
    "tokens", "token_events", "creators", "deployer_metrics", "wallets",
    "wallet_relationships", "funding_events", "bundle_observations",
    "holder_snapshots", "authority_snapshots", "liquidity_snapshots",
    "market_observations", "feature_snapshots", "audit_results",
    "strategy_decisions", "paper_positions", "paper_orders", "paper_fills",
    "paper_trades", "trade_journal", "backtest_runs", "backtest_results",
    "experiment_configs", "system_health", "provider_health",
    "agent_activity", "audit_logs",
    # Extension beyond Part 18 (2026-11-24): the runner publishes its
    # reconstructed market states here so the dashboard can price open
    # positions with the same simulator math as the executor.
    "market_state_snapshots",
    # Extension beyond Part 18 (2026-11-26, data-pipeline programme):
    # raw real-time bonding-curve updates from the Solana websocket
    # accountSubscribe stream (ingestion/curve_stream.py).
    "curve_state_updates",
}


@pytest.fixture()
def temp_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session, engine
    session.close()


def test_all_part18_tables_exist(temp_session):
    _, engine = temp_session
    tables = set(inspect(engine).get_table_names())
    assert EXPECTED_TABLES <= tables
    assert set(ALL_TABLES) == EXPECTED_TABLES


def test_insert_token_and_event_and_unique_signature(temp_session):
    session, _ = temp_session
    session.add(Token(mint="Mint111", creator_wallet="Creator111", name="Test", symbol="TST",
                      creation_signature="sig-create-1", slot=123, status="CREATED"))
    session.add(TokenEvent(event_id="evt-1", mint="Mint111", signature="sig-1",
                           event_type="CREATE", slot=123, source="test"))
    session.commit()
    assert session.query(Token).count() == 1
    assert session.query(TokenEvent).count() == 1

    session.add(TokenEvent(event_id="evt-2", mint="Mint111", signature="sig-1",
                           event_type="CREATE", slot=124, source="test"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_health_endpoint_paper_only(tmp_path, monkeypatch):
    import backend.database.session as db_session
    from backend.main import create_app

    engine = create_engine(f"sqlite:///{tmp_path / 'api.db'}")
    Base.metadata.create_all(bind=engine)
    testing_session = sessionmaker(bind=engine)

    def override_get_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[db_session.get_db] = override_get_db
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["paper_only"] is True
        assert body["db"] == "ok"
        assert client.get("/api/tokens").json() == {"tokens": []}
        strat = client.get("/api/strategies/status").json()
        assert len(strat["strategies"]) == 5
        # Phase 4 (F-17 fix): statuses are computed from data-availability
        # probes + decision records, never the old hard-coded
        # "not_started". On this empty test DB every strategy honestly
        # reports DATA_SOURCE_UNAVAILABLE.
        assert all(s["status"] in ("EVALUATING", "DATA_SOURCE_UNAVAILABLE")
                   for s in strat["strategies"])
