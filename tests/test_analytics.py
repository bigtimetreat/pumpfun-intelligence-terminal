"""Phase 6 analytics tests — journal, daily/weekly reports, comparison."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from analytics.daily_report import generate_daily_report
from analytics.strategy_comparison import build_comparison, comparison_to_markdown
from analytics.trade_journal import (
    JournalWriter, alternative_entry_result, missed_opportunities,
)
from analytics.weekly_review import generate_weekly_review
from backend.database.schema import (
    Base, PaperTrade, ProviderHealth, StrategyDecision, SystemHealth,
    TradeJournal,
)
from backtesting.performance_metrics import TradeRecord, compute_metrics

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
DAY = date(2026, 1, 1)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'an.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def _paper_trade(session, strategy="strat_a", mint="M1", pnl=0.25, when=T0):
    row = PaperTrade(strategy=strategy, mint=mint, status="CLOSED",
                     entry_price=1.0, exit_price=1.25, net_pnl_sol=pnl,
                     opened_at=when, closed_at=when + timedelta(hours=1))
    session.add(row)
    session.commit()
    return row


# ---- trade journal -----------------------------------------------------------

def test_journal_records_trade_with_context_and_counterfactual(session):
    writer = JournalWriter(session)
    trade = TradeRecord(strategy="strat_a", mint="M1", entry_time=T0,
                        exit_time=T0 + timedelta(hours=1), entry_price=1.0,
                        exit_price=2.0, quantity=0.5, cost_basis_sol=0.5,
                        gross_proceeds_sol=1.0, net_proceeds_sol=0.95,
                        fees_sol=0.05)
    row = writer.record_trade(trade, entry_context={
        "known_at_entry": {"deployer_reputation_score": 80},
        "filters_passed": ["mint_authority"], "filters_failed": [],
        "alternative_entry_price": 0.5})
    ctx = json.loads(row.entry_context)
    assert ctx["known_at_entry"]["deployer_reputation_score"] == 80
    assert ctx["simulated_price"] == 1.0
    outcome = json.loads(row.outcome_notes)
    # Counterfactual: 0.5 SOL at 0.5 -> 1.0 tokens -> exit at 2.0 = +1.5 SOL.
    assert outcome["alternative_entry_counterfactual_sol"] == pytest.approx(1.5)
    assert row.net_realized_simulated_sol == pytest.approx(0.45)


def test_journal_rejection_and_missed_opportunity_queryable(session):
    writer = JournalWriter(session)
    writer.record_rejection(
        strategy="strat_a", mint="MOON", reason="insider concentration too high",
        known_at_entry={"insider_concentration": 22.0},
        filters_passed=["mint_authority"], filters_failed=["insider_concentration"],
        simulated_price=1.0,
        subsequent_outcome={"final_price": 2.5, "return_pct_after_rejection": 150.0},
        journaled_at=T0)
    writer.record_rejection(
        strategy="strat_a", mint="DUD", reason="weak deployer",
        simulated_price=1.0,
        subsequent_outcome={"final_price": 0.5, "return_pct_after_rejection": -50.0},
        journaled_at=T0)
    missed = missed_opportunities(session, min_return_pct=50.0)
    assert [m["mint"] for m in missed] == ["MOON"]
    assert missed[0]["return_pct_after_rejection"] == pytest.approx(150.0)
    assert session.query(TradeJournal).count() == 2


def test_counterfactual_hook_returns_none_without_data():
    assert alternative_entry_result(None, 2.0) is None
    assert alternative_entry_result(1.0, None) is None
    assert alternative_entry_result(1.0, 2.0, 0.5) == pytest.approx(0.5)


# ---- strategy comparison -------------------------------------------------------

def test_comparison_rows_are_independent_per_strategy():
    def bundle(pnls, sid):
        trades = [TradeRecord(strategy=sid, mint=f"{sid}{i}", entry_time=T0,
                              exit_time=T0 + timedelta(hours=1),
                              entry_price=1.0, exit_price=1.0, quantity=1.0,
                              cost_basis_sol=1.0, gross_proceeds_sol=1.0 + p,
                              net_proceeds_sol=1.0 + p)
                  for i, p in enumerate(pnls)]
        return compute_metrics(trades)
    rows = build_comparison({"winner": bundle([1.0, 1.0], "winner"),
                             "loser": bundle([-0.5, -0.5], "loser")})
    by = {r.strategy: r for r in rows}
    assert by["winner"].net_pnl_sol == pytest.approx(2.0)
    assert by["loser"].net_pnl_sol == pytest.approx(-1.0)  # not concealed
    md = comparison_to_markdown(rows)
    assert "winner" in md and "loser" in md and "(n=2)" in md


# ---- daily report ---------------------------------------------------------------

def test_daily_report_simulated_label_and_zero_trade_section(session, tmp_path):
    _paper_trade(session)
    session.add(ProviderHealth(provider="pumpportal", status="ok",
                                last_success_at=T0))
    session.add(SystemHealth(component="listener", status="Running",
                             last_heartbeat=T0))
    session.commit()
    path = generate_daily_report(session, DAY, ["strat_a", "quiet_strategy"],
                                 out_dir=tmp_path)
    text = path.read_text()
    assert "SIMULATED" in text
    assert "strat_a" in text and "quiet_strategy" in text
    quiet_section = text.split("quiet_strategy", 1)[1]
    assert "No trades today" in quiet_section
    assert "pumpportal" in text and "listener" in text
    assert path.name == "daily-2026-01-01.md"


def test_daily_report_rejected_counts(session, tmp_path):
    session.add(StrategyDecision(strategy="strat_a", mint="MX", decision="REJECT",
                                 reason="no", confidence=0.1, decided_at=T0))
    session.commit()
    path = generate_daily_report(session, DAY, ["strat_a"], out_dir=tmp_path)
    assert "Tokens rejected today: 1" in path.read_text()


# ---- weekly review ----------------------------------------------------------------

def test_weekly_review_generates_all_sections(session, tmp_path):
    _paper_trade(session, pnl=0.25)
    _paper_trade(session, mint="M2", pnl=-0.1, when=T0 + timedelta(days=1))
    writer = JournalWriter(session)
    writer.record_rejection(
        strategy="strat_a", mint="MOON", reason="too risky",
        filters_failed=["insider_concentration"], simulated_price=1.0,
        subsequent_outcome={"final_price": 3.0, "return_pct_after_rejection": 200.0},
        journaled_at=T0)
    path = generate_weekly_review(session, DAY, ["strat_a", "quiet_strategy"],
                                  out_dir=tmp_path)
    text = path.read_text()
    assert "SIMULATED" in text
    assert "Strategy comparison" in text
    assert "Filter effectiveness" in text and "no causal claims" in text
    assert "False positives" in text
    assert "Missed opportunities" in text and "MOON" in text
    assert "Calibration summary" in text
    assert "quiet_strategy" in text  # zero-trade strategy still compared
    assert path.name == "weekly-2026-01-01.md"
