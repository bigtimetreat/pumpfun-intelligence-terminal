"""Strategy B — Graduation Dip Trader (Part 10). EXPERIMENTAL rules from
config/strategies.yaml: pool age >= 10 min; >= 99% locked/burned liquidity
where verifiable (UNKNOWN liquidity security -> NO entry); dev < 5%;
top-10 < 25%; largest bundle group < 5 wallets; insider < 15%; dip ~15%
from the 10-minute high (a decline > 35% is not an ordinary dip); 5-minute
unique sell/buy ratio <= 1.5; and evidence that selling pressure is
stabilising — a falling price alone is never an entry.
Feature units: percentages are percentage points (e.g. 12.0 = 12%).
"""
from __future__ import annotations

from .base_strategy import BUY, REJECT, WAIT, BaseStrategy

MIN_POOL_AGE_MIN = 10.0
MIN_LOCKED_OR_BURNED_PCT = 99.0
MAX_DEV_PCT = 5.0
MAX_TOP10_PCT = 25.0
MAX_BUNDLE_GROUP = 5
MAX_INSIDER_PCT = 15.0
DIP_TARGET_PCT = 15.0
DIP_MIN_PCT = 10.0        # "approximately 15%": acceptance band 10-35
MAX_DIP_PCT = 35.0
MAX_SELL_BUY_RATIO = 1.5


class GraduationDip(BaseStrategy):
    strategy_id = "graduation_dip"

    def evaluate(self, ctx, session=None):
        # Phase 4: without its required data (liquidity lock/burn has
        # never been observed; the per-trade series do not exist) this
        # strategy must say so instead of churning per-token REJECTs
        # against an empty world.
        missing = self._unavailable_missing(ctx)
        if missing is not None:
            return self._data_unavailable(ctx, session, missing)
        f = ctx.view()

        def done(decision, reason, confidence=0.0):
            return self._finish(ctx, session, self._decide(ctx, decision, reason, confidence))

        audit = ctx.audit or {}
        if audit.get("overall_classification") in ("REJECTED", "HIGH_RISK"):
            return done(REJECT, f"token audit classification {audit['overall_classification']}")

        # Liquidity security must be VERIFIED — unknown means no entry.
        locked = f.get("liquidity_locked_pct")
        burned = f.get("liquidity_burned_pct")
        if locked is None and burned is None:
            return done(REJECT, "liquidity security UNKNOWN: locked/burned share unverifiable — no entry")
        if (locked or 0.0) + (burned or 0.0) < MIN_LOCKED_OR_BURNED_PCT:
            return done(REJECT, f"locked+burned {(locked or 0.0) + (burned or 0.0):.1f}% < "
                                f"{MIN_LOCKED_OR_BURNED_PCT}% (EXPERIMENTAL)")

        pool_age = f.get("pool_age_minutes")
        if pool_age is None:
            return done(WAIT, "pool age unknown")
        if pool_age < MIN_POOL_AGE_MIN:
            return done(WAIT, f"pool age {pool_age:.1f} min < {MIN_POOL_AGE_MIN} min minimum")

        dev = f.get("developer_holdings_pct")
        if dev is not None and dev >= MAX_DEV_PCT:
            return done(REJECT, f"developer holdings {dev:.1f}% >= {MAX_DEV_PCT}% (EXPERIMENTAL)")
        top10 = f.get("top10_concentration_pct")
        if top10 is not None and top10 >= MAX_TOP10_PCT:
            return done(REJECT, f"top-10 concentration {top10:.1f}% >= {MAX_TOP10_PCT}% (EXPERIMENTAL)")
        bundle_group = f.get("largest_bundle_group_size")
        if bundle_group is not None and bundle_group >= MAX_BUNDLE_GROUP:
            return done(REJECT, f"largest bundle group {bundle_group} >= {MAX_BUNDLE_GROUP} wallets (EXPERIMENTAL)")
        insider = f.get("insider_concentration_pct")
        if insider is not None and insider >= MAX_INSIDER_PCT:
            return done(REJECT, f"insider concentration {insider:.1f}% >= {MAX_INSIDER_PCT}% (EXPERIMENTAL)")

        high = f.get("high_10m_price")
        price = f.get("current_price")
        if high is None or price is None or high <= 0:
            return done(WAIT, "no 10-minute high / current price to measure a dip against")
        dip_pct = (1.0 - price / high) * 100.0
        if dip_pct > MAX_DIP_PCT:
            return done(REJECT, f"decline {dip_pct:.1f}% > {MAX_DIP_PCT}% — not an ordinary dip (EXPERIMENTAL)")
        if dip_pct < DIP_MIN_PCT:
            return done(WAIT, f"dip only {dip_pct:.1f}% from 10-min high; waiting for ~{DIP_TARGET_PCT}%")

        ratio = f.get("unique_sell_buy_ratio_5m")
        if ratio is not None and ratio > MAX_SELL_BUY_RATIO:
            return done(WAIT, f"5-min unique sell/buy ratio {ratio:.2f} > {MAX_SELL_BUY_RATIO} (EXPERIMENTAL)")
        if not f.get("sell_pressure_stabilising"):
            return done(WAIT, "no evidence of stabilising sell pressure yet — a dip alone is not an entry")
        return done(BUY, f"graduation dip {dip_pct:.1f}% from 10-min high with verified liquidity, "
                         f"clean concentration and stabilising sell pressure (EXPERIMENTAL rules)",
                    confidence=0.6)
