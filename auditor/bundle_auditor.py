"""Layer 7 — bundled-wallet and insider concentration."""
from backend.database.schema import BundleObservation
from .common import EXPERIMENTAL_THRESHOLDS, latest, result

def check(session, mint, thresholds=None, as_of=None):
    th = {**EXPERIMENTAL_THRESHOLDS, **(thresholds or {})}
    obs = latest(session, BundleObservation, mint, "observed_at", as_of)
    if obs is None:
        return result("bundle_insider", "UNKNOWN", "no bundle observation stored")
    count, conc = obs.bundle_wallet_count, obs.estimated_bundle_concentration
    if count is None and conc is None:
        return result("bundle_insider", "UNKNOWN", "bundle observation has no count/concentration")
    limit_n, limit_c = th["max_bundle_group_size"], th["max_insider_concentration_pct"] / 100.0
    detail = f"bundle wallet count {count} (limit <{limit_n}); estimated concentration {conc} (limit <{limit_c})"
    if (count is not None and count >= 2 * limit_n) or (conc is not None and conc >= 2 * limit_c):
        return result("bundle_insider", "FAIL", detail)
    if (count is not None and count >= limit_n) or (conc is not None and conc >= limit_c):
        return result("bundle_insider", "WARNING", detail)
    return result("bundle_insider", "PASS", detail)
