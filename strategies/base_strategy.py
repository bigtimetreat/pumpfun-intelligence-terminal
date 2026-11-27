"""Common strategy interface (Part 10) and point-in-time feature guard.

A strategy may only use information available at decision time: each
feature carries an availability timestamp, and ``FeatureView`` hides any
feature whose availability is after the decision time (returns None,
exactly as if the data did not exist yet).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from backend.database.schema import StrategyDecision
from intelligence.common import naive

BUY, WAIT, REJECT, EXIT, HOLD = "BUY", "WAIT", "REJECT", "EXIT", "HOLD"


@dataclass
class Decision:
    decision: str
    strategy_id: str
    mint: str
    timestamp: datetime
    reason: str
    confidence: float = 0.0
    variant: str | None = None
    metadata: dict = field(default_factory=dict)


class FeatureView:
    """Point-in-time view over a raw features dict."""

    def __init__(self, features: dict, available_at: dict | None, decision_time: datetime):
        self._features = features or {}
        self._available = available_at or {}
        self._decision_time = naive(decision_time)
        self.accessed: set[str] = set()

    def get(self, name, default=None):
        self.accessed.add(name)
        avail = self._available.get(name)
        if avail is not None and self._decision_time is not None and naive(avail) > self._decision_time:
            return default  # not yet knowable at decision time
        value = self._features.get(name, default)
        return default if value is None else value

    def has(self, name) -> bool:
        return self.get(name) is not None


@dataclass
class StrategyContext:
    mint: str
    decision_time: datetime
    features: dict = field(default_factory=dict)
    feature_available_at: dict = field(default_factory=dict)
    audit: dict | None = None          # token_safety.audit_token summary or None
    curve_state: object = None         # CurveState at decision time
    pool_state: object = None          # PoolState at decision time
    extra: dict = field(default_factory=dict)

    def view(self) -> FeatureView:
        return FeatureView(self.features, self.feature_available_at, self.decision_time)


class BaseStrategy:
    strategy_id = "base"
    experimental = True  # all thresholds are EXPERIMENTAL (config/strategies.yaml)

    def evaluate(self, ctx: StrategyContext, session=None) -> Decision:
        raise NotImplementedError

    def _decide(self, ctx, decision, reason, confidence=0.0, variant=None, **metadata) -> Decision:
        return Decision(decision=decision, strategy_id=self.strategy_id, mint=ctx.mint,
                        timestamp=ctx.decision_time, reason=reason, confidence=confidence,
                        variant=variant, metadata=metadata)

    def _unavailable_missing(self, ctx) -> list | None:
        """Phase 4: if the runner's data-availability probes say this
        strategy's required inputs have never been observed, return the
        list of missing input labels; otherwise None (evaluate normally).
        Absent availability info (unit tests, seeded backtests) means
        evaluate normally — the gate only fires on a positive probe
        result injected by the runner."""
        avail = (ctx.extra or {}).get("data_availability") or {}
        entry = avail.get(self.strategy_id) or {}
        if entry.get("status") == "DATA_SOURCE_UNAVAILABLE":
            return list(entry.get("missing") or [])
        return None

    def _data_unavailable(self, ctx, session, missing: list) -> Decision:
        """The honest no-data decision: WAIT (no action is taken on it),
        with the DATA SOURCE UNAVAILABLE status in the reason — the form
        that persists to strategy_decisions — and in the metadata."""
        reason = ("DATA SOURCE UNAVAILABLE: " + "; ".join(missing)
                  + " — strategy is not evaluating tokens until its "
                    "required data exists")
        d = self._decide(ctx, WAIT, reason, 0.0,
                         data_status="DATA_SOURCE_UNAVAILABLE",
                         missing_data=missing)
        return self._finish(ctx, session, d)

    def persist(self, session, decision: Decision) -> None:
        """Write the strategy_decisions row (REJECT/WAIT included)."""
        if session is None:
            return
        reason = decision.reason
        if decision.variant:
            reason = f"[variant={decision.variant}] {reason}"
        session.add(StrategyDecision(strategy=decision.strategy_id, mint=decision.mint,
                                     decision=decision.decision, reason=reason,
                                     confidence=decision.confidence,
                                     decided_at=decision.timestamp))
        session.commit()

    def _finish(self, ctx, session, decision: Decision) -> Decision:
        self.persist(session, decision)
        return decision
