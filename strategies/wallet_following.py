"""Strategy E — Wallet Following (Part 10). SIMULATED ONLY.

Follows wallets ranked by RISK-ADJUSTED history — profit factor, maximum
drawdown, trade count and unsellable-position rate — never by recent PnL
alone. Inputs come from wallet/intelligence data supplied in
``ctx.extra``:
* ``followed_wallet_activity``: {"wallet", "side", "mint"} — a trade by a
  candidate wallet in this mint.
* ``wallet_stats``: {wallet: {"profit_factor", "max_drawdown_pct",
  "trade_count", "unsellable_rate", "win_rate", "realized_pnl_sol"}}
If no wallet clears the evidence bar, the strategy makes no trade and
says why. All thresholds EXPERIMENTAL.
"""
from __future__ import annotations

from .base_strategy import BUY, EXIT, REJECT, WAIT, BaseStrategy

MIN_TRADE_COUNT = 30
MIN_PROFIT_FACTOR = 1.3
MAX_DRAWDOWN_PCT = 40.0
MAX_UNSELLABLE_RATE = 0.20


def risk_adjusted_score(stats: dict) -> float:
    """Profit factor discounted by drawdown and unsellable rate."""
    pf = stats.get("profit_factor") or 0.0
    dd = (stats.get("max_drawdown_pct") or 0.0) / 100.0
    unsell = stats.get("unsellable_rate") or 0.0
    return pf * max(0.0, 1.0 - dd) * max(0.0, 1.0 - unsell)


def clears_evidence_bar(stats: dict) -> tuple[bool, str]:
    if (stats.get("trade_count") or 0) < MIN_TRADE_COUNT:
        return False, f"trade count {stats.get('trade_count')} < {MIN_TRADE_COUNT}"
    if (stats.get("profit_factor") or 0.0) < MIN_PROFIT_FACTOR:
        return False, f"profit factor {stats.get('profit_factor')} < {MIN_PROFIT_FACTOR}"
    if (stats.get("max_drawdown_pct") or 0.0) > MAX_DRAWDOWN_PCT:
        return False, f"max drawdown {stats.get('max_drawdown_pct')}% > {MAX_DRAWDOWN_PCT}%"
    if (stats.get("unsellable_rate") or 0.0) > MAX_UNSELLABLE_RATE:
        return False, f"unsellable rate {stats.get('unsellable_rate')} > {MAX_UNSELLABLE_RATE}"
    return True, "clears risk-adjusted evidence bar"


def rank_wallets(wallet_stats: dict) -> list[tuple[str, float]]:
    return sorted(((w, risk_adjusted_score(s)) for w, s in (wallet_stats or {}).items()),
                  key=lambda x: x[1], reverse=True)


class WalletFollowing(BaseStrategy):
    strategy_id = "wallet_following"

    def evaluate(self, ctx, session=None):
        def done(decision, reason, confidence=0.0, **meta):
            return self._finish(ctx, session,
                                self._decide(ctx, decision, reason, confidence, **meta))

        # Phase 4: no per-trade activity stream and no wallet-stats
        # producer exist (Phase 3 verdict) — report DATA SOURCE
        # UNAVAILABLE instead of "no activity for this mint" WAITs that
        # imply a real feed was checked.
        missing = self._unavailable_missing(ctx)
        if missing is not None:
            return self._data_unavailable(ctx, session, missing)
        activity = ctx.extra.get("followed_wallet_activity")
        stats_map = ctx.extra.get("wallet_stats") or {}
        if not activity:
            return done(WAIT, "no followed-wallet activity for this mint")
        wallet = activity.get("wallet")
        stats = stats_map.get(wallet)
        if stats is None:
            return done(WAIT, f"wallet {wallet} has no recorded risk-adjusted history — "
                              "no wallet clears the evidence bar (no stats)")
        ok, why = clears_evidence_bar(stats)
        if not ok:
            return done(REJECT, f"wallet {wallet} does not clear the evidence bar: {why} "
                                f"(EXPERIMENTAL) — recent PnL alone is never sufficient")
        score = risk_adjusted_score(stats)
        side = str(activity.get("side", "")).upper()
        if side == "SELL":
            return done(EXIT, f"followed wallet {wallet} (risk-adjusted score {score:.2f}) sold; "
                              f"mirror the exit (simulated)", 0.6, wallet=wallet)
        if side == "BUY":
            return done(BUY, f"followed wallet {wallet} bought; risk-adjusted score {score:.2f} "
                             f"(PF {stats.get('profit_factor')}, DD {stats.get('max_drawdown_pct')}%, "
                             f"{stats.get('trade_count')} trades, unsellable {stats.get('unsellable_rate')}) "
                             f"— simulated follow", 0.55, wallet=wallet)
        return done(WAIT, f"unrecognised wallet activity side {side!r}")
