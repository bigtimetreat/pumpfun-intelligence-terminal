"""Measured data-quality summary over the stored ingestion data.

Computes — from the database only, nothing probed or fabricated — the
numbers the Phase 3 DATA_QUALITY_REPORT is built from, and the same
numbers the health summary exposes for ongoing monitoring:

* event volume by source / type / data class;
* provenance completeness (chain time, slot, processing time present);
* provider latency (chain time -> provider observation) and local
  processing delay (observation -> processing) percentiles;
* out-of-order arrivals (slot regressions within a source);
* enrichment coverage (snapshot tables vs tracked tokens);
* staleness of market observations for OPEN positions (a stale
  observation is never a current price);
* how much stored data carries the Phase 3 classification at all
  (rows written before Phase 3 have NULL ``data_class`` — reported,
  not backfilled with guesses).

PAPER TRADING ONLY: read-only measurement.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func

from backend.database.schema import (
    AuthoritySnapshot, BundleObservation, HolderSnapshot,
    LiquiditySnapshot, MarketObservation, PaperPosition, ProviderHealth,
    Token, TokenEvent,
)
from intelligence.common import naive


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _pct(part: int, whole: int) -> Optional[float]:
    return round(100.0 * part / whole, 2) if whole else None


def _percentiles(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "max": None}
    ordered = sorted(values)
    n = len(ordered)

    def at(q: float) -> float:
        idx = min(n - 1, max(0, int(q * n)))
        return round(ordered[idx], 3)

    return {"n": n, "p50": at(0.50), "p95": at(0.95),
            "max": round(ordered[-1], 3)}


def ingestion_quality(session_factory, *, now: Optional[datetime] = None,
                      sample_limit: int = 5000) -> dict:
    """Build the ingestion quality summary dict from stored rows."""
    now = naive(now or utcnow())
    out: dict = {"measured_at": now.isoformat(), "paper_only": True}
    session = session_factory()
    try:
        total_events = session.query(TokenEvent).count()
        out["events_total"] = total_events
        out["events_by_source"] = {
            (src or "NULL"): int(n) for src, n in (
                session.query(TokenEvent.source, func.count(TokenEvent.id))
                .group_by(TokenEvent.source).all())
        }
        out["events_by_type"] = {
            (t or "NULL"): int(n) for t, n in (
                session.query(TokenEvent.event_type, func.count(TokenEvent.id))
                .group_by(TokenEvent.event_type).all())
        }
        out["events_by_data_class"] = {
            (c or "UNCLASSIFIED_PRE_PHASE3"): int(n) for c, n in (
                session.query(TokenEvent.data_class, func.count(TokenEvent.id))
                .group_by(TokenEvent.data_class).all())
        }

        def _present(column) -> int:
            return int(session.query(func.count(TokenEvent.id))
                       .filter(column.isnot(None)).scalar() or 0)

        with_time = _present(TokenEvent.event_time)
        with_slot = _present(TokenEvent.slot)
        with_processed = _present(TokenEvent.processed_at)
        out["provenance_completeness"] = {
            "event_time_pct": _pct(with_time, total_events),
            "slot_pct": _pct(with_slot, total_events),
            "processed_at_pct": _pct(with_processed, total_events),
        }

        # Latency / delay / ordering over the most recent sample.
        rows = (session.query(
                    TokenEvent.source, TokenEvent.slot,
                    TokenEvent.event_time, TokenEvent.observed_at,
                    TokenEvent.processed_at)
                .order_by(TokenEvent.id.desc())
                .limit(sample_limit).all())
        provider_latency: list[float] = []
        processing_delay: list[float] = []
        for _src, _slot, ev_t, obs_t, proc_t in rows:
            if ev_t is not None and obs_t is not None:
                delta = (naive(obs_t) - naive(ev_t)).total_seconds()
                if delta >= 0:
                    provider_latency.append(delta)
            if obs_t is not None and proc_t is not None:
                delta = (naive(proc_t) - naive(obs_t)).total_seconds()
                if delta >= 0:
                    processing_delay.append(delta)
        out["provider_latency_seconds"] = _percentiles(provider_latency)
        out["processing_delay_seconds"] = _percentiles(processing_delay)

        # Out-of-order arrivals: within one source, an event whose slot
        # is below the highest slot already stored from an earlier id.
        out_of_order = 0
        max_slot_by_source: dict[str, int] = {}
        ordered_rows = (session.query(TokenEvent.source, TokenEvent.slot)
                        .filter(TokenEvent.slot.isnot(None))
                        .order_by(TokenEvent.id).all())
        for src, slot in ordered_rows:
            key = src or "NULL"
            best = max_slot_by_source.get(key)
            if best is not None and slot < best:
                out_of_order += 1
            if best is None or slot > best:
                max_slot_by_source[key] = slot
        out["out_of_order_events"] = out_of_order

        # Enrichment coverage vs tracked tokens.
        total_tokens = session.query(Token).count()
        out["tokens_total"] = total_tokens

        def _coverage(model) -> dict:
            distinct = int(session.query(func.count(func.distinct(model.mint)))
                           .scalar() or 0)
            return {"rows": int(session.query(model).count()),
                    "distinct_mints": distinct,
                    "pct_of_tokens": _pct(distinct, total_tokens)}

        out["enrichment_coverage"] = {
            "authority_snapshots": _coverage(AuthoritySnapshot),
            "holder_snapshots": _coverage(HolderSnapshot),
            "liquidity_snapshots": _coverage(LiquiditySnapshot),
            "bundle_observations": _coverage(BundleObservation),
        }
        out["slot_coverage_pct"] = _pct(
            int(session.query(func.count(Token.id))
                .filter(Token.slot.isnot(None)).scalar() or 0),
            total_tokens)

        # Observation staleness for OPEN positions.
        open_mints = [r[0] for r in (
            session.query(PaperPosition.mint)
            .filter(PaperPosition.status == "OPEN").distinct().all())]
        buckets = {"fresh_le_5m": 0, "aging_le_30m": 0,
                   "stale_gt_30m": 0, "no_observation": 0}
        for mint in open_mints:
            latest = (session.query(func.max(MarketObservation.observed_at))
                      .filter(MarketObservation.mint == mint).scalar())
            if latest is None:
                buckets["no_observation"] += 1
                continue
            age = (now - naive(latest)).total_seconds()
            if age <= 300:
                buckets["fresh_le_5m"] += 1
            elif age <= 1800:
                buckets["aging_le_30m"] += 1
            else:
                buckets["stale_gt_30m"] += 1
        out["open_position_observation_staleness"] = {
            "open_mints": len(open_mints), **buckets}

        # Market observations: classification + txn-count coverage.
        obs_total = session.query(MarketObservation).count()
        obs_classified = int(
            session.query(func.count(MarketObservation.id))
            .filter(MarketObservation.data_class.isnot(None)).scalar() or 0)
        obs_with_txns = int(
            session.query(func.count(MarketObservation.id))
            .filter(MarketObservation.txns_h24_buys.isnot(None)).scalar() or 0)
        out["market_observations"] = {
            "rows": obs_total,
            "classified_pct": _pct(obs_classified, obs_total),
            "with_txn_counts_pct": _pct(obs_with_txns, obs_total),
        }

        # Failed-enrichment proxy: provider outage rows in the last
        # 24 h. (Per-mint enrichment failures are not persisted as
        # their own rows; this is labelled a proxy, not a count.)
        cutoff = now - timedelta(hours=24)
        out["provider_outage_rows_24h"] = {
            (p or "NULL"): int(n) for p, n in (
                session.query(ProviderHealth.provider,
                              func.count(ProviderHealth.id))
                .filter(ProviderHealth.status == "outage",
                        ProviderHealth._ts_ >= cutoff)
                .group_by(ProviderHealth.provider).all())
        }
        return out
    finally:
        session.close()
