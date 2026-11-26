"""PumpSwap / migration (graduation) tracking (Phase 2, spec Part 4).

Token progression: CREATED -> INITIAL_TRADING -> BONDING_CURVE_ACTIVE ->
GRADUATED -> PUMPSWAP_ACTIVE (then INACTIVE / FAILED_OR_UNAVAILABLE).

Two detection paths, in order of preference:

1. PumpPortal ``subscribeMigration`` messages. There is only ONE allowed
   PumpPortal connection (see provider_manager), and it is owned by the
   PumpFun listener — so this module does NOT open its own PumpPortal
   socket. Instead the PumpFun listener forwards migration messages here
   via :meth:`PumpSwapListener.handle_migration`. If constructed
   standalone and asked to listen on PumpPortal while the slot is taken,
   it refuses (records the refusal) and relies on path 2.

2. DexScreener / RPC polling fallback (keyless): periodically check
   tracked, not-yet-graduated mints on DexScreener; a Solana pair whose
   ``dexId`` is ``pumpswap`` (or another external AMM such as raydium)
   for the mint is observed evidence of graduation. The token is marked
   PUMPSWAP_ACTIVE only when the observed dex is actually PumpSwap;
   other AMMs mark GRADUATED. Nothing is inferred beyond the observed
   pair.

PAPER TRADING ONLY: observation only — no wallet, no signing, no
transaction submission.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from backend.database.schema import Token
from ingestion.historical_collector import fetch_token_pairs
from ingestion.provider_manager import ProviderManager, make_http_client
from ingestion.transaction_parser import MigrationRecord, persist_migration

log = logging.getLogger(__name__)

GRADUATED_DEX_IDS = {"pumpswap", "raydium", "meteora", "orca"}


class PumpSwapListener:
    """Tracks graduation / PumpSwap migration for known mints."""

    def __init__(
        self,
        manager: ProviderManager,
        session_factory=None,
        *,
        poll_interval_seconds: float = 120.0,
    ):
        self.manager = manager
        self.session_factory = session_factory or manager.session_factory
        self.poll_interval_seconds = poll_interval_seconds
        self.stats = {"migrations": 0, "poll_detections": 0}

    # ------------------------------------------------------------------
    # Path 1: migration records forwarded from the shared PumpPortal conn
    # ------------------------------------------------------------------

    def handle_migration(self, record: MigrationRecord) -> bool:
        """Persist a migration record and advance the token's state."""
        stored = persist_migration(self.session_factory, record)
        if stored:
            self.stats["migrations"] += 1
        return stored

    # ------------------------------------------------------------------
    # Path 2: DexScreener polling for known mints
    # ------------------------------------------------------------------

    def ungraduated_mints(self, limit: int = 30) -> list[str]:
        session = self.session_factory()
        try:
            rows = (
                session.query(Token.mint)
                .filter(Token.status.in_(
                    ["CREATED", "INITIAL_TRADING", "BONDING_CURVE_ACTIVE"]
                ))
                .order_by(Token.id.desc())
                .limit(limit)
                .all()
            )
            return [row[0] for row in rows]
        finally:
            session.close()

    def _mark_graduated(self, mint: str, target_status: str, dex_id: str) -> None:
        session = self.session_factory()
        try:
            token = session.query(Token).filter_by(mint=mint).first()
            if token is not None and token.status != target_status:
                token.status = target_status
                session.commit()
                self.stats["poll_detections"] += 1
                log.info("graduation detected for %s via DexScreener dex=%s -> %s",
                         mint, dex_id, target_status)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    async def poll_once(self, mints: Optional[list[str]] = None) -> int:
        """One polling pass over ungraduated mints. Returns detections."""
        targets = mints if mints is not None else self.ungraduated_mints()
        detections_before = self.stats["poll_detections"]
        async with make_http_client() as client:
            for mint in targets:
                try:
                    payload = await fetch_token_pairs(
                        client, self.manager.dexscreener_base_url, mint
                    )
                except Exception as exc:
                    self.manager.record_outage(
                        "dexscreener",
                        f"pumpswap poll failed for {mint}: "
                        f"{type(exc).__name__}: {exc}",
                    )
                    continue
                for pair in payload.get("pairs") or []:
                    if not isinstance(pair, dict):
                        continue
                    if pair.get("chainId") not in (None, "solana"):
                        continue
                    if (pair.get("baseToken") or {}).get("address") != mint:
                        continue
                    dex_id = str(pair.get("dexId") or "").lower()
                    if dex_id in GRADUATED_DEX_IDS:
                        target = (
                            "PUMPSWAP_ACTIVE" if dex_id == "pumpswap"
                            else "GRADUATED"
                        )
                        self._mark_graduated(mint, target, dex_id)
                        break
                await asyncio.sleep(0.25)  # gentle pacing, well under limits
        return self.stats["poll_detections"] - detections_before

    async def run(self, stop_event: asyncio.Event) -> None:
        """Polling loop (path 2). PumpPortal migrations arrive via the
        PumpFun listener's callback (path 1) on the single shared
        connection; this loop never opens a PumpPortal socket."""
        if self.manager.pumpportal_slot_taken():
            log.info(
                "PumpPortal slot held by the PumpFun listener; PumpSwap "
                "tracking uses forwarded migrations + DexScreener polling."
            )
        while not stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("PumpSwap poll cycle failed: %s", exc)
                self.manager.record_outage(
                    "dexscreener", f"pumpswap poll cycle failed: {exc}"
                )
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=self.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                pass
