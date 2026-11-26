"""Launch score — spec Part 9.

A score is not a probability. This 0-100 score is a deterministic,
documented weighted sum of point-in-time features; it does NOT estimate
the probability that a token will succeed or is safe.

Weights (sum to 100, EXPERIMENTAL initial settings — hypotheses, not
established facts):
  deployer_reputation_score   20   (feature value 0-100, scaled to 0-1)
  authority_status            15   (mint revoked=1, unknown=0.5, active=0)
  holder_concentration        15   (1 - top10_pct/100)
  insider/bundle inverse      15   (1 - insider_concentration)
  liquidity                   10   (secured locked+burned fraction; falls
                                    back to a capped log scale on SOL)
  developer_holdings inverse  10   (1 - dev_pct/100, dev>=50% -> 0)
  buyer_diversity             10   (unique_buyers / (unique_buyers + 10))
  buy/sell imbalance           5   ((imbalance + 1) / 2)
A missing feature contributes the neutral 0.5 of its weight and is listed
in ``missing_features`` — missing data is never silently treated as good.
"""
from __future__ import annotations

import math

WEIGHTS = {
    "deployer_reputation": 20.0,
    "authority_status": 15.0,
    "holder_concentration": 15.0,
    "insider_inverse": 15.0,
    "liquidity": 10.0,
    "developer_holdings_inverse": 10.0,
    "buyer_diversity": 10.0,
    "buy_sell_imbalance": 5.0,
}
NEUTRAL = 0.5


def _clamp01(x):
    return max(0.0, min(1.0, x))


def _subscores(f):
    subs, missing = {}, []
    def set_or_neutral(name, value):
        if value is None:
            subs[name] = NEUTRAL
            missing.append(name)
        else:
            subs[name] = _clamp01(value)
    set_or_neutral("deployer_reputation",
                   f.get("deployer_reputation_score") / 100.0
                   if f.get("deployer_reputation_score") is not None else None)
    auth = (f.get("mint_authority") or "")
    set_or_neutral("authority_status",
                   1.0 if str(auth).lower() in ("revoked", "none") else
                   0.0 if str(auth).lower() in ("active", "present") else None)
    set_or_neutral("holder_concentration",
                   1.0 - f["top10_concentration_pct"] / 100.0
                   if f.get("top10_concentration_pct") is not None else None)
    conc = f.get("insider_concentration", f.get("bundle_concentration"))
    set_or_neutral("insider_inverse", 1.0 - conc if conc is not None else None)
    secured = None
    if f.get("liquidity_locked_pct") is not None or f.get("liquidity_burned_pct") is not None:
        secured = min(100.0, (f.get("liquidity_locked_pct") or 0) + (f.get("liquidity_burned_pct") or 0)) / 100.0
    elif f.get("liquidity_sol"):
        secured = _clamp01(math.log1p(f["liquidity_sol"]) / math.log1p(100.0))
    set_or_neutral("liquidity", secured)
    set_or_neutral("developer_holdings_inverse",
                   1.0 - min(f["developer_holdings_pct"], 50.0) / 50.0
                   if f.get("developer_holdings_pct") is not None else None)
    ub = f.get("unique_buyers")
    set_or_neutral("buyer_diversity", ub / (ub + 10.0) if ub is not None else None)
    imb = f.get("buy_sell_imbalance")
    set_or_neutral("buy_sell_imbalance", (imb + 1.0) / 2.0 if imb is not None else None)
    return subs, missing


def creator_benchmark(features):
    """The creator's original four-part benchmark, kept SEPARATE from the
    0-100 score and labelled as a benchmark, per Part 9:
    ALIVE / ORGANIC / FLUSH / NOT_CHASING — each PASS / FAIL / UNKNOWN."""
    f = features
    alive = "UNKNOWN"
    if f.get("price_change") is not None or f.get("unique_buyers") is not None:
        alive = "PASS" if (f.get("unique_buyers") or 0) > 0 else "FAIL"
    organic = "UNKNOWN"
    if f.get("unique_buyers") is not None and f.get("buy_sell_imbalance") is not None:
        organic = "PASS" if f["unique_buyers"] >= 3 and f["buy_sell_imbalance"] >= 0 else "FAIL"
    flush = "UNKNOWN"
    if f.get("liquidity_sol") is not None:
        flush = "PASS" if f["liquidity_sol"] > 0 else "FAIL"
    chasing = "UNKNOWN"
    if f.get("price_change") is not None:
        # EXPERIMENTAL: >50% already up from first stored mark = chasing.
        chasing = "PASS" if f["price_change"] <= 0.5 else "FAIL"
    return {"ALIVE": alive, "ORGANIC": organic, "FLUSH": flush, "NOT_CHASING": chasing,
            "label": "creator four-part benchmark (separate from launch score)"}


def launch_score(features):
    """Deterministic 0-100 launch score for a feature dict. Not a probability."""
    subs, missing = _subscores(features)
    total = sum(WEIGHTS[k] * subs[k] for k in WEIGHTS)
    return {
        "launch_score": round(total, 4),
        "subscores": {k: round(v, 4) for k, v in subs.items()},
        "weights": dict(WEIGHTS),
        "missing_features": missing,
        "benchmark": creator_benchmark(features),
        "note": "score is not a probability; weights are EXPERIMENTAL settings",
    }
