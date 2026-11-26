"""Layer 3 — developer holdings (and selling, when a payload records it)."""
from backend.database.schema import HolderSnapshot
from .common import EXPERIMENTAL_THRESHOLDS, latest, parse_payload, result

def check(session, mint, thresholds=None, as_of=None):
    th = {**EXPERIMENTAL_THRESHOLDS, **(thresholds or {})}
    snap = latest(session, HolderSnapshot, mint, "snapshot_at", as_of)
    if snap is None or snap.developer_holdings_pct is None:
        return result("developer_holdings", "UNKNOWN", "no holder snapshot with developer holdings")
    pct = float(snap.developer_holdings_pct)
    limit = th["max_developer_holdings_pct"]
    selling = parse_payload(snap.raw_payload).get("developer_selling")
    note = f"; developer selling recorded: {selling}" if selling is not None else ""
    if pct < limit:
        return result("developer_holdings", "PASS", f"developer holdings {pct}% < {limit}%{note}")
    if pct < 2 * limit:
        return result("developer_holdings", "WARNING", f"developer holdings {pct}% >= {limit}%{note}")
    return result("developer_holdings", "FAIL", f"developer holdings {pct}% >= {2*limit}%{note}")
