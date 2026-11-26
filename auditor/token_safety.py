"""Layer combiner — overall token safety classification (spec Part 8).

Runs the seven independent check modules (liquidity covers layers 5+6)
and combines them into one of:
SAFE_FOR_RESEARCH / WARNING / HIGH_RISK / REJECTED / INSUFFICIENT_DATA

Combination rules (documented, deterministic):
* FAIL on mint authority, freeze authority or developer holdings
  -> REJECTED.
* Any other FAIL -> HIGH_RISK.
* No FAIL, but >= 2 UNKNOWN checks -> INSUFFICIENT_DATA (missing data is
  never allowed to look like a pass).
* Any WARNING, or exactly one UNKNOWN -> WARNING.
* All PASS -> SAFE_FOR_RESEARCH.
These are software research classifications, not guarantees of safety.
Thresholds are the EXPERIMENTAL settings in auditor/common.py.
Writes one audit_results row per check, each carrying the overall
classification.
"""
from __future__ import annotations

from backend.database.schema import AuditResult
from . import (bundle_auditor, delegation_auditor, developer_holdings,
               freeze_authority, holder_concentration, liquidity_auditor,
               mint_authority)

CHECKS = [mint_authority.check, freeze_authority.check, developer_holdings.check,
          holder_concentration.check, liquidity_auditor.check, bundle_auditor.check,
          delegation_auditor.check]
CRITICAL_CHECKS = {"mint_authority", "freeze_authority", "developer_holdings"}


def classify(check_results):
    statuses = {r["check_name"]: r["status"] for r in check_results}
    fails = [n for n, s in statuses.items() if s == "FAIL"]
    if any(n in CRITICAL_CHECKS for n in fails):
        return "REJECTED"
    if fails:
        return "HIGH_RISK"
    unknowns = sum(1 for s in statuses.values() if s == "UNKNOWN")
    if unknowns >= 2:
        return "INSUFFICIENT_DATA"
    if unknowns == 1 or any(s == "WARNING" for s in statuses.values()):
        return "WARNING"
    return "SAFE_FOR_RESEARCH"


def audit_token(session, mint, thresholds=None, as_of=None, commit=True):
    """Run all checks for ``mint``, persist audit_results, return summary."""
    results = [check(session, mint, thresholds=thresholds, as_of=as_of) for check in CHECKS]
    overall = classify(results)
    from datetime import datetime, timezone

    from intelligence.common import naive
    audited = naive(as_of) or datetime.now(timezone.utc)
    for r in results:
        session.add(AuditResult(mint=mint, check_name=r["check_name"], status=r["status"],
                                overall_classification=overall, evidence=r["evidence"],
                                audited_at=audited))
    if commit:
        session.commit()
    return {"mint": mint, "overall_classification": overall, "checks": results}
