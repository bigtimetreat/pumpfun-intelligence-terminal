"""DexScreener enrichment poller (Phase 2).

Polls DexScreener for tracked mints and writes ``market_observations``
(mark price, market cap, volume) with source ``"dexscreener"``.

Rules:
* Proper User-Agent header on every request.
* Rate limits respected: DexScreener allows ~300 req/min on the pairs
  endpoints; this poller defaults to one mint per request on a slow
  interval (60s+ per mint cycle), far below the limit.
* OPEN POSITIONS FIRST: mints with an open paper position are the
  scheduler's priority set and are polled at the start of EVERY cycle,
  ahead of the newest-token rotation. (Regression history: the rotation
  used to be "newest N tokens" only, so once newer tokens pushed a
  position's mint out of the window it was never observed again — marks
  froze at entry and the exit manager never saw a fresh price.)
* Failures are recorded as provider outages via the ProviderManager.
* Values DexScreener does not return stay None — never fabricated.
  ``estimated_exit_price`` is left None here: exit-price estimation
  belongs to the execution simulator (later phase), not to an
  enrichment poller.

PAPER TRADING ONLY: read-only public API polling; no wallet, no signing,
no transaction submission.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from backend.database.schema import MarketObservation, PaperPosition, Token
from ingestion.provider_manager import ProviderManager, make_http_client
from ingestion.transaction_parser import SOURCE_DEXSCREENER

log = logging.getLogger(__name__)

USER_AGENT = (
    "PumpFunIntelligenceTerminal/0.2 "
    "(paper-trading research; read-only market data polling)"
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def best_pair_for_mint(payload: dict, mint: str) -> Optional[dict]:
    """Pick the highest-liquidity Solana pair for ``mint`` from a
    DexScreener token-pairs payload. None when no pair matches."""
    pairs = (payload or {}).get("pairs") or []
    candidates = []
    for pair in pairs:
        if not isinstance(pair, dict):
            continue
        if pair.get("chainId") not in (None, "solana"):
            continue
        base = (pair.get("baseToken") or {}).get("address")
        if base != mint:
            continue
        candidates.append(pair)
    if not candidates:
        return None
    def liquidity(pair: dict) -> float:
        return _to_float((pair.get("liquidity") or {}).get("usd")) or 0.0
    return max(candidates, key=liquidity)


def parse_market_observation(payload: dict, mint: str) -> Optional[dict]:
    """Extract an observation dict from a DexScreener payload.

    Only values actually present are returned; missing values are None.
    """
    pair = best_pair_for_mint(payload, mint)
    if pair is None:
        return None
    volume = pair.get("volume") or {}
    return {
        "mint": mint,
        "mark_price": _to_float(pair.get("priceUsd")),
        "estimated_exit_price": None,  # simulator's job, not fabricated here
        "market_cap": _to_float(pair.get("marketCap")),
        "volume": _to_float(volume.get("h24")),
        "dex_id": pair.get("dexId"),
        "pair_address": pair.get("pairAddress"),
    }


async def fetch_token_pairs(
    client: httpx.AsyncClient, base_url: str, mint: str
) -> dict:
    """GET /latest/dex/tokens/<mint> from DexScreener (documented endpoint)."""
    url = f"{base_url.rstrip('/')}/latest/dex/tokens/{mint}"
    resp = await client.get(
        url, headers={"User-Agent": USER_AGENT}, timeout=20.0
    )
    resp.raise_for_status()
    return resp.json()


class HistoricalCollector:
    """Enriches tracked tokens with DexScreener market observations."""

    def __init__(
        self,
        manager: ProviderManager,
        session_factory=None,
        *,
        poll_interval_seconds: float = 60.0,
        max_mints_per_cycle: int = 30,
    ):
        self.manager = manager
        self.session_factory = session_factory or manager.session_factory
        self.poll_interval_seconds = poll_interval_seconds
        self.max_mints_per_cycle = max_mints_per_cycle
        self.stats = {"observations": 0, "failures": 0}

    def open_position_mints(self) -> list[str]:
        """Mints with an OPEN paper position, any strategy, oldest first."""
        session = self.session_factory()
        try:
            rows = (
                session.query(PaperPosition.mint)
                .filter(PaperPosition.status == "OPEN")
                .order_by(PaperPosition.id)
                .all()
            )
            seen: list[str] = []
            for row in rows:
                if row[0] and row[0] not in seen:
                    seen.append(row[0])
            return seen
        finally:
            session.close()

    def priority_mints(self) -> list[str]:
        """The scheduler's priority set: every open position's mint.

        These are ALWAYS observed, every cycle, for as long as the
        position stays open — position marks and exit decisions depend
        on fresh observations in a way scanner enrichment does not.
        """
        return self.open_position_mints()

    def tracked_mints(self) -> list[str]:
        """Cycle targets: priority (open-position) mints first, then the
        newest tracked tokens filling the remaining per-cycle budget.

        Priority mints are never dropped by the budget: if open
        positions alone exceeded ``max_mints_per_cycle`` they would all
        still be polled (the position cap keeps this a handful in
        practice). Newest-token rotation fills whatever budget remains.
        """
        priority = self.priority_mints()
        remaining = max(0, self.max_mints_per_cycle - len(priority))
        session = self.session_factory()
        try:
            rows = (
                session.query(Token.mint)
                .order_by(Token.id.desc())
                .limit(remaining + len(priority))
                .all()
            )
        finally:
            session.close()
        targets = list(priority)
        for row in rows:
            if len(targets) >= max(self.max_mints_per_cycle, len(priority)):
                break
            if row[0] not in targets:
                targets.append(row[0])
        return targets

    def store_observation(self, observation: dict) -> None:
        session = self.session_factory()
        try:
            session.add(MarketObservation(
                mint=observation["mint"],
                mark_price=observation.get("mark_price"),
                estimated_exit_price=observation.get("estimated_exit_price"),
                market_cap=observation.get("market_cap"),
                volume=observation.get("volume"),
                observed_at=utcnow(),
                source=SOURCE_DEXSCREENER,
            ))
            session.commit()
            self.stats["observations"] += 1
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    async def enrich_mint(self, client: httpx.AsyncClient, mint: str) -> bool:
        """Fetch + store one mint's observation. True on success."""
        try:
            payload = await fetch_token_pairs(
                client, self.manager.dexscreener_base_url, mint
            )
        except Exception as exc:
            self.stats["failures"] += 1
            self.manager.record_outage(
                "dexscreener", f"fetch failed for {mint}: {type(exc).__name__}: {exc}"
            )
            return False
        observation = parse_market_observation(payload, mint)
        if observation is None:
            # No pair yet is a normal state for a brand-new token, not an
            # outage and not a value we may invent.
            return False
        self.store_observation(observation)
        self.manager.record_success("dexscreener", f"observation stored for {mint}")
        return True

    async def enrich_once(self, mints: Optional[list[str]] = None) -> int:
        """One enrichment pass. Returns the number of observations stored."""
        targets = mints if mints is not None else self.tracked_mints()
        stored = 0
        async with make_http_client() as client:
            for mint in targets:
                if await self.enrich_mint(client, mint):
                    stored += 1
                # Gentle pacing: far below DexScreener's ~300 req/min.
                await asyncio.sleep(0.25)
        return stored

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self.enrich_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("DexScreener enrichment cycle failed: %s", exc)
                self.manager.record_outage(
                    "dexscreener", f"cycle failed: {type(exc).__name__}: {exc}"
                )
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=self.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                pass
