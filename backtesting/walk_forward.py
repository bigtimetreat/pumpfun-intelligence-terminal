"""Chronological train / validation / untouched-test splitting (Part 13).

Rules enforced here, structurally rather than by convention:

* Splits are by TIME, contiguous and disjoint. Nothing is ever shuffled.
* Parameter selection takes TRAIN + VALIDATION ONLY. The function
  :func:`select_parameters` has no test parameter at all — there is no
  argument through which holdout data could reach tuning.
* The test window is wrapped in :class:`UntouchedTestSet`, whose only
  public operation is a single final ``evaluate``. It exposes no tuning
  entry point, and calling ``evaluate`` twice raises: a holdout you can
  re-run against after every tweak is not a holdout.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import datetime, timedelta

from intelligence.common import naive


@dataclass(frozen=True)
class Split:
    name: str  # train / validation / test
    start: datetime
    end: datetime  # exclusive

    def contains(self, t: datetime) -> bool:
        return naive(self.start) <= naive(t) < naive(self.end)


def chronological_split(start: datetime, end: datetime,
                        train_frac: float = 0.6, validation_frac: float = 0.2):
    """Contiguous (train, validation, test) splits covering [start, end)."""
    if not (0 < train_frac < 1 and 0 <= validation_frac < 1
            and train_frac + validation_frac < 1):
        raise ValueError("fractions must leave a positive test share")
    total = naive(end) - naive(start)
    t_end = naive(start) + total * train_frac
    v_end = t_end + total * validation_frac
    return (Split("train", naive(start), t_end),
            Split("validation", t_end, v_end),
            Split("test", v_end, naive(end)))


def assign_split(t: datetime, splits) -> str | None:
    for s in splits:
        if s.contains(t):
            return s.name
    return None


def partition_events(events, splits):
    """Partition event objects/dicts (with .timestamp or ['timestamp'])
    into {split_name: [events]} by time. Events outside all splits are
    dropped and counted under 'outside'."""
    out = {s.name: [] for s in splits}
    out["outside"] = []
    for e in events:
        t = getattr(e, "timestamp", None)
        if t is None and isinstance(e, dict):
            t = e.get("timestamp") or e.get("event_time")
        name = assign_split(t, splits) if t is not None else None
        out[name or "outside"].append(e)
    return out


@dataclass
class WalkForwardWindow:
    index: int
    train: Split
    validation: Split
    test: Split


def walk_forward_windows(start: datetime, end: datetime,
                         n_windows: int = 3,
                         min_train_frac: float = 0.4) -> list[WalkForwardWindow]:
    """Expanding-train walk-forward windows across [start, end).

    The timeline after an initial minimum training block is divided into
    ``n_windows`` equal steps; each window trains on everything before
    its step, validates on the first half of the step and tests on the
    second half. All windows are chronological and disjoint in their
    validation/test portions.
    """
    if n_windows < 1:
        raise ValueError("n_windows must be >= 1")
    total = naive(end) - naive(start)
    first_train_end = naive(start) + total * min_train_frac
    step = (naive(end) - first_train_end) / n_windows
    windows = []
    for i in range(n_windows):
        step_start = first_train_end + step * i
        mid = step_start + step / 2
        step_end = step_start + step
        windows.append(WalkForwardWindow(
            index=i,
            train=Split("train", naive(start), step_start),
            validation=Split("validation", step_start, mid),
            test=Split("test", mid, step_end),
        ))
    return windows


def select_parameters(candidates, train_events, validation_events, scorer):
    """Pick the best candidate using TRAIN + VALIDATION data only.

    ``scorer(candidate, events) -> float`` (higher is better) is run on
    the concatenation of train and validation events. There is
    deliberately NO test/holdout parameter: tuning on the untouched test
    window is structurally impossible through this API.
    """
    data = list(train_events) + list(validation_events)
    scored = [(scorer(c, data), c) for c in candidates]
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1]


class UntouchedTestSet:
    """A holdout that can be evaluated exactly once, and never tuned on."""

    def __init__(self, events, split: Split | None = None):
        self._events = list(events)
        self.split = split
        self._evaluated = False

    def __len__(self):
        return len(self._events)

    @property
    def evaluated(self) -> bool:
        return self._evaluated

    def tune(self, *args, **kwargs):
        raise RuntimeError(
            "the untouched test set cannot be used for parameter tuning")

    def evaluate(self, fn):
        """Run the FINAL evaluation ``fn(events)`` once. A second call —
        e.g. after tweaking parameters in response to the first result —
        raises, because that is tuning on the holdout."""
        if self._evaluated:
            raise RuntimeError(
                "test set already evaluated once; re-running after changes "
                "would tune on the holdout")
        self._evaluated = True
        return fn(list(self._events))


def tuning_api_is_test_blind() -> bool:
    """Self-check used by tests: select_parameters has no test input."""
    params = inspect.signature(select_parameters).parameters
    return not any("test" in p or "holdout" in p for p in params)
