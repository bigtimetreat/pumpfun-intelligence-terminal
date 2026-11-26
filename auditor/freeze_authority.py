"""Layer 2 — freeze authority. PASS only when demonstrably revoked/absent."""
from backend.database.schema import AuthoritySnapshot
from .common import latest, result

def check(session, mint, thresholds=None, as_of=None):
    snap = latest(session, AuthoritySnapshot, mint, "snapshot_at", as_of)
    if snap is None or not snap.freeze_authority or str(snap.freeze_authority).lower() in ("unknown",):
        return result("freeze_authority", "UNKNOWN", "no authority snapshot / freeze authority unknown")
    v = str(snap.freeze_authority).lower()
    if v in ("revoked", "none", "null", "disabled"):
        return result("freeze_authority", "PASS", f"freeze authority demonstrably revoked/absent ({snap.freeze_authority})")
    if v in ("active", "present"):
        return result("freeze_authority", "FAIL", f"freeze authority remains active ({snap.freeze_authority})")
    return result("freeze_authority", "UNKNOWN", f"unrecognised freeze authority value: {snap.freeze_authority}")
