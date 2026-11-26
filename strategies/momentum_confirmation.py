"""Strategy C — Momentum Confirmation (Part 10).

Waits for genuine buying activity: increasing unique buyers, improving
buy/sell imbalance, sustained transaction activity, price stability and
declining insider selling. Raw volume alone is explicitly NOT sufficient —
volume growth without unique-buyer growth is treated as possible wash
activity and never produces a BUY (buyer-diversity condition).
All thresholds EXPERIMENTAL.
Series features are oldest -> newest lists frozen at decision time.
"""
from __future__ import annotations

from .base_strategy import BUY, REJECT, WAIT, BaseStrategy

MIN_UNIQUE_BUYERS = 40
MAX_PRICE_SWING_PCT = 30.0


def _increasing(series, min_points=2):
    return bool(series) and len(series) >= min_points and all(
        b >= a for a, b in zip(series, series[1:])) and series[-1] > series[0]


class MomentumConfirmation(BaseStrategy):
    strategy_id = "momentum_confirmation"

    def evaluate(self, ctx, session=None):
        # Phase 4: the gating input (unique-buyer series) cannot be
        # built from stored data — no per-trade stream exists. Report
        # DATA SOURCE UNAVAILABLE instead of WAIT/REJECT churn that
        # pretends buyer activity was measured.
        missing = self._unavailable_missing(ctx)
        if missing is not None:
            return self._data_unavailable(ctx, session, missing)
        f = ctx.view()

        def done(decision, reason, confidence=0.0):
            return self._finish(ctx, session, self._decide(ctx, decision, reason, confidence))

        audit = ctx.audit or {}
        if audit.get("overall_classification") in ("REJECTED", "HIGH_RISK"):
            return done(REJECT, f"token audit classification {audit['overall_classification']}")

        buyers_series = f.get("unique_buyers_series")
        volume_series = f.get("volume_series")
        # Buyer-diversity condition: volume up + buyers flat/down = no entry.
        if volume_series and len(volume_series) >= 2 and volume_series[-1] > volume_series[0]:
            if not _increasing(buyers_series):
                return done(REJECT, "volume growing without unique-buyer growth — "
                                    "raw volume is not proof of organic demand")
        if not _increasing(buyers_series):
            return done(WAIT, "unique buyers not increasing yet")
        if (buyers_series[-1] or 0) < MIN_UNIQUE_BUYERS:
            return done(WAIT, f"unique buyers {buyers_series[-1]} < {MIN_UNIQUE_BUYERS} (EXPERIMENTAL)")

        imbalance = f.get("buy_sell_imbalance_series")
        if not imbalance or len(imbalance) < 2 or imbalance[-1] <= imbalance[0] or imbalance[-1] <= 0:
            return done(WAIT, "buy/sell imbalance not improving / not positive")
        activity = f.get("tx_count_series")
        if not activity or len(activity) < 2 or activity[-1] < activity[0] * 0.8:
            return done(WAIT, "transaction activity not sustained")
        swing = f.get("price_swing_pct")
        if swing is not None and swing > MAX_PRICE_SWING_PCT:
            return done(WAIT, f"price unstable: swing {swing:.1f}% > {MAX_PRICE_SWING_PCT}% (EXPERIMENTAL)")
        insider_trend = f.get("insider_selling_trend")
        if insider_trend is not None and insider_trend != "declining":
            return done(WAIT, f"insider selling trend is '{insider_trend}', not declining")
        return done(BUY, "momentum confirmed: unique buyers increasing, imbalance improving, "
                         "activity sustained, price stable, insider selling declining (EXPERIMENTAL)",
                    confidence=0.65)
