"""Point-in-time feature engine — spec Part 9.

Builds a feature vector for a mint at a given time from STORED DATA ONLY.
Every feature records the timestamp at which its underlying data became
available (``feature_available_at`` per feature); snapshots/features dated
after ``as_of`` are never used (no future data). Writes feature_snapshots.
"""
from __future__ import annotations

import json

from backend.database.schema import (
    AuthoritySnapshot, BundleObservation, FeatureSnapshot, HolderSnapshot,
    LiquiditySnapshot, MarketObservation, Token, TokenEvent,
)
from intelligence.common import naive, parse_payload
from intelligence.deployer_analyzer import metrics_as_of

MODEL_VERSION = "phase6-features-v1"


def _latest(session, model, mint, time_attr, as_of_n):
    rows = session.query(model).filter(model.mint == mint).all()
    rows = [r for r in rows if naive(getattr(r, time_attr)) is None
            or as_of_n is None or naive(getattr(r, time_attr)) <= as_of_n]
    if not rows:
        return None
    return max(rows, key=lambda r: (naive(getattr(r, time_attr)) is not None,
                                    naive(getattr(r, time_attr)), r.id))


def build_features(session, mint, as_of=None, commit=True):
    """Return (features dict, availability dict); persist a FeatureSnapshot."""
    as_of_n = naive(as_of)
    features, available = {}, {}
    token = session.query(Token).filter(Token.mint == mint).first()
    features["mint"] = mint
    features["creator_wallet"] = token.creator_wallet if token else None

    if token and token.creator_wallet:
        m = metrics_as_of(session, token.creator_wallet, as_of=as_of)
        features["deployer_reputation_score"] = m.deployer_reputation_score
        features["deployer_risk_score"] = m.deployer_risk_score
        features["historical_graduation_rate"] = m.graduation_rate
        features["developer_dump_probability"] = m.developer_dump_probability
        features["creator_sample_size"] = m.sample_size
        features["creator_classification"] = m.classification
        # Phase 6: the analyzer already computed these as-of, but they
        # were never surfaced (Phase 5 factor census: survival rate and
        # launch frequency existed in deployer_metrics yet were absent
        # from decision features). Additive keys only — no consumer's
        # existing reads change.
        features["historical_survival_rate"] = m.survival_rate
        features["deployer_launches_24h"] = m.launches_24h
        features["deployer_launches_7d"] = m.launches_7d
        available["deployer_reputation_score"] = str(as_of_n) if as_of_n else "stored-latest"
        available["historical_survival_rate"] = str(as_of_n) if as_of_n else "stored-latest"

    auth = _latest(session, AuthoritySnapshot, mint, "snapshot_at", as_of_n)
    features["mint_authority"] = auth.mint_authority if auth else None
    features["freeze_authority"] = auth.freeze_authority if auth else None
    if auth:
        available["mint_authority"] = str(naive(auth.snapshot_at))

    holder = _latest(session, HolderSnapshot, mint, "snapshot_at", as_of_n)
    features["top10_concentration_pct"] = holder.top10_concentration_pct if holder else None
    features["developer_holdings_pct"] = holder.developer_holdings_pct if holder else None
    features["holder_count"] = holder.holder_count if holder else None
    if holder:
        available["top10_concentration_pct"] = str(naive(holder.snapshot_at))

    bundle = _latest(session, BundleObservation, mint, "observed_at", as_of_n)
    features["bundle_wallet_count"] = bundle.bundle_wallet_count if bundle else None
    # Phase 4 integration fix (F-11): graduation_dip reads
    # "largest_bundle_group_size". The bundle detector observes exactly
    # ONE grouping per mint (all stored events in the creation + adjacent
    # slot window — see intelligence/bundle_detector.py), so the group's
    # non-creator wallet count IS the size of the largest observed group.
    features["largest_bundle_group_size"] = bundle.bundle_wallet_count if bundle else None
    features["bundle_concentration"] = bundle.estimated_bundle_concentration if bundle else None
    features["insider_concentration"] = bundle.estimated_bundle_concentration if bundle else None
    features["fresh_wallet_percentage"] = bundle.fresh_wallet_percentage if bundle else None
    features["creator_initial_allocation"] = bundle.creator_initial_allocation if bundle else None
    if bundle:
        available["bundle_concentration"] = str(naive(bundle.observed_at))

    liq = _latest(session, LiquiditySnapshot, mint, "snapshot_at", as_of_n)
    features["liquidity_sol"] = liq.liquidity_sol if liq else None
    features["liquidity_locked_pct"] = liq.locked_pct if liq else None
    features["liquidity_burned_pct"] = liq.burned_pct if liq else None
    features["pool_age_minutes"] = liq.pool_age_minutes if liq else None
    if liq:
        available["liquidity_sol"] = str(naive(liq.snapshot_at))

    events = session.query(TokenEvent).filter(TokenEvent.mint == mint).all()
    buyers, buys, sells = set(), 0, 0
    for e in events:
        et = naive(e.event_time) or naive(e.observed_at)
        if as_of_n is not None and et is not None and et > as_of_n:
            continue
        payload = parse_payload(e.raw_payload)
        # Slot-0 dev-buy facts from the create payload itself (PumpPortal
        # creates carry initialBuy = tokens the creator bought at launch
        # and solAmount = real SOL deposited by that buy). Without this
        # mapping dev_buy_* stayed None and decision reasons printed
        # "dev buy None%".
        if (e.event_type or "").upper() == "CREATE":
            ib = payload.get("initialBuy")
            if isinstance(ib, (int, float)) and ib >= 0:
                features["dev_buy_pct"] = round(float(ib) / 1_000_000_000.0 * 100.0, 4)
                available["dev_buy_pct"] = "create_payload"
            sa = payload.get("solAmount")
            if isinstance(sa, (int, float)) and sa >= 0:
                features["dev_buy_sol"] = float(sa)
                available["dev_buy_sol"] = "create_payload"
        wallet = payload.get("wallet") or payload.get("buyer")
        side = payload.get("side") or (e.event_type or "").upper()
        if side in ("buy", "BUY"):
            buys += 1
            if wallet:
                buyers.add(wallet)
        elif side in ("sell", "SELL"):
            sells += 1
    features["unique_buyers"] = len(buyers)
    features["buy_sell_imbalance"] = (round((buys - sells) / (buys + sells), 4)
                                      if (buys + sells) else None)
    available["unique_buyers"] = str(as_of_n) if as_of_n else "stored-latest"

    markets = (session.query(MarketObservation).filter(MarketObservation.mint == mint)
               .order_by(MarketObservation.observed_at).all())
    markets = [r for r in markets if as_of_n is None or naive(r.observed_at) is None
               or naive(r.observed_at) <= as_of_n]
    features["market_cap"] = markets[-1].market_cap if markets else None
    features["price_change"] = (round(markets[-1].mark_price / markets[0].mark_price - 1.0, 4)
                                if len(markets) >= 2 and markets[0].mark_price else None)
    if markets:
        available["market_cap"] = str(naive(markets[-1].observed_at))

    if commit:
        session.add(FeatureSnapshot(
            mint=mint, features_json=json.dumps({"features": features, "feature_available_at": available}),
            feature_available_at=as_of_n, model_version=MODEL_VERSION))
        session.commit()
    return {"features": features, "feature_available_at": available, "model_version": MODEL_VERSION}
