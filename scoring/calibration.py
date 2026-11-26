"""Calibration utilities — spec Part 9.

Provides reliability-bin computation for use once labelled outcomes exist.
Pure function: bins (predicted, outcome) pairs and reports, per bin, the
count, mean prediction and observed frequency. With no data it returns
an empty list — it never fabricates calibration results.
"""
from __future__ import annotations


def reliability_bins(predictions, outcomes, n_bins=10):
    if len(predictions) != len(outcomes):
        raise ValueError("predictions and outcomes must have equal length")
    bins = []
    for i in range(n_bins):
        lo, hi = i / n_bins, (i + 1) / n_bins
        pairs = [(p, o) for p, o in zip(predictions, outcomes)
                 if (lo <= p < hi) or (i == n_bins - 1 and p == hi)]
        if not pairs:
            continue
        bins.append({
            "bin": i, "range": [lo, hi], "count": len(pairs),
            "mean_predicted": round(sum(p for p, _ in pairs) / len(pairs), 4),
            "observed_frequency": round(sum(o for _, o in pairs) / len(pairs), 4),
        })
    return bins


def expected_calibration_error(predictions, outcomes, n_bins=10):
    bins = reliability_bins(predictions, outcomes, n_bins=n_bins)
    total = sum(b["count"] for b in bins)
    if not total:
        return None
    return round(sum(b["count"] / total * abs(b["mean_predicted"] - b["observed_frequency"])
                     for b in bins), 4)
