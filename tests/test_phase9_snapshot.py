"""Phase 9 snapshot tests — new dashboard sections + analytics B-7 fix.

Covers:
* build_snapshot() includes the five Phase 9 sections with the contract
  keys, on a seeded fixture DB (never the live DB);
* zero counts serialize as 0, never None;
* launch_sniper variant breakdown math from paper_positions/paper_trades;
* experiment_results numbers match backtesting/PHASE8_RESULTS.json;
* execution_assumptions is honestly labelled NOT PERSISTED;
* the top-level heartbeat carries the raw timestamp (+ heartbeat_at);
* regression: OPEN trades no longer count as losses in the daily /
  weekly win rate (Phase 8 finding B-7) — win rate is over CLOSED
  trades only and open trades get their own count.
"""
import json
import pathlib
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from analytics.daily_report import generate_daily_report
from analytics.strategy_comparison import build_comparison, comparison_to_markdown
from analytics.weekly_review import generate_weekly_review
from backend.database.schema import (
    Base, PaperPosition, PaperTrade, StrategyDecision, SystemHealth, Token,
    TokenEvent,
)
from backtesting.performance_metrics import TradeRecord, compute_metrics
from dashboard.sync import build_snapshot

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
DAY = date(2026, 1, 1)
PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'p9.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def _seed(session):
    session.add(SystemHealth(component="paper_trader", status="Running",
                             last_heartbeat=T0, detail="ok"))
    session.add(StrategyDecision(strategy="launch_sniper", mint="M1",
                                 decision="BUY", reason="r", confidence=0.5,
                                 decided_at=T0))
    # balanced: 2 closed (1 win, 1 loss), 1 open position
    session.add(PaperTrade(strategy="launch_sniper", mint="M1", status="CLOSED",
                           variant="balanced", entry_price=1.0, exit_price=1.3,
                           net_pnl_sol=0.30, opened_at=T0,
                           closed_at=T0 + timedelta(hours=1)))
    session.add(PaperTrade(strategy="launch_sniper", mint="M2", status="CLOSED",
                           variant="balanced", entry_price=1.0, exit_price=0.9,
                           net_pnl_sol=-0.10, opened_at=T0,
                           closed_at=T0 + timedelta(hours=1)))
    session.add(PaperPosition(strategy="launch_sniper", mint="M3", status="OPEN",
                              variant="balanced", quantity=1.0, entry_price=1.0,
                              opened_at=T0))
    # dev_buy_zero: 1 open position, 0 closed; strict: nothing
    session.add(PaperPosition(strategy="launch_sniper", mint="M4", status="OPEN",
                              variant="dev_buy_zero", quantity=1.0,
                              entry_price=1.0, opened_at=T0))
    # data quality: one CONFIRMED event with a slot; one slotted token
    session.add(Token(mint="M1", name="Tok", symbol="TOK", slot=123))
    session.add(TokenEvent(event_id="evt-1", mint="M1", signature="sig-1", event_type="CREATE", source="test",
                           data_class="CONFIRMED", slot=123, event_time=T0,
                           observed_at=T0, processed_at=T0))
    session.commit()


# ---- snapshot sections -------------------------------------------------------

def test_snapshot_includes_all_phase9_sections(session):
    _seed(session)
    snap = build_snapshot(db=session)
    for key in ("strategy_statuses", "execution_assumptions",
                "experiment_results", "data_quality", "alerts"):
        assert key in snap, key
    json.dumps(snap)  # whole snapshot must stay JSON-serializable


def test_strategy_statuses_five_strategies_and_zero_counts(session):
    _seed(session)
    section = build_snapshot(db=session)["strategy_statuses"]
    strategies = section["strategies"]
    assert len(strategies) == 5
    for entry in strategies:
        for key in ("status", "missing_data", "decisions_total",
                    "buy_decisions_total", "positions_total",
                    "last_decision_at"):
            assert key in entry, (entry.get("id"), key)
        for key in ("decisions_total", "buy_decisions_total",
                    "positions_total"):
            assert isinstance(entry[key], int), (entry["id"], key)
    by_id = {e["id"]: e for e in strategies}
    assert by_id["launch_sniper"]["decisions_total"] == 1
    assert by_id["launch_sniper"]["buy_decisions_total"] == 1
    assert by_id["graduation_dip"]["decisions_total"] == 0  # 0, not None
    assert by_id["graduation_dip"]["positions_total"] == 0


def test_variant_breakdown_math(session):
    _seed(session)
    variants = build_snapshot(db=session)["strategy_statuses"]["variants"]["launch_sniper"]
    balanced = variants["balanced"]
    assert balanced["closed_trades"] == 2
    assert balanced["wins"] == 1
    assert balanced["open_positions"] == 1
    assert balanced["net_pnl_sol"] == pytest.approx(0.20)
    dev = variants["dev_buy_zero"]
    assert dev["open_positions"] == 1
    assert dev["closed_trades"] == 0 and isinstance(dev["closed_trades"], int)
    assert dev["wins"] == 0 and dev["net_pnl_sol"] == 0.0
    strict = variants["strict"]
    assert strict == {"open_positions": 0, "closed_trades": 0,
                      "wins": 0, "net_pnl_sol": 0.0}
    # the same breakdown rides on the launch_sniper strategy entry
    entry = next(e for e in build_snapshot(db=session)["strategy_statuses"]["strategies"]
                 if e["id"] == "launch_sniper")
    assert entry["variants"]["balanced"]["closed_trades"] == 2


def test_execution_assumptions_labelled_not_persisted(session):
    _seed(session)
    section = build_snapshot(db=session)["execution_assumptions"]
    assert section["availability"] == "NOT PERSISTED — runner-memory only"
    assert section["failure_model"] == "OFF"
    assert section["simulated_failure_rate"] == 0.0
    assert section["landing_repricing"].startswith("NO-OP")
    assert section["intervening_trades_source"] is False
    for name in ("dev_selling", "insider_selling", "liquidity_deterioration"):
        assert section["exit_signals"][name]["status"] == "DATA UNAVAILABLE"
        assert section["exit_signals"][name]["note"]


def test_experiment_results_match_phase8_json(session):
    _seed(session)
    section = build_snapshot(db=session)["experiment_results"]
    raw = json.loads((PROJECT_ROOT / "backtesting"
                      / "PHASE8_RESULTS.json").read_text(encoding="utf-8"))
    assert section["source"] == "backtesting/PHASE8_RESULTS.json"
    assert section["population"] == raw["population"] == 1998
    by_config = {c["config"]: c for c in section["configurations"]}
    assert set(by_config) == {"FULL", "NO_DEPLOYER", "NO_FIRST_BLOCK",
                              "NO_BUNDLE", "NO_FILTERS"}
    for name, cfg in by_config.items():
        m = raw["experiment1_five_configs"][name]["test"]["phase7_costs"]
        g = raw["experiment1_five_configs"][name]["test"]["phase7_gates"]
        assert cfg["closed_n"] == m["n_closed"]
        assert cfg["win_pct"] == pytest.approx(m["win_rate_closed"] * 100, abs=0.01)
        assert cfg["expectancy_pct"] == pytest.approx(m["expectancy_pct"], abs=0.01)
        assert cfg["profit_factor"] == pytest.approx(m["profit_factor"], abs=0.001)
        assert cfg["net_sol"] == pytest.approx(m["net_pnl_sol"], abs=0.001)
        assert cfg["max_drawdown_pct"] == pytest.approx(
            m["max_drawdown_pct_of_deployed"], abs=0.01)
        assert cfg["unsellable_pct"] == pytest.approx(
            m["unsellable_rate_unmeasured_share"] * 100, abs=0.01)
        assert cfg["gates_passed"] is bool(g["passed"]) is False
    rerun = section["corrected_deployer_rerun"]
    assert "STANDS" in rerun["verdict"]
    for split, arm_key in (("full_population", "full"), ("test_split", "test")):
        for arm, raw_key in (("unfiltered", "ALL_unfiltered"),
                             ("corrected_asof_gate", "A_corrected_asof")):
            mm = raw["experiment2_corrected_rerun"][raw_key][arm_key][
                "phase5_costs_no_network"]
            got = rerun[split][arm]
            assert got["profit_factor"] == pytest.approx(mm["profit_factor"], abs=0.001)
            assert got["expectancy_pct"] == pytest.approx(mm["expectancy_pct"], abs=0.01)
            assert got["closed_n"] == mm["n_closed"]
    statuses = {(g["strategy"], g["variant"]): g["status"]
                for g in section["per_strategy_gate_status"]}
    assert statuses[("launch_sniper", "balanced")] == "FAILING"
    for key in (("graduation_dip", None), ("momentum_confirmation", None),
                ("wallet_following", None), ("hybrid_adaptive", None),
                ("launch_sniper", "strict"), ("launch_sniper", "dev_buy_zero")):
        assert statuses[key] == "UNVALIDATED", key
        entry = next(g for g in section["per_strategy_gate_status"]
                     if (g["strategy"], g["variant"]) == key)
        assert entry["reason"]  # UNVALIDATED always carries its reason


def test_data_quality_section(session):
    _seed(session)
    section = build_snapshot(db=session)["data_quality"]
    counts = section["classification_counts"]
    assert counts["CONFIRMED"] == 1
    for name in ("OBSERVED", "RECONSTRUCTED", "INFERRED", "UNKNOWN"):
        assert counts[name] == 0 and isinstance(counts[name], int)
    assert section["token_slot_coverage_pct"] == pytest.approx(100.0)
    assert section["as_of"] == section["measured_at"]
    helius = [p for p in section["providers"] if p.get("name") == "helius"]
    assert len(helius) == 1
    assert helius[0]["status"] == "DISABLED"  # never healthy


def test_alerts_section_shape(session):
    _seed(session)
    section = build_snapshot(db=session)["alerts"]
    assert isinstance(section["alerts"], list)
    assert section["count"] == len(section["alerts"])
    assert isinstance(section["count"], int)
    assert section["as_of"]


def test_heartbeat_carries_raw_timestamp(session):
    _seed(session)
    snap = build_snapshot(db=session)
    assert snap["heartbeat_at"] == snap["heartbeat"]
    parsed = datetime.fromisoformat(snap["heartbeat_at"])
    assert parsed == T0  # the seeded heartbeat, not a precomputed age string


# ---- analytics B-7 regression: open trades are not losses --------------------

def _closed_win_and_open(session, strategy="strat_a"):
    session.add(PaperTrade(strategy=strategy, mint="WIN", status="CLOSED",
                           entry_price=1.0, exit_price=1.25, net_pnl_sol=0.25,
                           opened_at=T0, closed_at=T0 + timedelta(hours=1)))
    session.add(PaperTrade(strategy=strategy, mint="OPEN1", status="OPEN",
                           entry_price=1.0, exit_price=None, net_pnl_sol=None,
                           opened_at=T0, closed_at=None))
    session.commit()


def test_compute_metrics_win_rate_closed_only():
    trades = [
        TradeRecord(strategy="s", mint="W", entry_time=T0,
                    exit_time=T0 + timedelta(hours=1), entry_price=1.0,
                    exit_price=1.25, cost_basis_sol=1.0,
                    gross_proceeds_sol=1.25, net_proceeds_sol=1.25,
                    status="CLOSED"),
        TradeRecord(strategy="s", mint="O", entry_time=T0, exit_time=None,
                    entry_price=1.0, exit_price=None, cost_basis_sol=0.0,
                    gross_proceeds_sol=0.0, net_proceeds_sol=0.0,
                    status="OPEN"),
    ]
    m = compute_metrics(trades).after_costs
    assert m.win_rate.value == pytest.approx(100.0) and m.win_rate.n == 1
    assert str(m.win_rate) == "100.00% (n=1)"
    assert m.closed_trades == 1 and m.open_trades == 1
    assert m.profitable_trades == 1


def test_daily_report_open_trade_not_a_loss(session, tmp_path):
    _closed_win_and_open(session)
    path = generate_daily_report(session, DAY, ["strat_a"], out_dir=tmp_path)
    text = path.read_text()
    assert "Win rate: 100.00% (n=1)" in text
    assert "Open trades (SIMULATED, excluded from win rate): 1" in text
    assert "Closed trades (SIMULATED): 1" in text
    assert "Wins / losses: 1 / 0" in text


def test_weekly_review_open_trade_not_a_loss(session, tmp_path):
    _closed_win_and_open(session)
    path = generate_weekly_review(session, DAY, ["strat_a"], out_dir=tmp_path)
    text = path.read_text()
    assert "100.00% (n=1)" in text
    assert "Open trades" in text  # its own column in the comparison table


def test_comparison_row_open_count():
    trades = [
        TradeRecord(strategy="s", mint="W", entry_time=T0,
                    exit_time=T0 + timedelta(hours=1), entry_price=1.0,
                    exit_price=1.25, cost_basis_sol=1.0,
                    gross_proceeds_sol=1.25, net_proceeds_sol=1.25,
                    status="CLOSED"),
        TradeRecord(strategy="s", mint="O", entry_time=T0, exit_time=None,
                    entry_price=1.0, status="OPEN"),
    ]
    rows = build_comparison({"s": compute_metrics(trades)})
    assert rows[0].win_rate == "100.00% (n=1)"
    assert rows[0].open_trades == 1 and rows[0].closed_trades == 1
    assert "| 1 | 1 |" in comparison_to_markdown(rows)
