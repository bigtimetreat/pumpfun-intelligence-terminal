"""Phase 8 dashboard API tests.

All twelve dashboard endpoints must return 200 with honest empty-state
shapes on a fresh database, and simulated P&L must be labelled simulated.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import Base

ENDPOINTS = [
    "/api/dashboard/command-center",
    "/api/dashboard/scanner",
    "/api/dashboard/deployers",
    "/api/dashboard/wallet-graph",
    "/api/dashboard/auditor/SomeMint111",
    "/api/dashboard/trades",
    "/api/dashboard/strategy-comparison",
    "/api/dashboard/entry-timing",
    "/api/dashboard/backtesting",
    "/api/dashboard/operations",
    "/api/dashboard/journal",
    "/api/dashboard/experiments",
]


@pytest.fixture()
def client(tmp_path):
    import backend.database.session as db_session
    from backend.main import create_app

    engine = create_engine(f"sqlite:///{tmp_path / 'dash.db'}")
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
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("path", ENDPOINTS)
def test_dashboard_endpoint_200_empty_state(client, path):
    resp = client.get(path)
    assert resp.status_code == 200, path
    assert resp.json()["paper_only"] is True


def test_command_center_empty_shape_and_simulated_label(client):
    body = client.get("/api/dashboard/command-center").json()
    assert body["simulated"] is True
    assert "SIMULATED" in body["pnl_label"]
    assert body["system_online"] is False  # no heartbeat recorded yet
    assert body["heartbeat_stale"] is True
    assert body["total_simulated_net_pnl_sol"] == 0.0
    assert body["daily_simulated_pnl_sol"] == 0.0
    assert body["weekly_simulated_pnl_sol"] == 0.0
    assert body["active_positions"] == 0
    assert body["total_trades"] == 0
    assert body["provider_health"] == []
    assert body["last_event"] is None
    assert len(body["paper_balances"]) == 5
    assert all(b["simulated"] is True for b in body["paper_balances"])


def test_empty_collection_shapes(client):
    assert client.get("/api/dashboard/scanner").json()["tokens"] == []
    assert client.get("/api/dashboard/deployers").json()["deployers"] == []
    g = client.get("/api/dashboard/wallet-graph").json()
    assert g["nodes"] == [] and g["edges"] == []
    t = client.get("/api/dashboard/trades").json()
    assert t["positions"] == [] and t["recent_trades"] == [] and t["simulated"] is True
    assert client.get("/api/dashboard/journal").json()["entries"] == []
    bt = client.get("/api/dashboard/backtesting").json()
    assert bt["runs"] == [] and bt["data_quality_warning"]


def test_auditor_unknown_never_passes(client):
    body = client.get("/api/dashboard/auditor/UnknownMint").json()
    assert body["overall_classification"] == "INSUFFICIENT_DATA"
    assert len(body["checks"]) == 8
    assert all(c["status"] == "UNKNOWN" for c in body["checks"])


def test_strategy_comparison_simulated(client):
    body = client.get("/api/dashboard/strategy-comparison").json()
    assert body["simulated"] is True
    assert len(body["strategies"]) == 5
    assert all(s["status"] == "INSUFFICIENT_DATA" for s in body["strategies"])


def test_entry_timing_horizons(client):
    body = client.get("/api/dashboard/entry-timing").json()
    assert [h["horizon_ms"] for h in body["horizons"]] == [200, 400, 600, 900, 1200, 2000, 3000]


def test_experiments_read_only(client):
    body = client.get("/api/dashboard/experiments").json()
    assert body["read_only"] is True
    assert body["experiments"] == []
    assert "approval" in body["note"]


def test_operations_offline_on_fresh_db(client):
    body = client.get("/api/dashboard/operations").json()
    assert body["system_online"] is False
    assert body["modules"] == [] and body["providers"] == []


# ---------------------------------------------------------------------------
# Regression tests: position pricing + provider last-success (2026-11-24)
# ---------------------------------------------------------------------------

@pytest.fixture()
def client_and_db(tmp_path):
    import backend.database.session as db_session
    from backend.main import create_app

    engine = create_engine(f"sqlite:///{tmp_path / 'dash2.db'}")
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
    with TestClient(app) as c:
        yield c, testing_session


def test_open_position_priced_from_market_state_snapshot(client_and_db):
    """Open positions must show current price / liquidation / unrealised
    P&L priced from the runner's published reconstructed state — the
    fields the Live Paper Trades page renders."""
    from datetime import datetime, timezone

    from backend.database.schema import MarketStateSnapshot, PaperPosition

    client, factory = client_and_db
    now = datetime.now(timezone.utc)
    db = factory()
    try:
        db.add(PaperPosition(strategy="launch_sniper", mint="MintVal111",
                             status="OPEN", quantity=1_000_000.0,
                             entry_price=2.8e-8, opened_at=now))
        # Launch-state curve: spot 30/1.073e9 SOL.
        db.add(MarketStateSnapshot(
            mint="MintVal111", venue="curve", virtual_sol=30.0,
            virtual_tokens=1_073_000_000.0,
            real_tokens_remaining=793_100_000.0,
            spot_price_sol=30.0 / 1_073_000_000.0,
            seed_source="create_launch_constants", exported_at=now))
        db.commit()
    finally:
        db.close()

    body = client.get("/api/dashboard/trades").json()
    pos = body["positions"][0]
    assert pos["current_price"] is not None and pos["current_price"] > 0
    assert pos["estimated_liquidation_value_sol"] is not None
    assert pos["unrealized_simulated_pnl_sol"] is not None
    # Selling 1M tokens into the launch curve returns less than the
    # 0.028 SOL mark value (price impact), but more than zero.
    assert 0 < pos["estimated_liquidation_value_sol"] < 0.028
    assert "SIMULATED" in pos["valuation_note"]


def test_open_position_without_state_reports_note_not_blank(client_and_db):
    from datetime import datetime, timezone

    from backend.database.schema import PaperPosition

    client, factory = client_and_db
    db = factory()
    try:
        db.add(PaperPosition(strategy="launch_sniper", mint="MintNoState1",
                             status="OPEN", quantity=1000.0,
                             entry_price=1e-8,
                             opened_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    pos = client.get("/api/dashboard/trades").json()["positions"][0]
    assert pos["current_price"] is None
    assert "No reconstructed market state" in pos["valuation_note"]


def test_provider_last_success_survives_later_outage_row(client_and_db):
    """An outage row (last_success_at NULL) must not erase an earlier
    success: the dashboard reports the most recent success across rows."""
    from datetime import datetime, timedelta, timezone

    from backend.database.schema import ProviderHealth

    client, factory = client_and_db
    t0 = datetime.now(timezone.utc) - timedelta(minutes=5)
    db = factory()
    try:
        db.add(ProviderHealth(provider="solana_public_rpc", status="ok",
                              last_success_at=t0, detail="probe ok"))
        db.add(ProviderHealth(provider="solana_public_rpc", status="outage",
                              last_success_at=None, detail="transient"))
        db.commit()
    finally:
        db.close()
    body = client.get("/api/dashboard/command-center").json()
    prov = next(p for p in body["provider_health"]
                if p["provider"] == "solana_public_rpc")
    assert prov["status"] == "outage"  # latest status is still truthful
    assert prov["last_success_at"] is not None  # ...but success is not "never"


def test_zero_trade_strategy_reports_no_ratios(client_and_db):
    client, _ = client_and_db
    body = client.get("/api/dashboard/strategy-comparison").json()
    for s in body["strategies"]:
        assert s["trade_count"] == 0
        assert s["win_rate"] is None
        assert s["expectancy_sol"] is None
        assert s["status"] == "INSUFFICIENT_DATA"
