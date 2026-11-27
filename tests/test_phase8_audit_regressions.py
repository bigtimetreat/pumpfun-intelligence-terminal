"""Phase 8 audit regression tests (Worker B).

Covers the one confirmed, small, clearly-wrong bug fixed in Phase 8:
backtesting/state_replay.chronological_splits used the last event's
timestamp as the (end-exclusive) split bound, silently dropping every
event at the final timestamp from train/validation/test.
"""
from datetime import datetime, timedelta

from backtesting.historical_runner import ReplayEvent
from backtesting.state_replay import chronological_splits
from backtesting.walk_forward import partition_events

T0 = datetime(2026, 1, 1, 0, 0, 0)


def _events(n=10):
    return [ReplayEvent(mint=f"M{i}", timestamp=T0 + timedelta(hours=i),
                        kind="state") for i in range(n)]


def test_chronological_splits_do_not_drop_final_event():
    events = _events()
    splits = chronological_splits(events)
    parts = partition_events(events, splits)
    assert parts["outside"] == []
    total = sum(len(parts[s.name]) for s in splits)
    assert total == len(events)
    # The final-timestamp event lands in the test split.
    assert events[-1] in parts["test"]


def test_chronological_splits_stay_chronological_and_disjoint():
    events = _events()
    splits = chronological_splits(events)
    parts = partition_events(events, splits)
    seen = []
    for s in splits:
        times = [e.timestamp for e in parts[s.name]]
        assert times == sorted(times)
        seen.extend(times)
    assert len(seen) == len(set(seen)) == len(events)
