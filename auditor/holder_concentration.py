"""Layer 4 — top-ten holder concentration."""
from backend.database.schema import HolderSnapshot
from .common import EXPERIMENTAL_THRESHOLDS, latest, result

def check(session, mint, thresholds=None, as_of=None):
    th = {**EXPERIMENTAL_THRESHOLDS, **(thresholds or {})}
    snap = latest(session, HolderSnapshot, mint, "snapshot_at", as_of)
    if snap is None or snap.top10_concentration_pct is None:
        return result("holder_concentration", "UNKNOWN", "no holder snapshot with top-10 concentration")
    pct = float(snap.top10_concentration_pct)
    limit = th["max_top10_concentration_pct"]
    if pct < limit:
        return result("holder_concentration", "PASS", f"top-10 concentration {pct}% < {limit}%")
    if pct < 40.0:
        return result("holder_concentration", "WARNING", f"top-10 concentration {pct}% >= {limit}%")
    return result("holder_concentration", "FAIL", f"top-10 concentration {pct}% >= 40%")
