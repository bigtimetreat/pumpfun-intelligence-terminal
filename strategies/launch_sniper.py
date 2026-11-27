"""Strategy A — Ultra-Early Launch Sniper, as a TIMING EXPERIMENT (Part 10).

Parameterised horizons [200, 400, 600, 900, 1200, 2000, 3000] ms. At these
horizons almost nothing protective is knowable yet (research report §C-2):
the ONLY legitimate inputs are slot-0-knowable facts — authority status,
dev-buy size, precomputed creator history, initial allocation, launch
transaction structure. Holder / volume / buyer-diversity features are
FORBIDDEN inputs here; they are excluded by an explicit per-horizon
whitelist, and the strategy physically never reads a non-whitelisted key
from the features dict (proven by test). Multiple filter variants run side
by side; the variant id is recorded on every decision.
All thresholds EXPERIMENTAL.
"""
from __future__ import annotations

from .base_strategy import BUY, REJECT, WAIT, BaseStrategy

HORIZONS_MS = [200, 400, 600, 900, 1200, 2000, 3000]

# Slot-0-knowable facts only — identical whitelist at every sub-3s horizon.
ALLOWED_FEATURES = {
    "mint_authority", "freeze_authority",
    "dev_buy_sol", "dev_buy_pct", "creator_initial_allocation",
    "deployer_reputation_score", "deployer_risk_score",
    "historical_graduation_rate", "historical_survival_rate",
    "developer_dump_probability", "creator_classification", "creator_sample_size",
    "initial_price_sol", "is_mayhem_mode", "quote_mint",
}
FORBIDDEN_FEATURES = {
    "top10_concentration_pct", "holder_count", "unique_buyers", "volume",
    "buy_sell_imbalance", "buy_count", "sell_count", "price_change",
    "insider_concentration", "bundle_concentration", "market_cap",
}

# EXPERIMENTAL filter variants, runnable side by side.
VARIANTS = {
    "balanced": {"max_dev_buy_pct": 10.0, "min_reputation": 40.0, "allow_unknown_creator": True},
    "strict": {"max_dev_buy_pct": 5.0, "min_reputation": 60.0, "allow_unknown_creator": False},
    "dev_buy_zero": {"max_dev_buy_pct": 0.0, "min_reputation": 0.0, "allow_unknown_creator": True},
}


class LaunchSniper(BaseStrategy):
    strategy_id = "launch_sniper"

    def evaluate(self, ctx, session=None, horizon_ms: int = 900, variant: str = "balanced"):
        if horizon_ms not in HORIZONS_MS:
            raise ValueError(f"horizon {horizon_ms}ms not in experiment grid {HORIZONS_MS}")
        cfg = VARIANTS[variant]
        raw = ctx.features or {}
        # Whitelist enforcement: build a view containing ONLY allowed keys.
        view = {k: raw.get(k) for k in ALLOWED_FEATURES if k in raw}
        avail = {k: v for k, v in (ctx.feature_available_at or {}).items() if k in ALLOWED_FEATURES}
        from .base_strategy import FeatureView
        f = FeatureView(view, avail, ctx.decision_time)

        def done(decision, reason, confidence=0.0):
            d = self._decide(ctx, decision, reason, confidence, variant=variant,
                             horizon_ms=horizon_ms)
            return self._finish(ctx, session, d)

        if f.get("is_mayhem_mode"):
            return done(REJECT, "mayhem-mode coin excluded from the sniper sample (EXPERIMENTAL)")
        for authority in ("mint_authority", "freeze_authority"):
            status = f.get(authority)
            if status is not None and str(status).lower() not in ("revoked", "none", "null"):
                return done(REJECT, f"{authority} not revoked: {status} — severe authority risk")
        classification = f.get("creator_classification")
        # Phase 4 fix (F-14): classify_creator() returns
        # "repeatedly-suspicious" for the suspicious category — the old
        # comparison against "suspicious" could never match, so this
        # safety REJECT was dead code.
        if classification == "repeatedly-suspicious":
            return done(REJECT, "creator classified repeatedly-suspicious from precomputed history")
        dev_buy_pct = f.get("dev_buy_pct")
        if dev_buy_pct is not None and dev_buy_pct > cfg["max_dev_buy_pct"]:
            return done(REJECT, f"dev buy {dev_buy_pct:.1f}% of supply exceeds variant max "
                                f"{cfg['max_dev_buy_pct']}% (EXPERIMENTAL)")
        allocation = f.get("creator_initial_allocation")
        if allocation is not None and allocation > cfg["max_dev_buy_pct"]:
            return done(REJECT, f"creator initial allocation {allocation:.1f}% too large (EXPERIMENTAL)")
        reputation = f.get("deployer_reputation_score")
        sample = f.get("creator_sample_size") or 0
        if reputation is None or sample == 0:
            if not cfg["allow_unknown_creator"]:
                return done(REJECT, "unknown creator: variant requires precomputed creator history")
            return done(WAIT, "no precomputed creator history at this horizon; "
                              "slot-0 facts alone do not clear the variant bar", 0.3)
        if reputation < cfg["min_reputation"]:
            return done(REJECT, f"creator reputation {reputation:.0f} below variant min "
                                f"{cfg['min_reputation']} (EXPERIMENTAL)")
        return done(BUY, f"slot-0 facts clear variant '{variant}' at {horizon_ms}ms horizon: "
                         f"authorities ok, dev buy {dev_buy_pct}%, creator reputation {reputation:.0f}",
                    confidence=min(0.5 + reputation / 200.0, 0.9))
