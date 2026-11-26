"""Dashboard read API — Phase 8 (spec Part 17).

READ-ONLY endpoints backing the twelve dashboard pages. Every payload is
labelled paper-only / simulated: all P&L figures here are SIMULATED paper
results, never real profits. Every endpoint is empty-safe: on a fresh
database it returns empty arrays / zeros, never a 500.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.core.config import PAPER_ONLY, load_strategies
from backend.database import session as db_session
from backend.database.schema import (
    AuditResult, BacktestResult, BacktestRun, BundleObservation, Creator,
    DeployerMetric, ExperimentConfig, FeatureSnapshot, MarketObservation,
    MarketStateSnapshot, PaperFill, PaperOrder, PaperPosition, PaperTrade,
    ProviderHealth, StrategyDecision, SystemHealth, Token, TokenEvent,
    TradeJournal, Wallet, WalletRelationship,
)
from execution import bonding_curve_simulator as _curve
from execution import pumpswap_simulator as _pumpswap

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

HEARTBEAT_STALE_SECONDS = 180

# The eight auditor layers (spec Part 17 page 5). The liquidity module
# covers layers 5+6, so ``liquidity_lock_burn`` may have no separate stored
# row; it is then reported UNKNOWN with that explanation, never as a pass.
EXPECTED_CHECKS = [
    "mint_authority", "freeze_authority", "developer_holdings",
    "holder_concentration", "liquidity", "liquidity_lock_burn",
    "bundle_insider", "delegation",
]

TIMING_HORIZONS_MS = [200, 400, 600, 900, 1200, 2000, 3000]


def _iso(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _now():
    return datetime.now(timezone.utc)


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _safe(fn, default):
    try:
        return fn()
    except Exception:
        return default


def _latest(db, model, **filters):
    q = db.query(model)
    for k, v in filters.items():
        q = q.filter(getattr(model, k) == v)
    return q.order_by(model.id.desc()).first()


def _provider_last_success(db) -> dict:
    """Most recent success timestamp per provider across ALL health rows.

    A provider's latest row may be an outage row (whose last_success_at is
    NULL by construction); reading only that row falsely reports "last
    success: never" for a provider that succeeded minutes earlier.
    """
    out: dict = {}
    rows = (db.query(ProviderHealth.provider, ProviderHealth.last_success_at)
            .filter(ProviderHealth.last_success_at.isnot(None)).all())
    for provider, ts in rows:
        ts = _aware(ts)
        if ts is not None and (provider not in out or ts > out[provider]):
            out[provider] = ts
    return out


# A provider that has produced no health event at all within this window
# is reported as outage ("no recent confirmation") even if its most
# recent event was a success — a silent provider is not a healthy one.
PROVIDER_STALE_SECONDS = 900


def provider_statuses(db, now=None) -> list:
    """THE single source of truth for provider status (round-2 fix).

    Command Center and System Operations previously read provider health
    independently — two queries moments apart, while the runner writes
    health rows continuously — so the two pages could disagree about the
    same provider in the same snapshot. Both endpoints now render THIS
    function's output, and the snapshot builder computes it once and
    injects the identical list into both sections.

    Definition (plain): a provider's status comes from its MOST RECENT
    health event (success or failure, by row id). A success event means
    "ok" — unless the most recent success is older than
    PROVIDER_STALE_SECONDS, in which case the provider is "outage"
    (no recent confirmation). A failure event means "outage".
    ``last_success_at`` is always the most recent success across all
    rows, so a transient outage never reads as "never succeeded".
    """
    now = now or _now()
    last_success = _provider_last_success(db)
    names = [n for (n,) in db.query(ProviderHealth.provider).distinct().all()]
    out = []
    for name in names:
        latest = _latest(db, ProviderHealth, provider=name)
        if latest is None:
            continue
        ls = last_success.get(name)
        detail = latest.detail
        if latest.status == "ok" or latest.last_success_at is not None:
            fresh = (ls is not None
                     and (now - ls).total_seconds() <= PROVIDER_STALE_SECONDS)
            status = "ok" if fresh else "outage"
            if not fresh and detail:
                detail = (f"{detail} [stale: no success within "
                          f"{PROVIDER_STALE_SECONDS // 60} min — treated as outage]")
        else:
            status = "outage"
        out.append({"provider": name, "status": status,
                    "last_success_at": _iso(ls), "detail": detail})
    return out


def _price_position(db, position):
    """Price an open paper position from the runner's published state.

    Uses the same simulator math as the paper executor's valuation():
    current price = estimated exit price per token for the FULL position
    (price impact included), liquidation value = simulated SOL out, with
    unsellable positions valued at 0 (headline accounting, spec Part 12).
    Returns (current_price, liquidation_sol, unrealized_sol, note).
    """
    snap = _latest(db, MarketStateSnapshot, mint=position.mint)
    qty = position.quantity or 0.0
    if snap is None or qty <= 0:
        return None, None, None, (
            "No reconstructed market state published yet for this token — "
            "valuation appears once the runner processes it.")
    try:
        if snap.venue == "pumpswap":
            state = _pumpswap.PoolState(
                sol_reserve=snap.sol_reserve or 0.0,
                token_reserve=snap.token_reserve or 0.0, canonical=True)
            exit_sol = _pumpswap.sol_out_for_tokens(state, qty)
        else:
            state = _curve.CurveState(
                virtual_sol=snap.virtual_sol or 0.0,
                virtual_tokens=snap.virtual_tokens or 0.0,
                real_tokens_remaining=snap.real_tokens_remaining or 0.0)
            exit_sol = _curve.sol_out_for_tokens(state, qty)
    except Exception:
        return None, None, None, (
            "Reconstructed state could not price this position (state "
            "incomplete) — reported as unpriced rather than estimated.")
    exit_price = exit_sol / qty
    unsellable = exit_sol <= 1e-6  # executor's DUST_SOL threshold
    headline = 0.0 if unsellable else exit_sol
    unreal = None
    if position.entry_price is not None:
        unreal = round(headline - position.entry_price * qty, 6)
    note = ("Position is currently UNSELLABLE in simulation (no exit "
            "liquidity) — valued at 0." if unsellable else
            f"Priced from reconstructed {snap.venue} state exported "
            f"{_iso(snap.exported_at)} (SIMULATED).")
    return exit_price, round(headline, 6), unreal, note


def _strategy_ids():
    cfg = load_strategies()
    return cfg, [s.get("id") for s in cfg.get("strategies", []) if s.get("id")]


def _closed_trades(db, strategy=None):
    q = db.query(PaperTrade).filter(PaperTrade.status == "CLOSED")
    if strategy:
        q = q.filter(PaperTrade.strategy == strategy)
    return q.all()


def _pnl_stats(trades):
    pnls = [t.net_pnl_sol or 0.0 for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    # Drawdown from the cumulative simulated equity curve (closed-trade order).
    equity, peak, max_dd = 0.0, 0.0, 0.0
    curve = []
    for t in sorted(trades, key=lambda x: (x.closed_at or x.opened_at or datetime.min.replace(tzinfo=timezone.utc), x.id)):
        equity += t.net_pnl_sol or 0.0
        peak = max(peak, equity)
        max_dd = min(max_dd, equity - peak)
        curve.append({"at": _iso(t.closed_at), "equity_sol": round(equity, 6)})
    return {
        "net_pnl_sol": round(sum(pnls), 6),
        "trade_count": len(trades),
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        # With zero closed trades these ratios do not exist; report None
        # (rendered as "no data") rather than a fabricated 0.0 that reads
        # as a measured 0% win rate / 0 expectancy.
        "win_rate": round(len(wins) / len(trades), 4) if trades else None,
        "expectancy_sol": round(sum(pnls) / len(trades), 6) if trades else None,
        "average_trade_sol": round(sum(pnls) / len(trades), 6) if trades else None,
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss > 0 else None,
        "max_drawdown_sol": round(max_dd, 6),
        "equity_curve": curve,
    }


def _heartbeat(db):
    row = db.query(SystemHealth).order_by(SystemHealth.last_heartbeat.desc()).first()
    hb = _aware(row.last_heartbeat) if row else None
    stale = hb is None or (_now() - hb).total_seconds() > HEARTBEAT_STALE_SECONDS
    return hb, stale


# ---------------------------------------------------------------- page 1
@router.get("/command-center")
def command_center(db: Session = Depends(db_session.get_db)):
    cfg, strat_ids = _strategy_ids()
    bankroll = float(cfg.get("initial_bankroll_sol", 10.0))
    hb, stale = _heartbeat(db)
    closed = _closed_trades(db)
    stats = _pnl_stats(closed)
    now = _now()
    daily = [t for t in closed if _aware(t.closed_at) and _aware(t.closed_at) >= now - timedelta(days=1)]
    weekly = [t for t in closed if _aware(t.closed_at) and _aware(t.closed_at) >= now - timedelta(days=7)]

    balances = []
    for sid in strat_ids:
        s_closed = [t for t in closed if t.strategy == sid]
        s_stats = _pnl_stats(s_closed)
        balances.append({
            "strategy": sid, "simulated": True,
            "starting_balance_sol": bankroll,
            "simulated_balance_sol": round(bankroll + s_stats["net_pnl_sol"], 6),
            "simulated_net_pnl_sol": s_stats["net_pnl_sol"],
            "active_positions": db.query(PaperPosition).filter(
                PaperPosition.strategy == sid, PaperPosition.status == "OPEN").count(),
            "total_trades": db.query(PaperTrade).filter(PaperTrade.strategy == sid).count(),
        })

    providers = provider_statuses(db)
    last_event = db.query(TokenEvent).order_by(TokenEvent.id.desc()).first()

    return {
        "paper_only": PAPER_ONLY, "simulated": True,
        "pnl_label": "SIMULATED paper-trading P&L — not real profits",
        "system_online": not stale,
        "last_heartbeat": _iso(hb),
        "heartbeat_stale": stale,
        "paper_balances": balances,
        "total_simulated_portfolio_value_sol": round(sum(b["simulated_balance_sol"] for b in balances), 6),
        "total_simulated_net_pnl_sol": stats["net_pnl_sol"],
        "daily_simulated_pnl_sol": round(sum(t.net_pnl_sol or 0.0 for t in daily), 6),
        "weekly_simulated_pnl_sol": round(sum(t.net_pnl_sol or 0.0 for t in weekly), 6),
        "active_positions": db.query(PaperPosition).filter(PaperPosition.status == "OPEN").count(),
        "total_trades": db.query(PaperTrade).count(),
        "winning_trades": stats["winning_trades"],
        "losing_trades": stats["losing_trades"],
        "current_drawdown_sol": stats["max_drawdown_sol"],
        "provider_health": providers,
        "last_event": ({"event_type": last_event.event_type, "mint": last_event.mint,
                        "slot": last_event.slot, "observed_at": _iso(last_event.observed_at)}
                       if last_event else None),
    }


def _snapshot_features(row) -> dict:
    """Feature dict from a FeatureSnapshot row ({} when unparsable)."""
    if row is None or not row.features_json:
        return {}
    try:
        payload = json.loads(row.features_json)
    except (ValueError, TypeError):
        return {}
    if isinstance(payload, dict) and isinstance(payload.get("features"), dict):
        return payload["features"]
    return payload if isinstance(payload, dict) else {}


def _dev_buy(db, mint: str):
    """(dev_buy_pct, dev_buy_sol) from the newest feature snapshot that
    recorded them — the create payload's initialBuy mapping, or the
    enrichment collector's create-transaction measurement. (None, None)
    when no snapshot ever recorded a dev buy for this mint."""
    rows = (db.query(FeatureSnapshot)
            .filter(FeatureSnapshot.mint == mint)
            .order_by(FeatureSnapshot.id.desc()).limit(25).all())
    for row in rows:
        feats = _snapshot_features(row)
        if feats.get("dev_buy_pct") is not None:
            return feats.get("dev_buy_pct"), feats.get("dev_buy_sol")
    return None, None


# ---------------------------------------------------------------- page 2
@router.get("/scanner")
def scanner(db: Session = Depends(db_session.get_db), limit: int = 100):
    rows = db.query(Token).order_by(Token.id.desc()).limit(limit).all()
    out = []
    for t in rows:
        dm = _latest(db, DeployerMetric, creator_wallet=t.creator_wallet)
        audit = _latest(db, AuditResult, mint=t.mint)
        bundle = _latest(db, BundleObservation, mint=t.mint)
        # Launch score lives on the snapshot taken at processing time;
        # later feature snapshots for the same mint carry no score, so
        # take the latest snapshot that actually has one.
        feat = (db.query(FeatureSnapshot)
                .filter(FeatureSnapshot.mint == t.mint,
                        FeatureSnapshot.launch_score.isnot(None))
                .order_by(FeatureSnapshot.id.desc()).first())
        mkt = _latest(db, MarketObservation, mint=t.mint)
        state = _latest(db, MarketStateSnapshot, mint=t.mint)
        dev_buy_pct, dev_buy_sol = _dev_buy(db, t.mint)
        interested = db.query(func.count(func.distinct(StrategyDecision.strategy))).filter(
            StrategyDecision.mint == t.mint, StrategyDecision.decision.in_(["BUY", "WAIT"])).scalar() or 0
        out.append({
            "name": t.name, "symbol": t.symbol, "mint": t.mint,
            "creator_wallet": t.creator_wallet,
            "creation_time": _iso(t.block_time or t.detected_at), "slot": t.slot,
            "status": t.status,
            "deployer_score": dm.deployer_reputation_score if dm else None,
            "safety_status": audit.overall_classification if audit else "INSUFFICIENT_DATA",
            "bundle_score": bundle.estimated_bundle_concentration if bundle else None,
            "insider_concentration": bundle.related_wallet_allocation if bundle else None,
            # Explicit availability flag: when no bundle observation has
            # been measured, the UI renders "n/a (free data)" wording
            # instead of a bare dash that reads as a broken field.
            "bundle_measured": bundle is not None,
            "dev_buy_pct": dev_buy_pct,
            "dev_buy_sol": dev_buy_sol,
            "launch_score": feat.launch_score if feat else None,
            "market_cap": mkt.market_cap if mkt else None,
            "mark_price_sol": state.spot_price_sol if state else None,
            "estimated_exit_price": mkt.estimated_exit_price if mkt else None,
            "strategies_interested": int(interested),
        })
    return {"paper_only": PAPER_ONLY, "tokens": out}


# ---------------------------------------------------------------- page 3
@router.get("/deployers")
def deployers(db: Session = Depends(db_session.get_db), limit: int = 100):
    rows = db.query(Creator).order_by(Creator.id.desc()).limit(limit).all()
    out = []
    for c in rows:
        dm = _latest(db, DeployerMetric, creator_wallet=c.wallet)
        related = db.query(WalletRelationship).filter(
            (WalletRelationship.wallet_a == c.wallet) | (WalletRelationship.wallet_b == c.wallet)).count()
        tokens = db.query(Token).filter(Token.creator_wallet == c.wallet).order_by(Token.id.desc()).limit(20).all()
        out.append({
            "creator_wallet": c.wallet, "total_launches": c.total_launches or 0,
            "classification": c.classification,
            "first_seen_at": _iso(c.first_seen_at), "last_seen_at": _iso(c.last_seen_at),
            "graduation_rate": dm.historical_graduation_rate if dm else None,
            "survival_rate": dm.historical_survival_rate if dm else None,
            "reputation_score": dm.deployer_reputation_score if dm else None,
            "risk_score": dm.deployer_risk_score if dm else None,
            "developer_dump_probability": dm.developer_dump_probability if dm else None,
            "historical_insider_concentration": dm.historical_insider_concentration if dm else None,
            "sample_size": dm.sample_size if dm else None,
            "related_wallets": int(related),
            "recent_tokens": [{"mint": t.mint, "symbol": t.symbol, "status": t.status} for t in tokens],
        })
    return {"paper_only": PAPER_ONLY, "deployers": out}


# ---------------------------------------------------------------- page 4
@router.get("/wallet-graph")
def wallet_graph(db: Session = Depends(db_session.get_db), limit: int = 500):
    rels = db.query(WalletRelationship).order_by(WalletRelationship.id.desc()).limit(limit).all()
    wallets = {w.address: w for w in db.query(Wallet).all()}
    nodes = {}
    edges = []
    for r in rels:
        for addr in (r.wallet_a, r.wallet_b):
            if addr and addr not in nodes:
                w = wallets.get(addr)
                nodes[addr] = {"id": addr, "address": addr, "kind": "wallet",
                               "reputation_score": w.reputation_score if w else None,
                               "is_fresh": bool(w.is_fresh) if w and w.is_fresh is not None else None}
        edges.append({
            "source": r.wallet_a, "target": r.wallet_b,
            "relationship_type": r.relationship_type,
            # A stored transaction signature = observed fact; otherwise inferred.
            "evidence_kind": "observed" if r.signature else "inferred",
            "signature": r.signature, "evidence_source": r.evidence_source,
            "confidence": r.confidence,
            "supporting_observations": r.supporting_observations,
            "observed_at": _iso(r.observed_at),
            "note": "Potentially related wallets — never asserted to be the same person.",
        })
    # Deployer -> token LAUNCH relationships (round-2 fix). The funding /
    # cluster relationship table is empty on free data (no funding events
    # are observable), which left this page blank even though the system
    # holds hundreds of real, recorded launches. A launch is an observed
    # fact from the token's create event — not an inference — so it is
    # rendered as its own edge type, labelled "launched", and never
    # merged with or presented as a funding/cluster relationship.
    launch_tokens = (db.query(Token)
                     .filter(Token.creator_wallet.isnot(None))
                     .order_by(Token.id.desc()).limit(60).all())
    for t in launch_tokens:
        creator, mint = t.creator_wallet, t.mint
        if creator not in nodes:
            w = wallets.get(creator)
            nodes[creator] = {"id": creator, "address": creator, "kind": "deployer",
                              "reputation_score": w.reputation_score if w else None,
                              "is_fresh": bool(w.is_fresh) if w and w.is_fresh is not None else None}
        if mint not in nodes:
            nodes[mint] = {"id": mint, "address": mint, "kind": "token",
                           "reputation_score": None, "is_fresh": None}
        edges.append({
            "source": creator, "target": mint,
            "relationship_type": "launched",
            "evidence_kind": "observed",
            "signature": t.creation_signature,
            "evidence_source": "token create event recorded by ingestion",
            "confidence": 1.0,
            "supporting_observations": 1,
            "observed_at": _iso(t.block_time or t.detected_at),
            "note": "Deployer launched this token (observed create event).",
        })
    return {"paper_only": PAPER_ONLY, "nodes": list(nodes.values()), "edges": edges}


# ---------------------------------------------------------------- page 5
@router.get("/auditor/{mint}")
def auditor(mint: str, db: Session = Depends(db_session.get_db)):
    rows = db.query(AuditResult).filter(AuditResult.mint == mint).order_by(AuditResult.id.desc()).all()
    latest, overall = {}, None
    for r in rows:
        if r.check_name not in latest:
            latest[r.check_name] = r
        if overall is None and r.overall_classification:
            overall = r.overall_classification
    checks = []
    for name in EXPECTED_CHECKS:
        r = latest.get(name)
        if r is not None:
            checks.append({"check": name, "status": r.status, "evidence": r.evidence,
                           "audited_at": _iso(r.audited_at or getattr(r, "_ts_", None))})
        elif name == "liquidity_lock_burn" and latest.get("liquidity") is not None:
            checks.append({"check": name, "status": "UNKNOWN",
                           "evidence": "Covered by the liquidity check module (layers 5+6); no separate stored result.",
                           "audited_at": None})
        else:
            checks.append({"check": name, "status": "UNKNOWN",
                           "evidence": "No audit result stored — unknown never counts as a pass.",
                           "audited_at": None})
    for name, r in latest.items():
        if name not in EXPECTED_CHECKS:
            checks.append({"check": name, "status": r.status, "evidence": r.evidence,
                           "audited_at": _iso(r.audited_at or getattr(r, "_ts_", None))})
    return {"paper_only": PAPER_ONLY, "mint": mint,
            "overall_classification": overall or "INSUFFICIENT_DATA", "checks": checks}


# ---------------------------------------------------------------- page 6
@router.get("/trades")
def trades(db: Session = Depends(db_session.get_db), limit: int = 100):
    positions = db.query(PaperPosition).order_by(PaperPosition.id.desc()).limit(limit).all()
    closed = db.query(PaperTrade).order_by(PaperTrade.id.desc()).limit(limit).all()
    pos_out = []
    for p in positions:
        if p.status == "OPEN":
            cur, liq, unreal, note = _price_position(db, p)
        else:
            cur, liq, unreal, note = None, None, None, (
                "Position closed — see Recent Paper Trades for its exit "
                "price and realised simulated P&L.")
        decisions = db.query(StrategyDecision).filter(
            StrategyDecision.mint == p.mint, StrategyDecision.strategy == p.strategy
        ).order_by(StrategyDecision.id.asc()).all()
        fees = db.query(func.coalesce(func.sum(PaperFill.fee_sol), 0.0)).filter(
            PaperFill.mint == p.mint, PaperFill.strategy == p.strategy).scalar()
        pos_out.append({
            "id": p.id, "mint": p.mint, "strategy": p.strategy, "status": p.status,
            "simulated": True, "entry_time": _iso(p.opened_at), "entry_price": p.entry_price,
            "quantity": p.quantity, "current_price": cur,
            "estimated_liquidation_value_sol": liq,
            "unrealized_simulated_pnl_sol": unreal, "fees_sol": float(fees or 0.0),
            "valuation_note": note,
            "decision_history": [{"decision": d.decision, "reason": d.reason,
                                  "confidence": d.confidence, "decided_at": _iso(d.decided_at)}
                                 for d in decisions],
        })
    trade_out = [{
        "id": t.id, "mint": t.mint, "strategy": t.strategy, "status": t.status, "simulated": True,
        "entry_price": t.entry_price, "exit_price": t.exit_price,
        "simulated_net_pnl_sol": t.net_pnl_sol,
        "opened_at": _iso(t.opened_at), "closed_at": _iso(t.closed_at),
    } for t in closed]
    return {"paper_only": PAPER_ONLY, "simulated": True,
            "positions": pos_out, "recent_trades": trade_out}


# ---------------------------------------------------------------- page 7
@router.get("/strategy-comparison")
def strategy_comparison(db: Session = Depends(db_session.get_db)):
    _, strat_ids = _strategy_ids()
    seen = list(strat_ids)
    for (s,) in db.query(PaperTrade.strategy).distinct().all():
        if s and s not in seen:
            seen.append(s)
    out = []
    for sid in seen:
        stats = _pnl_stats(_closed_trades(db, sid))
        stats.update({"strategy": sid, "simulated": True,
                      "unsellable_rate": None,
                      "status": "INSUFFICIENT_DATA" if stats["trade_count"] == 0 else "PAPER_TRADING"})
        out.append(stats)
    return {"paper_only": PAPER_ONLY, "simulated": True,
            "pnl_label": "SIMULATED paper-trading P&L — not real profits", "strategies": out}


# ---------------------------------------------------------------- page 8
@router.get("/entry-timing")
def entry_timing(db: Session = Depends(db_session.get_db)):
    """Sniper timing experiment. Horizons come from the launch_sniper
    config variants; per-horizon fill stats are derived from paper fills
    whose order was placed within that horizon window after token creation
    when timing data exists — otherwise reported as no data (never invented).
    """
    cfg, _ = _strategy_ids()
    variants = TIMING_HORIZONS_MS
    for s in cfg.get("strategies", []):
        if s.get("id") == "launch_sniper":
            variants = s.get("thresholds", {}).get("entry_timing_variants_ms", variants)
    # Sniper decisions record their horizon in the decision reason
    # ("... at 200ms horizon: ..."). Aggregate what is actually recorded:
    # launches evaluated per horizon, and fills / failed orders attributed
    # to the horizon named in the nearest preceding BUY decision for the
    # same mint. Per-horizon P&L is NOT tracked (closed trades carry no
    # horizon tag) and stays None with that stated in the note.
    import re as _re
    horizon_re = _re.compile(r"at (\d+)ms horizon")
    evaluated: dict[int, set] = {ms: set() for ms in variants}
    buy_decisions: dict[str, list] = {}
    for d in db.query(StrategyDecision).filter(
            StrategyDecision.strategy == "launch_sniper").all():
        m = horizon_re.search(d.reason or "")
        if not m:
            continue
        ms = int(m.group(1))
        if ms in evaluated:
            evaluated[ms].add(d.mint)
        if d.decision == "BUY":
            buy_decisions.setdefault(d.mint, []).append((ms, _aware(d.decided_at)))

    def _attribute(mint, when):
        when = _aware(when)
        best = None
        for ms, at in buy_decisions.get(mint, []):
            if at is not None and when is not None and at <= when:
                if best is None or at > best[1]:
                    best = (ms, at)
        return best[0] if best else None

    fill_stats: dict[int, list] = {ms: [] for ms in variants}
    for f in db.query(PaperFill).filter(PaperFill.strategy == "launch_sniper").all():
        ms = _attribute(f.mint, f.filled_at)
        if ms in fill_stats:
            fill_stats[ms].append(f)
    failed_stats: dict[int, int] = {ms: 0 for ms in variants}
    for o in db.query(PaperOrder).filter(
            PaperOrder.strategy == "launch_sniper",
            PaperOrder.status == "FAILED").all():
        ms = _attribute(o.mint, o.ordered_at)
        if ms in failed_stats:
            failed_stats[ms] += 1
    horizons = []
    for ms in variants:
        hf = fill_stats.get(ms, [])
        prices = [f.price for f in hf if f.price is not None]
        slips = [f.slippage_pct for f in hf if f.slippage_pct is not None]
        if hf:
            note = ("Fills attributed by the horizon named in the nearest "
                    "preceding BUY decision. Per-horizon P&L is not tracked "
                    "— closed trades are not tagged by horizon.")
        elif evaluated.get(ms):
            note = ("Launches were evaluated at this horizon; no fills "
                    "recorded at it yet.")
        else:
            note = "No cohort timing data recorded yet for this horizon."
        horizons.append({
            "horizon_ms": ms, "qualifying_launches": len(evaluated.get(ms, set())),
            "fills": len(hf), "failed_fills": failed_stats.get(ms, 0),
            "average_entry_price": round(sum(prices) / len(prices), 10) if prices else None,
            "average_slippage_pct": round(sum(slips) / len(slips), 4) if slips else None,
            "net_return_sol": None, "win_rate": None, "average_return_sol": None,
            "note": note,
        })
    # Aggregate what does exist: sniper fills + their trade outcomes, cohort-wide.
    fills = db.query(PaperFill).filter(PaperFill.strategy == "launch_sniper").all()
    cohort_trades = _closed_trades(db, "launch_sniper")
    stats = _pnl_stats(cohort_trades)
    return {"paper_only": PAPER_ONLY, "simulated": True, "strategy": "launch_sniper",
            "cohort_note": "Same token cohort across horizons; horizons without recorded inclusion-time data report no data rather than estimates.",
            "horizons": horizons,
            "cohort": {"fills": len(fills), "closed_trades": stats["trade_count"],
                       "simulated_net_pnl_sol": stats["net_pnl_sol"], "win_rate": stats["win_rate"]}}


# ---------------------------------------------------------------- page 9
@router.get("/backtesting")
def backtesting(db: Session = Depends(db_session.get_db), limit: int = 50):
    runs = db.query(BacktestRun).order_by(BacktestRun.id.desc()).limit(limit).all()
    out = []
    total_results = 0
    for run in runs:
        results = db.query(BacktestResult).filter(BacktestResult.run_id == run.id).all()
        total_results += len(results)
        splits = {}
        for split in ("training", "validation", "test"):
            r = next((x for x in results if x.split == split), None)
            splits[split] = ({"trade_count": r.trade_count, "win_rate": r.win_rate,
                              "net_expectancy": r.net_expectancy, "profit_factor": r.profit_factor,
                              "max_drawdown": r.max_drawdown, "simulated_net_pnl_sol": r.net_pnl_sol}
                             if r else None)
        cfg_obj = _safe(lambda: json.loads(run.config_json) if run.config_json else {}, {})
        out.append({"id": run.id, "strategy": run.strategy, "status": run.status,
                    "dataset_range": run.dataset_range, "config": cfg_obj,
                    "started_at": _iso(run.started_at), "finished_at": _iso(run.finished_at),
                    "results": splits})
    warning = None
    if not runs:
        warning = "No backtest runs recorded — no historical performance claims can be made."
    elif total_results == 0:
        warning = "Backtest runs exist but have no results — data quality inadequate for conclusions."
    return {"paper_only": PAPER_ONLY, "simulated": True, "runs": out,
            "dataset": {"runs": len(runs), "results": total_results},
            "data_quality_warning": warning}


# --------------------------------------------------------------- page 10
@router.get("/operations")
def operations(db: Session = Depends(db_session.get_db)):
    hb, stale = _heartbeat(db)
    modules = []
    seen = set()
    for r in db.query(SystemHealth).order_by(SystemHealth.id.desc()).all():
        if r.component in seen:
            continue
        seen.add(r.component)
        modules.append({"module": r.component, "status": r.status,
                        "last_heartbeat": _iso(r.last_heartbeat), "detail": r.detail})
    providers = provider_statuses(db)
    return {"paper_only": PAPER_ONLY, "system_online": not stale,
            "last_heartbeat": _iso(hb), "heartbeat_stale": stale,
            "modules": modules, "providers": providers}


# --------------------------------------------------------------- page 11
@router.get("/journal")
def journal(db: Session = Depends(db_session.get_db),
            q: str = Query(default=""), strategy: str = Query(default=""), limit: int = 100):
    query = db.query(TradeJournal)
    if strategy:
        query = query.filter(TradeJournal.strategy == strategy)
    if q:
        like = f"%{q}%"
        query = query.filter((TradeJournal.mint.like(like)) |
                             (TradeJournal.entry_context.like(like)) |
                             (TradeJournal.outcome_notes.like(like)))
    rows = query.order_by(TradeJournal.id.desc()).limit(limit).all()
    out = []
    for j in rows:
        decisions = []
        if j.mint and j.strategy:
            decisions = [{"decision": d.decision, "reason": d.reason,
                          "decided_at": _iso(d.decided_at)} for d in
                         db.query(StrategyDecision).filter(
                             StrategyDecision.mint == j.mint,
                             StrategyDecision.strategy == j.strategy
                         ).order_by(StrategyDecision.id.asc()).all()]
        # Headline for the collapsed list view (round-2 fix): the typed
        # decision + its reason must be visible WITHOUT expanding the
        # entry. Rejection rows store {"decision": "REJECT", "reason": …}
        # in their entry_context; trade rows take their BUY decision
        # (reason included) from the decision history.
        headline_decision, headline_reason = None, None
        ctx = _safe(lambda: json.loads(j.entry_context) if j.entry_context else {}, {})
        if isinstance(ctx, dict) and ctx.get("decision"):
            headline_decision = ctx.get("decision")
            headline_reason = ctx.get("reason")
            known = ctx.get("known_at_entry") or {}
            if not headline_reason and isinstance(known, dict):
                headline_reason = known.get("decision_reason")
        if headline_decision is None and decisions:
            pick = next((d for d in decisions if d["decision"] == "BUY"),
                        decisions[-1])
            headline_decision, headline_reason = pick["decision"], pick["reason"]
        if headline_decision is None:
            headline_decision = "BUY" if j.trade_id is not None else "REJECT"
        out.append({"id": j.id, "trade_id": j.trade_id, "strategy": j.strategy, "mint": j.mint,
                    "kind": "trade" if j.trade_id is not None else "rejection",
                    "headline_decision": headline_decision,
                    "headline_reason": (str(headline_reason)[:240]
                                        if headline_reason else None),
                    "simulated": True, "entry_context": j.entry_context,
                    "outcome_notes": j.outcome_notes,
                    "simulated_net_realized_sol": j.net_realized_simulated_sol,
                    "journaled_at": _iso(j.journaled_at), "decision_history": decisions})
    return {"paper_only": PAPER_ONLY, "simulated": True, "entries": out}


# --------------------------------------------------------------- page 12
@router.get("/experiments")
def experiments(db: Session = Depends(db_session.get_db)):
    rows = db.query(ExperimentConfig).order_by(ExperimentConfig.id.desc()).all()
    out = []
    for e in rows:
        out.append({"id": e.id, "name": e.name, "strategy": e.strategy,
                    "version": e.version, "approved": bool(e.approved),
                    "parameters": _safe(lambda: json.loads(e.parameters_json) if e.parameters_json else {}, {})})
    return {"paper_only": PAPER_ONLY, "read_only": True, "experiments": out,
            "note": "Experiment Lab is strictly read-only in the dashboard. Parameter changes require explicit human approval and a new version; dashboard controls never change live-running strategy settings."}
