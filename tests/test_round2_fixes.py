"""Round-2 regression tests (2026-11-24).

Covers: the JS price formatter (executed under node against the real
deployed source), the single-source provider status, scanner dev-buy /
bundle availability fields, wallet-graph launch edges, journal headline
fields, the enrichment collector's pacing + parsing helpers, and the
SOL-native state-replay backtest.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import Base


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'r2.db'}")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)


def _now():
    return datetime.now(timezone.utc)


# ----------------------------------------------------------------------
# 1. Price formatting — the actual frontend formatter, run under node
# ----------------------------------------------------------------------

def _frontend_fn(name: str) -> str:
    from backend.core.config import PROJECT_ROOT
    src = (PROJECT_ROOT / "dashboard" / "frontend" / "app.js").read_text()
    m = re.search(rf"^const {name} = .*;$", src, flags=re.M)
    assert m, f"formatter {name} not found in app.js"
    return m.group(0)


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_price_formatter_renders_tiny_prices_exponentially(tmp_path):
    script = tmp_path / "fmt.js"
    script.write_text("\n".join([
        _frontend_fn("num"),
        _frontend_fn("price"),
        "console.log(price(2.7748683865896104e-08));",   # live position mark
        "console.log(price(2.854377607494124e-08));",   # live entry price
        "console.log(price(2.89e-08));",                # timing avg entry
        "console.log(price(0));",
        "console.log(price(null));",
        "console.log(price(0.045894));",
    ]))
    out = subprocess.run(["node", str(script)], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    lines = out.stdout.strip().splitlines()
    assert lines[0] == "2.775e-8"
    assert lines[1] == "2.854e-8"
    assert lines[2] == "2.890e-8"
    assert lines[3] == "0.000000"      # a true zero still renders as zero
    assert lines[4] == "—"             # missing stays a dash
    assert lines[5] == "0.045894"      # normal SOL amounts keep fixed form
    # The regression: none of the tiny prices may collapse to 0.000000.
    assert all(line != "0.000000" for line in lines[:3])


def test_frontend_assets_are_cache_busted():
    from backend.core.config import PROJECT_ROOT
    html = (PROJECT_ROOT / "dashboard" / "frontend" / "index.html").read_text()
    assert "app.js?v=" in html and "styles.css?v=" in html


# ----------------------------------------------------------------------
# 2/3. Provider status — single computed source for both pages
# ----------------------------------------------------------------------

def test_provider_status_single_source_and_rules(factory):
    from backend.api import dashboard as api
    from backend.database.schema import ProviderHealth

    db = factory()
    try:
        now = _now()
        # dexscreener: success, then a LATER failure -> most recent event
        # is a failure -> outage, but last_success_at must survive.
        db.add(ProviderHealth(provider="dexscreener", status="ok",
                              last_success_at=now - timedelta(minutes=2),
                              detail="observation stored"))
        db.add(ProviderHealth(provider="dexscreener", status="outage",
                              last_success_at=None, detail="fetch failed"))
        # solana: recent success as the latest event -> ok.
        db.add(ProviderHealth(provider="solana_public_rpc", status="ok",
                              last_success_at=now - timedelta(minutes=1),
                              detail="probe ok"))
        # pumpportal: latest event a success, but 30 min old -> stale ->
        # outage (no recent confirmation).
        db.add(ProviderHealth(provider="pumpportal", status="ok",
                              last_success_at=now - timedelta(minutes=30),
                              detail="connected long ago"))
        db.commit()

        statuses = {p["provider"]: p for p in api.provider_statuses(db)}
        assert statuses["dexscreener"]["status"] == "outage"
        assert statuses["dexscreener"]["last_success_at"] is not None
        assert statuses["solana_public_rpc"]["status"] == "ok"
        assert statuses["pumpportal"]["status"] == "outage"

        cc = api.command_center(db)
        ops = api.operations(db)
        assert cc["provider_health"] == ops["providers"]
    finally:
        db.close()


def test_snapshot_injects_identical_provider_lists(factory):
    from backend.database.schema import ProviderHealth
    from dashboard.sync import build_snapshot

    db = factory()
    try:
        db.add(ProviderHealth(provider="dexscreener", status="ok",
                              last_success_at=_now(), detail="ok"))
        db.commit()
        snap = build_snapshot(db=db)
        assert (snap["command_center"]["provider_health"]
                == snap["operations"]["providers"])
        assert snap["command_center"]["provider_health"][0]["status"] == "ok"
    finally:
        db.close()


# ----------------------------------------------------------------------
# 4/5. Scanner dev-buy + bundle availability; graph launch edges; journal
# ----------------------------------------------------------------------

def test_scanner_dev_buy_and_bundle_flags(factory):
    from backend.api import dashboard as api
    from backend.database.schema import FeatureSnapshot, Token

    db = factory()
    try:
        db.add(Token(mint="MintScan1", creator_wallet="Creator1",
                     name="T", symbol="T", detected_at=_now()))
        db.add(FeatureSnapshot(
            mint="MintScan1",
            features_json=json.dumps({
                "features": {"dev_buy_pct": 3.33, "dev_buy_sol": 1.0},
                "feature_available_at": {}}),
            feature_available_at=_now(), model_version="test"))
        db.commit()
        tok = api.scanner(db)["tokens"][0]
        assert tok["dev_buy_pct"] == 3.33
        assert tok["bundle_measured"] is False
        assert tok["bundle_score"] is None
        assert tok["safety_status"] == "INSUFFICIENT_DATA"
    finally:
        db.close()


def test_wallet_graph_includes_launch_edges(factory):
    from backend.api import dashboard as api
    from backend.database.schema import Token

    db = factory()
    try:
        db.add(Token(mint="MintGraph1", creator_wallet="CreatorG",
                     creation_signature="sig123", detected_at=_now()))
        db.commit()
        g = api.wallet_graph(db)
        kinds = {n["id"]: n["kind"] for n in g["nodes"]}
        assert kinds["MintGraph1"] == "token"
        assert kinds["CreatorG"] == "deployer"
        launched = [e for e in g["edges"]
                    if e["relationship_type"] == "launched"]
        assert len(launched) == 1
        assert launched[0]["source"] == "CreatorG"
        assert launched[0]["target"] == "MintGraph1"
        assert launched[0]["evidence_kind"] == "observed"
        assert launched[0]["signature"] == "sig123"
    finally:
        db.close()


def test_journal_headline_decision_and_reason(factory):
    from backend.api import dashboard as api
    from backend.database.schema import TradeJournal

    db = factory()
    try:
        db.add(TradeJournal(
            trade_id=None, strategy="launch_sniper", mint="MintJ1",
            entry_context=json.dumps(
                {"decision": "REJECT", "reason": "audit HIGH_RISK: bundle"}),
            outcome_notes=json.dumps({"simulated": True}),
            net_realized_simulated_sol=None, journaled_at=_now()))
        db.commit()
        entry = api.journal(db, q="", strategy="", limit=100)["entries"][0]
        assert entry["headline_decision"] == "REJECT"
        assert "HIGH_RISK" in entry["headline_reason"]
    finally:
        db.close()


# ----------------------------------------------------------------------
# 6. Enrichment helpers: units, bundle math, delegation, pacing
# ----------------------------------------------------------------------

def test_parse_mint_info_supply_units():
    from ingestion.enrichment_collector import parse_mint_info
    facts = parse_mint_info({"mintAuthority": None, "freezeAuthority": None,
                             "supply": "1000000000000000", "decimals": 6})
    assert facts["supply"] == 1e15          # raw base units, as parsed
    assert facts["supply_ui"] == 1e9        # human units for uiAmount math
    assert facts["mint_authority"] == "revoked"


def test_bundle_aggregation_from_balance_deltas():
    from ingestion.enrichment_collector import (
        aggregate_same_slot_buys, balance_deltas)

    def bal(owner, raw):
        return {"mint": "M", "owner": owner,
                "uiTokenAmount": {"amount": str(raw), "uiAmount": raw / 1e6}}

    tx = {"meta": {"preTokenBalances": [],
                   "postTokenBalances": [bal("BuyerA", 20_000_000),
                                         bal("BuyerB", 10_000_000),
                                         bal("Creator", 5_000_000),
                                         bal("Curve", -35_000_000)]}}
    deltas = balance_deltas(tx, "M")
    assert deltas["BuyerA"] == 20_000_000
    count, conc, rows = aggregate_same_slot_buys(
        [tx], "M", "Creator", supply_raw=1_000_000_000)
    assert count == 2                        # creator excluded
    assert conc == pytest.approx(0.03)       # (20M + 10M) / 1B
    assert rows[0]["wallet"] == "BuyerA"


def test_delegation_summary_suspicion_rules():
    from ingestion.enrichment_collector import delegation_summary
    infos = [
        {"owner": "A", "delegate": "Del1",
         "delegatedAmount": {"uiAmount": 10.0}},
        {"owner": "B", "delegate": "Del1",
         "delegatedAmount": {"uiAmount": 5.0}},
        {"owner": "C", "delegate": "Del2",
         "delegatedAmount": {"uiAmount": 1.0}},
        {"owner": "D", "delegate": None},
    ]
    delegations, suspicious = delegation_summary(infos, supply_ui=1000.0)
    assert suspicious == 1                   # Del1 controls 2 accounts
    by = {d["delegate"]: d for d in delegations}
    assert by["Del1"]["suspicious"] is True
    assert by["Del2"]["suspicious"] is False


def test_rate_limiter_pacing_and_adaptation():
    from ingestion.enrichment_collector import RpcRateLimiter

    lim = RpcRateLimiter(min_interval=0.05, max_interval=1.0)
    assert lim.interval == 0.05
    lim.penalize()
    assert lim.interval == pytest.approx(0.10)
    lim.penalize()
    assert lim.interval == pytest.approx(0.20)
    for _ in range(30):
        lim.reward()
    assert lim.interval == 0.05              # relaxes back to the floor

    async def two_acquires():
        await lim.acquire()
        await lim.acquire()

    import time as _time
    start = _time.monotonic()
    asyncio.run(two_acquires())
    assert _time.monotonic() - start >= 0.04  # second call was paced


def test_rate_limiter_lockout_fails_fast_and_escalates():
    from ingestion.enrichment_collector import RateLimitedError, RpcRateLimiter

    lim = RpcRateLimiter(min_interval=0.01, max_interval=0.05)
    lim.penalize()
    first = lim.lockout_remaining
    assert first > 40                       # base lockout is 45 s
    with pytest.raises(RateLimitedError):
        asyncio.run(lim.acquire())          # fails fast, no hammering
    lim.penalize()
    assert lim.lockout_remaining > first    # consecutive 429s escalate
    lim.reward()                            # a success reopens the window
    assert lim.lockout_remaining == 0
    asyncio.run(lim.acquire())              # and calls flow again


class _Resp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeClient:
    """Routes RPC calls by method: mint infos succeed, the largest-
    accounts call is rate-limited (the production failure mode)."""

    def __init__(self, mint):
        self.mint = mint

    async def post(self, url, json=None, timeout=None):
        method = json["method"]
        if method == "getMultipleAccounts":
            info = {"mintAuthority": None, "freezeAuthority": "FreezeAuth",
                    "supply": "1000000000000000", "decimals": 6}
            value = [{"data": {"parsed": {"info": info}}}
                     for _ in json["params"][0]]
            return _Resp(200, {"result": {"value": value}})
        if method == "getTokenLargestAccounts":
            return _Resp(429, {})
        if method == "getSignaturesForAddress":
            # Create signature already scrolled out of the free window:
            # the bundle pass must decline to measure, not fabricate.
            return _Resp(200, {"result": []})
        if method == "getTransaction":
            return _Resp(200, {"result": {
                "slot": 424242, "blockTime": 1764000000,
                "meta": {"preTokenBalances": [], "postTokenBalances": []}}})
        raise AssertionError(f"unexpected method {method}")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_collector_banks_authority_before_rate_limited_holder_stage(
        factory, monkeypatch):
    import ingestion.enrichment_collector as ec
    from backend.database.schema import (
        AuthoritySnapshot, AuditResult, HolderSnapshot)
    from ingestion.provider_manager import ProviderManager

    from backend.database.schema import Token

    db = factory()
    try:
        db.add(Token(mint="MintStage", creator_wallet="CreatorStage",
                     creation_signature="sigStage", name="S", symbol="S",
                     detected_at=_now()))
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(ec, "make_http_client",
                        lambda: _FakeClient("MintStage"))
    mgr = ProviderManager(session_factory=factory)
    collector = ec.EnrichmentCollector(
        mgr, factory,
        limiter=ec.RpcRateLimiter(min_interval=0.01, max_interval=0.05))

    async def two_cycles():
        await collector._cycle()            # stage A banks authority
        with pytest.raises(ec.RateLimitedError):
            await collector._cycle()        # stage B hits the 429 wall

    asyncio.run(two_cycles())

    db = factory()
    try:
        auth = db.query(AuthoritySnapshot).filter_by(mint="MintStage").all()
        assert len(auth) == 1
        assert auth[0].mint_authority == "revoked"
        assert auth[0].freeze_authority == "active"
        # The holder stage never landed — and nothing was fabricated.
        assert db.query(HolderSnapshot).filter_by(mint="MintStage").count() == 0
        # The auditor re-ran on the banked stage-A data alone.
        assert db.query(AuditResult).filter_by(mint="MintStage").count() >= 1
        assert collector.limiter.lockout_remaining > 0
    finally:
        db.close()


# ----------------------------------------------------------------------
# 7. State-replay backtest over SOL-native recorded states
# ----------------------------------------------------------------------

def test_state_replay_runs_and_imports_without_polluting(factory):
    from backend.database.schema import (
        BacktestResult, BacktestRun, MarketStateSnapshot, PaperPosition)
    from backtesting.state_replay import run_state_replay

    db = factory()
    try:
        base = _now() - timedelta(hours=3)
        # Two mints, six recorded states each, spread across the window
        # so all three chronological splits contain events.
        for mint, path in (("MintA", [30.0, 33.0, 36.0, 33.0, 30.0, 27.0]),
                           ("MintB", [30.0, 29.0, 31.0, 34.0, 32.0, 30.0])):
            for i, vsol in enumerate(path):
                vt = 1_073_000_000.0
                db.add(MarketStateSnapshot(
                    mint=mint, venue="curve", virtual_sol=vsol,
                    virtual_tokens=vt,
                    real_tokens_remaining=793_100_000.0,
                    spot_price_sol=vsol / vt,
                    seed_source="create_launch_constants",
                    exported_at=base + timedelta(minutes=30 * i)))
        db.commit()

        summary = run_state_replay(db)
        assert summary["ran"] is True
        assert summary["mints_used"] == 2
        runs = db.query(BacktestRun).all()
        results = db.query(BacktestResult).all()
        assert runs and len(results) == len(runs)
        assert {r.split for r in results} <= {"training", "validation", "test"}
        assert all(r.status == "COMPLETED" for r in runs)
        assert all("state_replay" in (r.config_json or "") for r in runs)
        # The executor's scratch-DB writes must NOT leak into production.
        assert db.query(PaperPosition).count() == 0
    finally:
        db.close()


# ----------------------------------------------------------------------
# Round 3: Shyft primary RPC with public fallback
# ----------------------------------------------------------------------

SHYFT_URL = "https://rpc.shyft.to?api_key=TESTKEY"
PUBLIC_URL = "https://public.example"


class _ShyftFakeClient:
    """Routes by URL: Shyft behaves per ``shyft_mode`` ("ok", "429",
    "transport"); the public endpoint always succeeds."""

    def __init__(self, shyft_mode):
        self.calls = []
        self.shyft_mode = shyft_mode

    async def post(self, url, json=None, timeout=None):
        self.calls.append(url)
        if "shyft" in url:
            if self.shyft_mode == "429":
                return _Resp(429, {})
            if self.shyft_mode == "transport":
                raise ConnectionError("shyft unreachable")
            return _Resp(200, {"result": "via-shyft"})
        return _Resp(200, {"result": "via-public"})


def _shyft_collector(factory):
    import ingestion.enrichment_collector as ec
    from ingestion.provider_manager import ProviderManager

    mgr = ProviderManager(session_factory=factory)
    mgr.shyft_rpc_url = SHYFT_URL
    mgr.solana_http_url = PUBLIC_URL
    return ec.EnrichmentCollector(mgr, factory)


def test_shyft_primary_used_when_healthy(factory):
    collector = _shyft_collector(factory)
    assert collector._rpc_endpoints() == [SHYFT_URL, PUBLIC_URL]
    # Shyft pacing: ~6-7 req/s, under the free tier's 10 req/s cap.
    # Phase 2 (F-05/F-23): pacing/lockouts are per-endpoint now — the
    # Shyft profile lives on limiter_shyft; the shared `limiter` alias is
    # the public limiter and keeps the public-safe profile.
    assert collector.limiter_shyft.min_interval <= 0.15 + 1e-9
    assert collector.limiter is collector.limiter_public
    assert collector.limiter.min_interval == 2.0
    client = _ShyftFakeClient("ok")
    result = asyncio.run(collector._rpc(client, "getHealth", []))
    assert result == "via-shyft"
    assert client.calls == [SHYFT_URL]      # public never touched


def test_shyft_429_falls_back_to_public_without_lockout(factory):
    collector = _shyft_collector(factory)
    client = _ShyftFakeClient("429")
    result = asyncio.run(collector._rpc(client, "getHealth", []))
    assert result == "via-public"
    assert client.calls == [SHYFT_URL, PUBLIC_URL]  # 429 fails fast
    # The fallback must NOT inherit a limiter lockout from Shyft's 429.
    assert collector.limiter.lockout_remaining == 0
    # Shyft is suspended collector-side instead (>= 60 s).
    assert collector._shyft_suspension >= 60.0
    assert collector._rpc_endpoints() == [PUBLIC_URL]


def test_shyft_transport_error_falls_back_to_public(factory):
    collector = _shyft_collector(factory)
    client = _ShyftFakeClient("transport")
    result = asyncio.run(collector._rpc(client, "getHealth", []))
    assert result == "via-public"
    assert PUBLIC_URL in client.calls
    assert collector.limiter.lockout_remaining == 0
