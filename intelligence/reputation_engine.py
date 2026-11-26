"""Deployer reputation / risk scores and dump-probability estimate.

Formulas (documented, deterministic, sample-size aware)
--------------------------------------------------------
perf_score = clamp((avg_performance + 1) / 2, 0, 1) when performance data
exists, else the neutral 0.5 (absence of data is not evidence either way).

raw_reputation (0-100) = 100 * (0.40 * graduation_rate
                              + 0.30 * survival_rate
                              + 0.30 * perf_score)
raw_risk       (0-100) = 100 * (0.70 * (1 - raw_reputation/100)
                              + 0.30 * insider_concentration)   [0-1 fraction]

Both are shrunk toward the neutral 50 with a prior weight of k=5 samples:
    score = (n * raw + 5 * 50) / (n + 5)
so a creator with one lucky launch cannot score near the extremes.

developer_dump_probability: when first-sale timing is observable, it is the
shrunk fraction of prior launches where the creator's first sale occurred
within DUMP_WINDOW_MINUTES of launch. When it is not observable, it falls
back to the shrunk fraction of launches that failed/went inactive. The
``basis`` string returned alongside states exactly which evidence was used.

IMPORTANT: these scores are research metrics, not probabilities of safety.
A high reputation score does not mean a creator or token is safe.
"""
from __future__ import annotations

from .common import clamp

PRIOR_WEIGHT = 5.0
NEUTRAL = 50.0
DUMP_WINDOW_MINUTES = 60.0  # EXPERIMENTAL setting, not an established fact


def _shrink(raw, n, neutral=NEUTRAL):
    return (n * raw + PRIOR_WEIGHT * neutral) / (n + PRIOR_WEIGHT) if n >= 0 else neutral


def reputation_score(graduation_rate, survival_rate, avg_performance,
                     insider_concentration, sample_size):
    """Return (reputation, risk) on 0-100 scales; see module docstring."""
    n = int(sample_size or 0)
    grad = graduation_rate if graduation_rate is not None else 0.0
    surv = survival_rate if survival_rate is not None else 0.0
    perf_score = clamp((avg_performance + 1.0) / 2.0) if avg_performance is not None else 0.5
    insider = clamp(insider_concentration) if insider_concentration is not None else 0.0
    if n == 0:
        return NEUTRAL, NEUTRAL
    raw_rep = 100.0 * (0.40 * grad + 0.30 * surv + 0.30 * perf_score)
    raw_risk = 100.0 * (0.70 * (1.0 - raw_rep / 100.0) + 0.30 * insider)
    return round(_shrink(raw_rep, n), 4), round(_shrink(raw_risk, n), 4)


def dump_probability(first_sale_minutes_list, failed_fraction, sample_size):
    """Return (estimate, basis). Research metric only — see docstring."""
    n = int(sample_size or 0)
    if n == 0:
        return 0.5, "no prior launches; neutral prior 0.5 (no evidence)"
    if first_sale_minutes_list:
        early = sum(1 for m in first_sale_minutes_list if m is not None and m <= DUMP_WINDOW_MINUTES)
        frac = early / len(first_sale_minutes_list)
        est = (len(first_sale_minutes_list) * frac + PRIOR_WEIGHT * 0.5) / (len(first_sale_minutes_list) + PRIOR_WEIGHT)
        return round(est, 4), (
            f"fraction of {len(first_sale_minutes_list)} launches with an observable "
            f"creator first sale within {DUMP_WINDOW_MINUTES:.0f} minutes, shrunk toward 0.5")
    if failed_fraction is not None:
        est = (n * failed_fraction + PRIOR_WEIGHT * 0.5) / (n + PRIOR_WEIGHT)
        return round(est, 4), (
            "first-sale timing not observable; shrunk fraction of prior launches "
            "that failed/went inactive used as a weak proxy")
    return 0.5, "no first-sale or failure evidence; neutral prior 0.5"
