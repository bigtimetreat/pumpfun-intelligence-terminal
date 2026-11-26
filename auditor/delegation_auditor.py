"""Layer 8 — token-account delegations / suspicious control relationships.

Delegation data, when stored, lives in holder-snapshot raw_payload JSON
(keys: suspicious_delegate_count / delegations). No stored delegation
evidence means UNKNOWN — never a pass.
"""
from backend.database.schema import HolderSnapshot
from .common import latest, parse_payload, result

def check(session, mint, thresholds=None, as_of=None):
    snap = latest(session, HolderSnapshot, mint, "snapshot_at", as_of)
    if snap is None:
        return result("delegation", "UNKNOWN", "no holder snapshot; delegation data unavailable")
    payload = parse_payload(snap.raw_payload)
    count = payload.get("suspicious_delegate_count")
    if count is None and isinstance(payload.get("delegations"), list):
        count = sum(1 for d in payload["delegations"] if isinstance(d, dict) and d.get("suspicious"))
    if count is None:
        return result("delegation", "UNKNOWN", "no delegation evidence in stored snapshot payload")
    count = int(count)
    if count == 0:
        return result("delegation", "PASS", "no suspicious delegate controlling holder accounts")
    if count == 1:
        return result("delegation", "WARNING", "1 suspicious delegate relationship recorded")
    return result("delegation", "FAIL", f"{count} suspicious delegate relationships recorded")
