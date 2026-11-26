"""Phase 6 backtesting tests — synthetic fixtures only, deterministic.

Fixture stream covers three mints: WIN (price doubles), DEAD (goes
unsellable — must stay in the results), GRAD (graduates to PumpSwap and
rises). No survivorship filtering anywhere.
"""
import inspect
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import BacktestResult, BacktestRun, Base
from backtesting.experiment_manager import (
    BASELINES, ExperimentManager, classify_strategy,
)
from backtesting.historical_runner import BacktestConfig, HistoricalRunner, ReplayEvent
from backtesting.performance_metrics import Percentage, TradeRecord, compute_metrics
from backtesting.point_in_time import FeatureStore, build_dataset
from backtesting.walk_forward import (
    UntouchedTestSet, chronological_split, partition_events,
    select_parameters, tuning_api_is_test_blind, walk_forward_windows,
)
from strategies.base_strategy import BUY, WAIT, BaseStrategy, StrategyContext

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
LAUNCH_PRICE = 30.0 / 1_073_000_000.0


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bt.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def fixture_events():
    ev = []
    # WIN: created, bought at launch, price doubles.
    ev.append(ReplayEvent("WIN", T0, "create"))
    ev.append(ReplayEvent("WIN", T0 + timedelta(minutes=5), "observation",
                          price=LAUNCH_PRICE * 2))
    # DEAD: created, bought at launch, then dies (no exit liquidity).
    ev.append(ReplayEvent("DEAD", T0, "create"))
    ev.append(ReplayEvent("DEAD", T0 + timedelta(minutes=5), "dead", evaluate=False))
    # GRAD: created, graduates, trades on PumpSwap at 3x.
    ev.append(ReplayEvent("GRAD", T0, "create"))
    ev.append(ReplayEvent("GRAD", T0 + timedelta(minutes=10), "graduate",
                          price=LAUNCH_PRICE * 3))
    ev.append(ReplayEvent("GRAD", T0 + timedelta(minutes=15), "observation",
                          price=LAUNCH_PRICE * 3))
    return ev


def run_fixture(session):
    runner = HistoricalRunner(session, BacktestConfig(position_size_sol=0.5))
    return runner.run(BASELINES["buy_every_eligible"](), fixture_events())


# ---- replay engine ---------------------------------------------------------

def test_replay_includes_dead_and_graduated_mints(session):
    outcome = run_fixture(session)
    by_mint = {t.mint: t for t in outcome.trades}
    assert set(by_mint) == {"WIN", "DEAD", "GRAD"}  # nothing filtered out
    assert by_mint["DEAD"].unsellable is True
    assert by_mint["DEAD"].status == "UNSELLABLE"
    assert by_mint["DEAD"].net_pnl_sol < 0  # valued at 0 exit, cost kept
    assert by_mint["WIN"].net_pnl_sol > 0
    assert by_mint["GRAD"].net_pnl_sol > 0
    assert outcome.metrics.after_costs.unsellable_rate.n == 3
    assert outcome.metrics.after_costs.unsellable_rate.value == pytest.approx(100.0 / 3)


def test_replay_persists_run_and_results(session):
    outcome = run_fixture(session)
    assert session.query(BacktestRun).count() == 1
    assert session.query(BacktestResult).count() == 1
    row = session.query(BacktestResult).first()
    assert row.run_id == outcome.run_id and row.trade_count == 3


def test_replay_is_deterministic(session, tmp_path):
    first = run_fixture(session)
    engine2 = create_engine(f"sqlite:///{tmp_path / 'bt2.db'}")
    Base.metadata.create_all(bind=engine2)
    s2 = sessionmaker(bind=engine2)()
    second = run_fixture(s2)
    s2.close()
    engine2.dispose()
    key = lambda o: sorted((t.mint, round(t.net_pnl_sol, 10), t.status,
                            round(t.entry_price, 15)) for t in o.trades)
    assert key(first) == key(second)
    assert first.metrics.after_costs.net_profit_sol == \
        pytest.approx(second.metrics.after_costs.net_profit_sol)


def test_random_baseline_seeded_reproducible(session, tmp_path):
    def run(sess):
        runner = HistoricalRunner(sess, BacktestConfig())
        return runner.run(BASELINES["random_eligible"](seed=7), fixture_events())
    a = run(session)
    engine2 = create_engine(f"sqlite:///{tmp_path / 'bt3.db'}")
    Base.metadata.create_all(bind=engine2)
    s2 = sessionmaker(bind=engine2)()
    b = run(s2)
    s2.close()
    engine2.dispose()
    assert [(t.mint, t.net_pnl_sol) for t in a.trades] == \
           [(t.mint, t.net_pnl_sol) for t in b.trades]


def test_no_trade_baseline_trades_nothing(session):
    runner = HistoricalRunner(session, BacktestConfig())
    outcome = runner.run(BASELINES["no_trade"](), fixture_events())
    assert outcome.trades == []
    assert outcome.metrics.after_costs.trades == 0
    assert len(outcome.rejections) > 0


# ---- point-in-time / no look-ahead -----------------------------------------

class SignalStrategy(BaseStrategy):
    strategy_id = "signal_test"

    def evaluate(self, ctx, session=None):
        if ctx.view().get("signal") == 1:
            return self._decide(ctx, BUY, "signal visible")
        return self._decide(ctx, WAIT, "signal not yet available")


def test_feature_available_after_decision_time_is_invisible(session):
    future = T0 + timedelta(minutes=10)
    events = [
        ReplayEvent("M1", T0, "create", features={"signal": 1},
                    feature_available_at={"signal": future}),
        ReplayEvent("M1", future, "observation", price=LAUNCH_PRICE),
    ]
    runner = HistoricalRunner(session, BacktestConfig())
    outcome = runner.run(SignalStrategy(), events)
    # The buy could only happen at/after the feature's availability time:
    assert len(outcome.trades) == 1
    assert outcome.trades[0].entry_time >= future


def test_feature_store_snapshot_excludes_future_updates():
    store = FeatureStore()
    store.add("M", {"a": 1}, T0)
    store.add("M", {"a": 2, "b": 9}, T0 + timedelta(hours=1))
    feats, avail = store.snapshot_as_of("M", T0 + timedelta(minutes=30))
    assert feats == {"a": 1}
    feats2, _ = store.snapshot_as_of("M", T0 + timedelta(hours=2))
    assert feats2 == {"a": 2, "b": 9}


def test_build_dataset_tags_availability_and_sorts():
    ds = build_dataset([
        {"mint": "M", "timestamp": T0 + timedelta(minutes=5)},
        {"mint": "M", "timestamp": T0},
    ])
    assert [d.event_time for d in ds] == [T0, T0 + timedelta(minutes=5)]
    assert all(d.available_at >= d.event_time for d in ds)


# ---- walk-forward ------------------------------------------------------------

def test_walk_forward_splits_chronological_and_disjoint():
    splits = chronological_split(T0, T0 + timedelta(days=100))
    train, val, test = splits
    assert train.end == val.start and val.end == test.start
    assert train.start < train.end <= val.start < val.end <= test.start < test.end
    events = [ReplayEvent("M", T0 + timedelta(days=d), "observation")
              for d in (5, 65, 85)]
    parts = partition_events(events, splits)
    assert [len(parts[k]) for k in ("train", "validation", "test")] == [1, 1, 1]


def test_walk_forward_windows_chronological():
    windows = walk_forward_windows(T0, T0 + timedelta(days=90), n_windows=3)
    assert len(windows) == 3
    for w in windows:
        assert w.train.start < w.train.end <= w.validation.start
        assert w.validation.end <= w.test.start < w.test.end
    assert windows[0].test.start < windows[-1].test.start


def test_test_set_structurally_untouchable_for_tuning():
    assert tuning_api_is_test_blind()
    assert "test" not in " ".join(inspect.signature(select_parameters).parameters)
    holdout = UntouchedTestSet([1, 2, 3])
    with pytest.raises(RuntimeError):
        holdout.tune(lambda c: c)
    assert holdout.evaluate(lambda evts: sum(evts)) == 6
    with pytest.raises(RuntimeError):
        holdout.evaluate(lambda evts: 0)  # second evaluation = tuning on holdout


def test_select_parameters_uses_train_and_validation_only():
    train = [ReplayEvent("M", T0, "observation")]
    val = [ReplayEvent("M", T0 + timedelta(days=1), "observation")]
    seen_lengths = []

    def scorer(candidate, events):
        seen_lengths.append(len(events))
        return candidate

    best = select_parameters([1, 5, 3], train, val, scorer)
    assert best == 5
    assert seen_lengths == [2, 2, 2]  # train+validation only, never a test set


# ---- performance metrics (hand-checked) --------------------------------------

def _trade(entry_off_s, exit_off_s, cost, gross, net, fees=0.1, **kw):
    return TradeRecord(
        strategy="hand", mint=kw.pop("mint", "M"), entry_time=T0 + timedelta(seconds=entry_off_s),
        exit_time=T0 + timedelta(seconds=exit_off_s), entry_price=1.0, exit_price=1.0,
        quantity=1.0, cost_basis_sol=cost, gross_proceeds_sol=gross,
        net_proceeds_sol=net, fees_sol=fees, slippage_pct=1.0, latency_ms=900.0, **kw)


def hand_trades():
    return [
        _trade(0, 100, 1.0, 1.6, 1.5, mint="A"),    # after-cost +0.5
        _trade(0, 200, 1.0, 0.6, 0.5, mint="B"),    # after-cost -0.5
        _trade(0, 300, 1.0, 1.2, 1.1, mint="C"),    # after-cost +0.1
    ]


def test_metrics_hand_checked_exact():
    bundle = compute_metrics(hand_trades(), initial_capital_sol=10.0,
                             sol_price_usd=200.0)
    m = bundle.after_costs
    assert m.trades == 3 and m.profitable_trades == 2
    assert m.win_rate.value == pytest.approx(200.0 / 3) and m.win_rate.n == 3
    assert m.net_expectancy_sol == pytest.approx(0.1 / 3)
    assert m.profit_factor == pytest.approx(0.6 / 0.5)
    assert m.gross_profit_sol == pytest.approx(0.6)
    assert m.net_profit_sol == pytest.approx(0.1)
    # Equity curve +0.5, 0.0, +0.1: peak 0.5 -> trough 0.0 = 0.5 drawdown.
    assert m.max_drawdown_sol == pytest.approx(0.5)
    assert m.avg_win_sol == pytest.approx(0.3)
    assert m.avg_loss_sol == pytest.approx(-0.5)
    assert m.avg_holding_seconds == pytest.approx(200.0)
    assert m.median_holding_seconds == pytest.approx(200.0)
    assert m.return_on_capital.value == pytest.approx(1.0)  # 0.1 / 10 SOL
    assert m.avg_latency_ms == pytest.approx(900.0)
    assert m.p95_latency_ms == pytest.approx(900.0)
    assert m.pnl_usd == pytest.approx(20.0)
    assert "assumption" in (bundle.sol_price_assumption or "") or \
        bundle.sol_price_assumption  # USD labelled as an assumption


def test_metrics_before_costs_differ_from_after_costs():
    bundle = compute_metrics(hand_trades(), initial_capital_sol=10.0)
    # Before costs: +0.6, -0.4, +0.2 = +0.4; after costs: +0.1.
    assert bundle.before_costs.net_profit_sol == pytest.approx(0.4)
    assert bundle.after_costs.net_profit_sol == pytest.approx(0.1)
    assert bundle.before_costs.net_expectancy_sol == pytest.approx(0.4 / 3)


def test_percentages_cannot_render_without_n():
    p = Percentage(62.5, 8)
    assert str(p) == "62.50% (n=8)"
    assert f"{p}" == "62.50% (n=8)"
    assert p.to_dict() == {"pct": 62.5, "n": 8}
    bundle = compute_metrics(hand_trades())
    for metrics in (bundle.before_costs, bundle.after_costs):
        for field_name in ("win_rate", "unsellable_rate", "failed_entry_rate",
                           "failed_exit_rate", "fee_pct", "return_on_capital",
                           "capital_utilization", "max_drawdown_pct"):
            rendered = str(getattr(metrics, field_name))
            assert "(n=" in rendered, field_name


def test_metrics_empty_is_honest():
    bundle = compute_metrics([], initial_capital_sol=10.0)
    m = bundle.after_costs
    assert m.trades == 0 and m.win_rate.value is None and m.win_rate.n == 0
    assert m.net_profit_sol == 0.0 and m.pnl_usd is None


# ---- experiment manager / Part 22 classifier --------------------------------

def _metrics_from_pnls(pnls, capital=10.0):
    trades = [_trade(0, 100 * (i + 1), 1.0, 1.0 + p, 1.0 + p, fees=0.0,
                     mint=f"M{i}") for i, p in enumerate(pnls)]
    return compute_metrics(trades, initial_capital_sol=capital).after_costs


def test_classifier_validated_when_all_gates_pass():
    m = _metrics_from_pnls([0.2] * 25 + [-0.1] * 10)   # 35 trades, PF 5.0
    oos = _metrics_from_pnls([0.2] * 20 + [-0.1] * 10)
    result = classify_strategy(m, out_of_sample_metrics=oos)
    assert result.status == "VALIDATED", result.gates


def test_classifier_backtested_without_oos():
    m = _metrics_from_pnls([0.2] * 25 + [-0.1] * 10)
    assert classify_strategy(m).status == "BACKTESTED"


def test_classifier_failed_is_not_softened():
    m = _metrics_from_pnls([-0.2] * 25 + [0.1] * 10)   # negative expectancy
    result = classify_strategy(m)
    assert result.status == "FAILED"
    assert "positive_net_expectancy_after_costs" in result.failed_gates


def test_classifier_insufficient_data():
    m = _metrics_from_pnls([0.5] * 5)  # profitable but far too few trades
    assert classify_strategy(m).status == "INSUFFICIENT_DATA"


def test_experiment_configs_are_versioned(session):
    mgr = ExperimentManager(session)
    v1 = mgr.save_config("sniper-grid", "launch_sniper", {"size": 0.5})
    v2 = mgr.save_config("sniper-grid", "launch_sniper", {"size": 0.25})
    assert v1.version == "v1" and v2.version == "v2" and v1.id != v2.id
    assert len(mgr.list_configs("launch_sniper")) == 2
    fp1 = mgr.fingerprint(v1, BacktestConfig())
    fp2 = mgr.fingerprint(v2, BacktestConfig())
    assert fp1 != fp2
