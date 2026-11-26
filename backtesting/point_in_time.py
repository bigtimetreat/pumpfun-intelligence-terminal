"""Point-in-time helpers — the no-look-ahead discipline (Part 13).

Every record used by a backtest carries TWO times:

* ``event_time`` — when the underlying thing happened, and
* ``available_at`` — when that information became knowable to our system.

A decision at time ``t`` may only use records with ``available_at <= t``.
A feature timestamped (available) after the decision time must be exactly
as invisible as if it did not exist. This mirrors the discipline of
``scoring.feature_engine`` / ``strategies.base_strategy.FeatureView`` and
extends it to whole datasets: :func:`build_dataset` tags every record
with its availability time, and :class:`FeatureStore` will only ever hand
back a snapshot built from records available as-of the requested time.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from intelligence.common import naive


@dataclass
class TimedRecord:
    """One record tagged with its availability time."""
    event_time: datetime
    available_at: datetime
    payload: dict = field(default_factory=dict)
    mint: str | None = None
    kind: str = ""

    def __post_init__(self):
        # Availability can never precede the event itself; if a caller
        # supplies an earlier availability that is a data bug — clamp it
        # to the event time rather than silently allowing look-ahead.
        if naive(self.available_at) < naive(self.event_time):
            self.available_at = self.event_time


def build_dataset(records) -> list[TimedRecord]:
    """Tag raw records with availability times and sort chronologically.

    Accepts TimedRecord objects or dicts with ``event_time`` /
    ``timestamp`` and optional ``available_at`` (defaults to the event
    time — information is never assumed available before it happened).
    The returned dataset is sorted by (available_at, event_time) so a
    consumer walking it in order can never see a record early.
    """
    out: list[TimedRecord] = []
    for r in records:
        if isinstance(r, TimedRecord):
            out.append(r)
            continue
        et = r.get("event_time") or r.get("timestamp")
        if et is None:
            raise ValueError("record has no event_time/timestamp to tag")
        out.append(TimedRecord(
            event_time=et,
            available_at=r.get("available_at") or et,
            payload=dict(r.get("payload") or r),
            mint=r.get("mint"),
            kind=r.get("kind", ""),
        ))
    return sorted(out, key=lambda x: (naive(x.available_at), naive(x.event_time)))


def as_of(records, t: datetime) -> list[TimedRecord]:
    """Records available at or before ``t`` — the only legal decision input."""
    tn = naive(t)
    return [r for r in build_dataset(records) if naive(r.available_at) <= tn]


def assert_no_lookahead(records, decision_time: datetime) -> None:
    """Raise if any record was available after ``decision_time``."""
    tn = naive(decision_time)
    bad = [r for r in records if naive(r.available_at) > tn]
    if bad:
        raise ValueError(
            f"look-ahead: {len(bad)} record(s) available after decision time {tn}")


class FeatureStore:
    """Cumulative per-mint feature history with as-of snapshots.

    Features arrive as (mint, features, available_at). A snapshot as-of
    ``t`` merges, in availability order, only the updates whose
    availability is <= t. Later updates — even if already stored — are
    excluded, which is what makes replay decisions reproducible and free
    of look-ahead.
    """

    def __init__(self):
        self._updates: dict[str, list[tuple[datetime, dict]]] = {}

    def add(self, mint: str, features: dict, available_at: datetime) -> None:
        if not features:
            return
        self._updates.setdefault(mint, []).append((available_at, dict(features)))

    def snapshot_as_of(self, mint: str, t: datetime):
        """Return (features, feature_available_at) usable at time ``t``.

        ``feature_available_at`` maps each feature name to the time its
        latest included update became available, so downstream
        ``FeatureView`` guards keep working unchanged.
        """
        tn = naive(t)
        merged: dict = {}
        available: dict = {}
        updates = sorted(self._updates.get(mint, []),
                         key=lambda x: naive(x[0]))
        for avail, feats in updates:
            if naive(avail) > tn:
                break
            for k, v in feats.items():
                merged[k] = v
                available[k] = avail
        return merged, available

    def mints(self) -> list[str]:
        return sorted(self._updates)
