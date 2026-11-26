"""Experiment management, baselines and Part 22 status classification.

* Experiment configs are VERSIONED rows in ``experiment_configs``:
  saving the same logical name again creates the next version, never a
  silent overwrite (Part 16: every change requires evidence, versioning
  and human approval — ``approved`` defaults to 0).
* Runs are reproducible: a config fingerprint (parameters + runner
  config + seed) is stored on the backtest run; the same config over
  the same dataset produces identical results.
* Baselines (Part 13) run through the exact same runner/executor as
  real strategies: buy-every-eligible-launch, random-eligible-entries
  (seeded), no-trade, simple-momentum.
* The Part 22 status classifier applies documented gates and never
  softens a failure: a strategy that fails a gate is FAILED.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field

from backend.database.schema import ExperimentConfig
from strategies.base_strategy import BUY, REJECT, WAIT, BaseStrategy

from .historical_runner import BacktestConfig, HistoricalRunner

# ---------------------------------------------------------------------------
# Part 22 validation gates (documented constants — change only by a new
# version of this module + human approval).
# ---------------------------------------------------------------------------
MIN_CLOSED_TRADES = 30          # adequate sample before any verdict but INSUFFICIENT_DATA
MIN_PROFIT_FACTOR = 1.20        # reasonable profit factor, after costs
MAX_DRAWDOWN_PCT_OF_CAPITAL = 35.0   # controlled maximum drawdown
MAX_UNSELLABLE_RATE_PCT = 10.0  # acceptable unsellable position rate
# Net expectancy must be > 0 after costs, in-sample AND out-of-sample.

STATUS_BACKTESTED = "BACKTESTED"
STATUS_VALIDATED = "VALIDATED"
STATUS_PAPER_TRADING = "PAPER_TRADING"
STATUS_INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
STATUS_FAILED = "FAILED"


@dataclass
class GateResult:
    gate: str
    passed: bool
    detail: str


@dataclass
class StatusResult:
    status: str
    gates: list[GateResult] = field(default_factory=list)

    @property
    def failed_gates(self) -> list[str]:
        return [g.gate for g in self.gates if not g.passed]


def classify_strategy(after_costs_metrics, out_of_sample_metrics=None,
                      initial_capital_sol: float = 10.0,
                      live_paper_trading: bool = False) -> StatusResult:
    """Classify a strategy per Part 22. ``after_costs_metrics`` and
    ``out_of_sample_metrics`` are performance_metrics.Metrics objects
    (after-costs view). A strategy that fails is FAILED — never renamed
    to something softer."""
    m = after_costs_metrics
    gates: list[GateResult] = []

    sample_ok = m.trades >= MIN_CLOSED_TRADES
    gates.append(GateResult(
        "adequate_sample_size", sample_ok,
        f"{m.trades} closed trades (n={m.trades}); gate requires >= {MIN_CLOSED_TRADES}"))
    if not sample_ok:
        return StatusResult(STATUS_INSUFFICIENT_DATA, gates)

    exp_ok = (m.net_expectancy_sol is not None and m.net_expectancy_sol > 0)
    gates.append(GateResult(
        "positive_net_expectancy_after_costs", exp_ok,
        f"net expectancy {m.net_expectancy_sol} SOL/trade (n={m.trades})"))
    pf = m.profit_factor
    pf_ok = pf is not None and pf >= MIN_PROFIT_FACTOR
    gates.append(GateResult(
        "profit_factor", pf_ok,
        f"profit factor {pf}; gate requires >= {MIN_PROFIT_FACTOR} (n={m.trades})"))
    dd_pct = m.max_drawdown_pct.value
    dd_ok = dd_pct is not None and dd_pct <= MAX_DRAWDOWN_PCT_OF_CAPITAL
    gates.append(GateResult(
        "controlled_max_drawdown", dd_ok,
        f"max drawdown {m.max_drawdown_pct} of capital; gate <= "
        f"{MAX_DRAWDOWN_PCT_OF_CAPITAL}%"))
    unsell = m.unsellable_rate.value
    unsell_ok = unsell is not None and unsell <= MAX_UNSELLABLE_RATE_PCT
    gates.append(GateResult(
        "acceptable_unsellable_rate", unsell_ok,
        f"unsellable rate {m.unsellable_rate}; gate <= {MAX_UNSELLABLE_RATE_PCT}%"))

    oos_ok = None
    if out_of_sample_metrics is not None:
        o = out_of_sample_metrics
        oos_ok = (o.trades > 0 and o.net_expectancy_sol is not None
                  and o.net_expectancy_sol > 0)
        gates.append(GateResult(
            "positive_out_of_sample", bool(oos_ok),
            f"OOS net expectancy {o.net_expectancy_sol} SOL/trade (n={o.trades})"))

    if not all([exp_ok, pf_ok, dd_ok, unsell_ok]) or oos_ok is False:
        return StatusResult(STATUS_FAILED, gates)
    if out_of_sample_metrics is None:
        # Passed every in-sample gate but has no untouched-holdout result:
        # BACKTESTED, not VALIDATED.
        return StatusResult(STATUS_BACKTESTED, gates)
    if live_paper_trading:
        return StatusResult(STATUS_PAPER_TRADING, gates)
    return StatusResult(STATUS_VALIDATED, gates)


# ---------------------------------------------------------------------------
# Baselines (Part 13) — same BaseStrategy interface, same runner.
# ---------------------------------------------------------------------------
class BuyEveryEligibleLaunch(BaseStrategy):
    """BUY whenever a mint is eligible (has a usable price/state and is
    not flagged dead) and we have not already decided on it."""
    strategy_id = "baseline_buy_every_eligible"

    def evaluate(self, ctx, session=None):
        f = ctx.view()
        if f.get("dead") or f.get("unsellable"):
            return self._finish(ctx, session, self._decide(
                ctx, REJECT, "token flagged dead/unsellable — not eligible"))
        if ctx.curve_state is None and ctx.pool_state is None:
            return self._finish(ctx, session, self._decide(
                ctx, WAIT, "no reconstructed state yet — not yet eligible"))
        return self._finish(ctx, session, self._decide(
            ctx, BUY, "baseline: buy every eligible launch", confidence=0.5))


class RandomEligibleEntries(BaseStrategy):
    """Seeded coin-flip entry on eligible launches. The RNG is seeded
    per (seed, mint) so replays are bit-for-bit reproducible regardless
    of evaluation order."""
    strategy_id = "baseline_random_eligible"

    def __init__(self, seed: int = 42, entry_probability: float = 0.5):
        self.seed = seed
        self.entry_probability = entry_probability

    def evaluate(self, ctx, session=None):
        f = ctx.view()
        if f.get("dead") or f.get("unsellable"):
            return self._finish(ctx, session, self._decide(
                ctx, REJECT, "token flagged dead/unsellable — not eligible"))
        if ctx.curve_state is None and ctx.pool_state is None:
            return self._finish(ctx, session, self._decide(
                ctx, WAIT, "no reconstructed state yet — not yet eligible"))
        digest = hashlib.sha256(f"{self.seed}:{ctx.mint}".encode()).hexdigest()
        rng = random.Random(int(digest[:16], 16))
        if rng.random() < self.entry_probability:
            return self._finish(ctx, session, self._decide(
                ctx, BUY, f"baseline: seeded random entry (seed={self.seed})",
                confidence=0.5))
        return self._finish(ctx, session, self._decide(
            ctx, REJECT, f"baseline: seeded random skip (seed={self.seed})"))


class NoTradeBaseline(BaseStrategy):
    strategy_id = "baseline_no_trade"

    def evaluate(self, ctx, session=None):
        return self._finish(ctx, session, self._decide(
            ctx, REJECT, "baseline: no-trade — never enters"))


class SimpleMomentumBaseline(BaseStrategy):
    """BUY when the point-in-time price change / buy-sell imbalance is
    positive; nothing fancier — that is the point of a baseline."""
    strategy_id = "baseline_simple_momentum"

    def evaluate(self, ctx, session=None):
        f = ctx.view()
        change = f.get("price_change")
        imbalance = f.get("buy_sell_imbalance")
        signal = change if change is not None else imbalance
        if signal is None:
            return self._finish(ctx, session, self._decide(
                ctx, WAIT, "baseline momentum: no momentum feature available yet"))
        if signal > 0:
            return self._finish(ctx, session, self._decide(
                ctx, BUY, f"baseline momentum: signal {signal} > 0", confidence=0.5))
        return self._finish(ctx, session, self._decide(
            ctx, REJECT, f"baseline momentum: signal {signal} <= 0"))


BASELINES = {
    "buy_every_eligible": BuyEveryEligibleLaunch,
    "random_eligible": RandomEligibleEntries,
    "no_trade": NoTradeBaseline,
    "simple_momentum": SimpleMomentumBaseline,
}


# ---------------------------------------------------------------------------
# Experiment configs
# ---------------------------------------------------------------------------
class ExperimentManager:
    def __init__(self, session):
        self.session = session

    def save_config(self, name: str, strategy: str, parameters: dict,
                    approved: bool = False) -> ExperimentConfig:
        """Save a parameter set as a NEW version. Existing versions are
        never overwritten; version is 'v1', 'v2', ... per logical name."""
        existing = (self.session.query(ExperimentConfig)
                    .filter(ExperimentConfig.strategy == strategy)
                    .all())
        versions = [r for r in existing
                    if r.name == name or r.name.startswith(f"{name} (v")]
        version = f"v{len(versions) + 1}"
        row_name = name if not versions else f"{name} (v{len(versions) + 1})"
        row = ExperimentConfig(name=row_name, strategy=strategy,
                               parameters_json=json.dumps(parameters, sort_keys=True),
                               version=version, approved=1 if approved else 0)
        self.session.add(row)
        self.session.commit()
        return row

    def get_config(self, config_id: int) -> ExperimentConfig | None:
        return self.session.get(ExperimentConfig, config_id)

    def list_configs(self, strategy: str | None = None):
        q = self.session.query(ExperimentConfig)
        if strategy:
            q = q.filter(ExperimentConfig.strategy == strategy)
        return q.order_by(ExperimentConfig.id).all()

    @staticmethod
    def fingerprint(config_row: ExperimentConfig, runner_cfg: BacktestConfig) -> str:
        payload = {"parameters": json.loads(config_row.parameters_json or "{}"),
                   "version": config_row.version,
                   "runner": runner_cfg.fingerprint()}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def run_experiment(self, config_row: ExperimentConfig, strategy, events,
                       runner_cfg: BacktestConfig | None = None):
        """Run one experiment config through the historical runner.
        Reproducible: same config + same dataset => same results."""
        runner = HistoricalRunner(self.session, runner_cfg or BacktestConfig())
        return runner.run(strategy, events)
