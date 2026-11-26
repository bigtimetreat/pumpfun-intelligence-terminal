"""Pump.fun new-token listener (Phase 2, spec Part 4).

Primary source: PumpPortal websocket (``subscribeNewToken`` /
``subscribeMigration``). If PumpPortal cannot be used — it demands an API
key we do not hold, the connection is refused, or it drops — the failure
is recorded as a provider outage and the FALLBACK engages automatically:

Fallback (keyless, must work): Solana public RPC websocket
``logsSubscribe`` mentioning the pump.fun program ID
``6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P``. Log notifications that
look like a create instruction are enriched with a ``getTransaction``
fetch over HTTP RPC and decoded best-effort by
:mod:`ingestion.transaction_parser`. Undecodable fields stay None.

No API key is ever invented. Raw payloads are stored before
interpretation (see transaction_parser.persist_*).

PAPER TRADING ONLY: this module only observes. It never signs or submits
anything; ``logsSubscribe`` / ``getTransaction`` are read-only RPC calls.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Optional

import httpx

from ingestion.provider_manager import (
    ProviderManager, PumpPortalAlreadyConnected, backoff_delay,
    connect_websocket, make_http_client,
)
from ingestion.transaction_parser import (
    SOURCE_PUMPPORTAL, SOURCE_SOLANA_WS, TokenCreated,
    parse_pumpportal_message, parse_pumpportal_migration,
    parse_solana_logs_notification, parse_solana_transaction,
    persist_migration, persist_token_created,
)

log = logging.getLogger(__name__)


class PumpFunListener:
    """Detects new pump.fun token creations and stores them."""

    def __init__(
        self,
        manager: ProviderManager,
        session_factory=None,
        *,
        on_migration: Optional[Callable[[Any], None]] = None,
    ):
        self.manager = manager
        self.session_factory = session_factory or manager.session_factory
        # Migration messages received on the shared PumpPortal connection
        # are handed to the PumpSwap listener through this callback; when
        # no callback is set they are persisted directly.
        self.on_migration = on_migration
        self.stats = {
            "creates_captured": 0,
            "duplicates": 0,
            "migrations": 0,
            "pumpportal_connected": False,
            "fallback_active": False,
        }

    # ------------------------------------------------------------------
    # Message handling (synchronous; unit-testable without a network)
    # ------------------------------------------------------------------

    def handle_pumpportal_payload(self, payload: dict) -> Optional[TokenCreated]:
        record = parse_pumpportal_message(payload)
        if record is not None:
            if persist_token_created(self.session_factory, record):
                self.stats["creates_captured"] += 1
            else:
                self.stats["duplicates"] += 1
            return record
        migration = parse_pumpportal_migration(payload)
        if migration is not None:
            self.stats["migrations"] += 1
            if self.on_migration is not None:
                self.on_migration(migration)
            else:
                persist_migration(self.session_factory, migration)
        return None

    # ------------------------------------------------------------------
    # PumpPortal primary path (exactly ONE connection, via the manager)
    # ------------------------------------------------------------------

    async def _run_pumpportal_once(self, stop_event: asyncio.Event) -> None:
        ws = await self.manager.open_pumpportal()
        self.stats["pumpportal_connected"] = True
        try:
            await ws.send(json.dumps({"method": "subscribeNewToken"}))
            await ws.send(json.dumps({"method": "subscribeMigration"}))
            self.manager.record_success(
                "pumpportal", "subscribed: subscribeNewToken + subscribeMigration"
            )
            while not stop_event.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                except asyncio.TimeoutError:
                    continue
                try:
                    payload = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if isinstance(payload, dict):
                    self.handle_pumpportal_payload(payload)
        finally:
            self.stats["pumpportal_connected"] = False
            await self.manager.close_pumpportal()

    # ------------------------------------------------------------------
    # Solana public RPC websocket fallback (keyless)
    # ------------------------------------------------------------------

    async def _fetch_transaction(
        self, client: httpx.AsyncClient, signature: str
    ) -> Optional[dict]:
        try:
            resp = await client.post(
                self.manager.solana_http_url,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "getTransaction",
                    "params": [
                        signature,
                        {
                            "encoding": "json",
                            "commitment": "confirmed",
                            # Version-1 transactions are common among
                            # current pump.fun creators/aggregators; with
                            # 0 the RPC refuses them outright.
                            "maxSupportedTransactionVersion": 1,
                        },
                    ],
                },
                timeout=15.0,
            )
            resp.raise_for_status()
            body = resp.json()
            if body.get("error"):
                log.warning(
                    "getTransaction %s RPC error: %s", signature, body["error"]
                )
                return None
            return body.get("result")
        except Exception as exc:
            log.warning("getTransaction %s failed: %s", signature, exc)
            return None

    async def run_solana_fallback(self, stop_event: asyncio.Event) -> None:
        """Keyless fallback listener. Runs until ``stop_event`` is set.

        Raises on connection failure so the caller's reconnect loop can
        record the outage and retry with backoff.
        """
        self.stats["fallback_active"] = True
        try:
            async with await connect_websocket(
                self.manager.solana_ws_url, ping_interval=20,
                close_timeout=5, open_timeout=20,
            ) as ws:
                await ws.send(json.dumps({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "logsSubscribe",
                    "params": [
                        {"mentions": ["6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"]},
                        {"commitment": "confirmed"},
                    ],
                }))
                self.manager.record_success(
                    "solana_public_rpc",
                    "logsSubscribe active (pump.fun program mentions)",
                )
                async with make_http_client() as client:
                    while not stop_event.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                        except asyncio.TimeoutError:
                            continue
                        try:
                            payload = json.loads(raw)
                        except (ValueError, TypeError):
                            continue
                        if not isinstance(payload, dict):
                            continue
                        if payload.get("method") != "logsNotification":
                            continue  # subscription confirmation, etc.
                        stub = parse_solana_logs_notification(payload)
                        if stub is None:
                            continue
                        record = stub
                        tx = await self._fetch_transaction(client, stub.signature)
                        if tx is not None:
                            parsed = parse_solana_transaction(
                                tx,
                                signature=stub.signature,
                                slot=stub.slot,
                                source=SOURCE_SOLANA_WS,
                                raw_payload=payload,
                                provider_observation_time=stub.provider_observation_time,
                                local_processing_time=stub.local_processing_time,
                            )
                            if parsed is not None:
                                record = parsed
                        # Even when the tx fetch fails, the raw event is
                        # stored (mint stays None — never guessed).
                        if persist_token_created(self.session_factory, record):
                            self.stats["creates_captured"] += 1
                        else:
                            self.stats["duplicates"] += 1
        finally:
            self.stats["fallback_active"] = False

    # ------------------------------------------------------------------
    # Orchestration: PumpPortal first, fallback on failure, with backoff
    # ------------------------------------------------------------------

    async def run(self, stop_event: asyncio.Event) -> None:
        """Run the listener until stopped.

        Tries PumpPortal; ANY PumpPortal failure (refused, key demanded,
        dropped) is recorded as an outage by the manager and the Solana
        RPC fallback engages. Cycles with exponential backoff.
        """
        attempt = 0
        while not stop_event.is_set():
            try:
                await self._run_pumpportal_once(stop_event)
                attempt = 0
            except PumpPortalAlreadyConnected as exc:
                # Another component holds the single allowed connection;
                # do NOT open a second one — use the fallback instead.
                log.warning("PumpPortal slot busy (%s); using fallback", exc)
                self.manager.record_outage("pumpportal", str(exc))
                await self._run_fallback_safely(stop_event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # open_pumpportal already recorded the outage on connect
                # failure; drops mid-stream are recorded here.
                log.warning("PumpPortal unavailable (%s); engaging fallback", exc)
                self.manager.record_outage(
                    "pumpportal",
                    f"unavailable, fallback engaged: {type(exc).__name__}: {exc}",
                )
                await self._run_fallback_safely(stop_event)
            if stop_event.is_set():
                break
            # Retries PumpPortal first; if it is still down the Solana
            # fallback re-engages on the next pass, so a transient
            # fallback failure never leaves a stale outage behind.
            delay = backoff_delay(attempt, cap=60.0)
            attempt += 1
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _run_fallback_safely(self, stop_event: asyncio.Event) -> None:
        try:
            await self.run_solana_fallback(stop_event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Solana RPC fallback failed: %s", exc)
            self.manager.record_outage(
                "solana_public_rpc",
                f"fallback failed: {type(exc).__name__}: {exc}",
            )
