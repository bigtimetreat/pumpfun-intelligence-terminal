"""Layer 1 — mint authority. PASS only when demonstrably revoked."""
from backend.database.schema import AuthoritySnapshot
from .common import latest, result

def check(session, mint, thresholds=None, as_of=None):
    snap = latest(session, AuthoritySnapshot, mint, "snapshot_at", as_of)
    if snap is None or not snap.mint_authority or str(snap.mint_authority).lower() in ("unknown",):
        return result("mint_authority", "UNKNOWN", "no authority snapshot / mint authority unknown")
    v = str(snap.mint_authority).lower()
    if v in ("revoked", "none", "null", "disabled"):
        return result("mint_authority", "PASS", f"mint authority demonstrably revoked ({snap.mint_authority})")
    if v in ("active", "present"):
        return result("mint_authority", "FAIL", f"mint authority remains active ({snap.mint_authority})")
    return result("mint_authority", "UNKNOWN", f"unrecognised mint authority value: {snap.mint_authority}")
