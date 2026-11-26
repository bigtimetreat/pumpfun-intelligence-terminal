"""Strategy D — Hybrid Adaptive Sniper (Part 10).

Combines deployer intelligence + transaction structure + timing to choose
one of: enter immediately / wait slots / wait for confirmation / reject.
Point-in-time only: every input passes through the FeatureView
availability guard, so a feature timestamped after the decision time is
invisible to this strategy. All thresholds EXPERIMENTAL.
"""
from __future__ import annotations

from .base_strategy import BUY, REJECT, WAIT, BaseStrategy

STRONG_REPUTATION = 70.0
WEAK_REPUTATION = 35.0
MAX_INSIDER_PCT = 15.0
MAX_TOP10_PCT = 30.0


class HybridAdaptive(BaseStrategy):
    strategy_id = "hybrid_adaptive"

    def evaluate(self, ctx, session=None):
        f = ctx.view()

        def done(decision, reason, confidence=0.0, mode=""):
            d = self._decide(ctx, decision, reason, confidence, mode=mode)
            return self._finish(ctx, session, d)

        # Hard rejects from structure / authority facts available right now.
        for authority in ("mint_authority", "freeze_authority"):
            status = f.get(authority)
            if status is not None and str(status).lower() not in ("revoked", "none", "null"):
                return done(REJECT, f"{authority} not revoked: {status}", mode="reject")
        audit = ctx.audit or {}
        if audit.get("overall_classification") == "REJECTED":
            return done(REJECT, "token audit classification REJECTED", mode="reject")
        insider = f.get("insider_concentration_pct")
        if insider is not None and insider >= MAX_INSIDER_PCT:
            return done(REJECT, f"insider concentration {insider:.1f}% >= {MAX_INSIDER_PCT}% (EXPERIMENTAL)",
                        mode="reject")
        top10 = f.get("top10_concentration_pct")
        if top10 is not None and top10 >= MAX_TOP10_PCT:
            return done(REJECT, f"top-10 concentration {top10:.1f}% >= {MAX_TOP10_PCT}% (EXPERIMENTAL)",
                        mode="reject")

        reputation = f.get("deployer_reputation_score")
        dev_buy_pct = f.get("dev_buy_pct")
        buyers = f.get("unique_buyers")
        imbalance = f.get("buy_sell_imbalance")

        strong_creator = reputation is not None and reputation >= STRONG_REPUTATION
        clean_structure = dev_buy_pct is None or dev_buy_pct <= 10.0
        confirmed = (buyers is not None and buyers >= 40
                     and imbalance is not None and imbalance > 0)

        if strong_creator and clean_structure and not confirmed:
            return done(BUY, "strong deployer + clean launch structure: enter immediately "
                             "before confirmation premium (EXPERIMENTAL)", 0.6,
                        mode="enter_immediately")
        if confirmed and reputation is not None and reputation >= WEAK_REPUTATION:
            return done(BUY, "confirmation present and deployer acceptable: enter on confirmation "
                             "(EXPERIMENTAL)", 0.65, mode="wait_confirmation")
        if reputation is not None and reputation < WEAK_REPUTATION and not confirmed:
            return done(WAIT, "weak deployer and no confirmation: wait a few slots and re-evaluate "
                              "(EXPERIMENTAL)", 0.3, mode="wait_slots")
        if reputation is None:
            return done(WAIT, "no deployer intelligence available yet: wait for confirmation "
                              "(EXPERIMENTAL)", 0.25, mode="wait_confirmation")
        return done(WAIT, "mixed signals: wait for confirmation (EXPERIMENTAL)", 0.35,
                    mode="wait_confirmation")
