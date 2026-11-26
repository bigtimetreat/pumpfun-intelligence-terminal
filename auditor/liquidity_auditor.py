"""Layers 5+6 — liquidity / liquidity control and pool age / maturity.

Distinguishes actual locked liquidity, burned liquidity and merely
observed pool balances: a pool balance alone, with no locked/burned
evidence, can never PASS.
"""
from backend.database.schema import LiquiditySnapshot
from .common import EXPERIMENTAL_THRESHOLDS, latest, result

def check(session, mint, thresholds=None, as_of=None):
    th = {**EXPERIMENTAL_THRESHOLDS, **(thresholds or {})}
    snap = latest(session, LiquiditySnapshot, mint, "snapshot_at", as_of)
    if snap is None:
        return result("liquidity", "UNKNOWN", "no liquidity snapshot stored")
    if snap.liquidity_sol is not None and snap.liquidity_sol <= 0:
        return result("liquidity", "FAIL", "observed pool liquidity is zero")
    locked, burned = snap.locked_pct, snap.burned_pct
    age_note = ""
    if snap.pool_age_minutes is not None and snap.pool_age_minutes < th["min_pool_age_minutes"]:
        age_note = f"; pool age {snap.pool_age_minutes} min < experimental minimum {th['min_pool_age_minutes']} min"
    if locked is None and burned is None:
        return result("liquidity", "WARNING",
                      f"only a pool balance was observed ({snap.liquidity_sol} SOL); locked/burned "
                      f"liquidity is unverified, so this is not treated as secured liquidity{age_note}")
    secured = min(100.0, (locked or 0.0) + (burned or 0.0))
    detail = f"locked {locked}% / burned {burned}% -> secured {secured}%"
    if secured >= th["min_locked_or_burned_liquidity_pct"]:
        status = "WARNING" if age_note else "PASS"
        return result("liquidity", status, f"{detail}{age_note}")
    if secured >= 50.0:
        return result("liquidity", "WARNING", f"{detail}{age_note}")
    return result("liquidity", "FAIL", f"{detail}{age_note}")
