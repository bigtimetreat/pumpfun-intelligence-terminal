"""Per-strategy DATA SOURCE AVAILABILITY — Phase 4.

Each strategy declares the data inputs its entry logic *requires*. A probe
checks the live data store for whether that input has ever been observed.
A strategy whose required input has never been observed is not evaluating
anything real — it is churning out WAIT/REJECT rows against an empty
world. Such a strategy must report ``DATA_SOURCE_UNAVAILABLE`` instead of
pretending to evaluate (Phase 4 spec), and it resumes normal evaluation
automatically the moment a probe starts passing (the probes are re-run
periodically by the runner; nothing here is a hard-coded verdict).

Probes are deliberately cheap existence checks (LIMIT-1 style queries).
They answer "has this input EVER been observed in stored data", not "is
this input present for this specific token" — per-token absence remains
the strategies' own gates (e.g. graduation_dip still REJECTs a token
whose liquidity security is unknown once lock/burn data exists at all).

The runner injects the result as ``ctx.extra["data_availability"]``:
``{strategy_id: {"status": ..., "missing": [labels...]}}``. Strategies
consult it via ``BaseStrategy._unavailable_missing(ctx)``. When the key is
absent (unit tests, backtests with seeded fixtures), strategies evaluate
exactly as they did before Phase 4.
"""
from __future__ import annotations

from sqlalchemy import or_

from backend.database.schema import (
    Creator, DeployerMetric, LiquiditySnapshot, TokenEvent,
)

EVALUATING = "EVALUATING"
DATA_SOURCE_UNAVAILABLE = "DATA_SOURCE_UNAVAILABLE"

TRADE_EVENT_TYPES = ("BUY", "SELL", "TRADE")


# ----------------------------------------------------------------------
# Probes — each returns True iff the input has been observed at least once
# in stored data.
# ----------------------------------------------------------------------

def create_payloads_available(session) -> bool:
    """Slot-0 create events (the sniper's raw material)."""
    return (session.query(TokenEvent.id)
            .filter(TokenEvent.event_type == "CREATE").first() is not None)


def deployer_intelligence_available(session) -> bool:
    """Precomputed deployer metrics / creator records exist."""
    if session.query(DeployerMetric.id).first() is not None:
        return True
    return session.query(Creator.id).first() is not None


def trade_stream_available(session) -> bool:
    """A per-trade event stream exists. The free feeds store only CREATE /
    MIGRATION events (Phase 3 verdict), so this is False in live operation:
    no BUY/SELL/TRADE event rows and no event payload carrying a trade
    ``side``. Unique-buyer counts, sell/buy ratios and followed-wallet
    activity can only be derived from such a stream."""
    row = (session.query(TokenEvent.id)
           .filter(TokenEvent.event_type.in_(TRADE_EVENT_TYPES)).first())
    if row is not None:
        return True
    row = (session.query(TokenEvent.id)
           .filter(TokenEvent.raw_payload.like('%"side"%')).first())
    return row is not None


def liquidity_security_observed(session) -> bool:
    """Liquidity lock/burn has been observed at least once. The enrichment
    collector writes liquidity rows from reconstructed state and leaves
    locked_pct / burned_pct NULL (unobserved), so this is False until a
    real lock/burn observation exists."""
    row = (session.query(LiquiditySnapshot.id)
           .filter(or_(LiquiditySnapshot.locked_pct.isnot(None),
                       LiquiditySnapshot.burned_pct.isnot(None))).first())
    return row is not None


def wallet_stats_available(session) -> bool:
    """Risk-adjusted wallet stats (profit factor, drawdown, unsellable
    rate) for followed wallets. NO code path in this project computes
    them — ``strategies/wallet_following.py`` consumes
    ``ctx.extra["wallet_stats"]``, which the runner can only hard-code to
    ``{}``. This probe therefore returns False until a stats producer
    exists (a Phase 6 dependency); it is a probe in form so that building
    one flips availability without touching the strategies."""
    return False


# ----------------------------------------------------------------------
# Requirements registry: strategy_id -> [(input label, probe), ...]
# ----------------------------------------------------------------------

REQUIREMENTS = {
    "launch_sniper": [
        ("slot-0 create payloads", create_payloads_available),
        ("precomputed deployer metrics", deployer_intelligence_available),
    ],
    "graduation_dip": [
        ("liquidity lock/burn observation (locked_pct/burned_pct never "
         "observed in stored liquidity snapshots)", liquidity_security_observed),
        ("per-trade sell/buy series (5-minute unique sell/buy ratio and "
         "sell-pressure stabilisation)", trade_stream_available),
    ],
    "momentum_confirmation": [
        ("per-trade unique-buyer series (no free provider reports unique "
         "buyers; stored events are creates/migrations only)",
         trade_stream_available),
    ],
    "hybrid_adaptive": [
        # Branch (i)/(iii) inputs exist. The confirmation branch's inputs
        # (unique_buyers >= 40, buy/sell imbalance from trades) ride on the
        # absent trade stream — a documented degradation, not a full
        # outage: the strategy still evaluates real deployer/structure
        # facts on every token, so it is not DATA_SOURCE_UNAVAILABLE.
        ("precomputed deployer metrics", deployer_intelligence_available),
    ],
    "wallet_following": [
        ("per-trade followed-wallet activity stream",
         trade_stream_available),
        ("wallet risk-adjusted stats (no code path computes profit "
         "factor / drawdown / unsellable rate)", wallet_stats_available),
    ],
}


def strategy_availability(session) -> dict:
    """{strategy_id: {"status": EVALUATING | DATA_SOURCE_UNAVAILABLE,
    "missing": [input labels]}} from live probes against stored data."""
    out = {}
    for strategy_id, requirements in REQUIREMENTS.items():
        missing = [label for label, probe in requirements
                   if not probe(session)]
        out[strategy_id] = {
            "status": DATA_SOURCE_UNAVAILABLE if missing else EVALUATING,
            "missing": missing,
        }
    return out
