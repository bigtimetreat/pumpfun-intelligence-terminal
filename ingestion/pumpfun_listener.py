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
import time
from typing import Any, Callable, Optional

import httpx

from ingestion.provider_manager import (
    ProviderManager, PumpPortalAlreadyConnected, backoff_delay,
    connect_websocket, make_http_client,
)
from ingestion.transaction_parser import (
    SOURCE_PUMPPORTAL, SOURCE_SOLANA_WS, TokenCreated,
    is_pump_trade_logs,
    parse_pumpportal_message, parse_pumpportal_migration,
    parse_solana_logs_notification, parse_solana_transaction,
    persist_migration, persist_token_created, utcnow,
)

log = logging.getLogger(__name__)


def payload_priority(payload: dict) -> int:
    """Ingestion priority of a PumpPortal payload (lower = sooner).

    Spec priority order, as it applies inside this feed: new launch
    detection (creates) first, then migrations (they feed exit /
    graduation handling), then anything else the socket sends (acks).
    Strategy evaluation and enrichment run downstream of persistence
    and keep their own, lower, priorities — see DATA_PROVIDER_AUDIT.md
    for the full five-level mapping.
    """
    tx_type = str(payload.get("txType") or "").lower()
    if tx_type == "create":
        return 0
    if tx_type in ("migrate", "migration", "complete"):
        return 1
    return 2


class PumpFunListener:
    """Detects new pump.fun token creations and stores them."""

    def __init__(
        self,
        manager: ProviderManager,
        session_factory=None,
        *,
        on_migration: Optional[Callable[[Any], None]] = None,
        idle_timeout_seconds: float = 180.0,
        reprobe_interval_seconds: float = 120.0,
        reprobe_probation_seconds: float = 20.0,
        queue_maxsize: int = 1000,
        delivery_health_interval_seconds: float = 60.0,
    ):
        self.manager = manager
        self.session_factory = session_factory or manager.session_factory
        # Migration messages received on the shared PumpPortal connection
        # are handed to the PumpSwap listener through this callback; when
        # no callback is set they are persisted directly.
        self.on_migration = on_migration
        # F-03: a PumpPortal connection that delivers no data for this
        # long is treated as dead (raise -> fallback/reconnect engages).
        # Data-pipeline programme (2026-11-26): the limit was 60 s and
        # misfired on healthy-but-quiet connections — pump.fun launch
        # flow is bursty, and live health rows showed the watchdog
        # tearing down the feed in ordinary lulls (e.g. 2026-11-26
        # 22:31:48 UTC), pushing creates onto the slower fallback.
        # 180 s of total silence across creates+migrations remains a
        # strong death signal; transport liveness is separately
        # covered by the websocket ping (20 s).
        self.idle_timeout_seconds = float(idle_timeout_seconds)
        # F-02: while the Solana fallback is engaged, PumpPortal is
        # re-probed on this interval; an attempt that is still running
        # and connected after the probation window replaces the
        # fallback as the primary feed.
        self.reprobe_interval_seconds = float(reprobe_interval_seconds)
        self.reprobe_probation_seconds = float(reprobe_probation_seconds)
        self.messages_received = 0
        self.last_message_monotonic: Optional[float] = None
        # Phase 3: the PumpPortal receive loop no longer persists
        # synchronously — payloads go through a BOUNDED priority queue
        # drained by a worker task, so a slow database write applies
        # backpressure to the socket instead of silently stalling the
        # feed (and one poisoned payload can never block delivery).
        self.queue_maxsize = int(queue_maxsize)
        # F-59: "ok" health for PumpPortal is re-asserted on actual
        # data delivery (throttled), not only at connect/subscribe.
        self.delivery_health_interval_seconds = float(
            delivery_health_interval_seconds)
        self._last_delivery_health_wall = 0.0
        self.stats = {
            "creates_captured": 0,
            "duplicates": 0,
            "migrations": 0,
            "pumpportal_connected": False,
            "fallback_active": False,
            "messages_received": 0,
            "last_message_monotonic": None,
            "payload_errors": 0,
            "reprobe_attempts": 0,
            "reprobe_successes": 0,
            "trade_logs_seen": 0,
            "queue_depth": 0,
            "queue_max_depth": 0,
            "queue_full_waits": 0,
            "queue_dropped_on_close": 0,
        }

    # ------------------------------------------------------------------
    # Message handling (synchronous; unit-testable without a network)
    # ------------------------------------------------------------------

    def handle_pumpportal_payload(
        self, payload: dict, *,
        provider_observation_time=None,
        local_processing_time=None,
    ) -> Optional[TokenCreated]:
        record = parse_pumpportal_message(
            payload,
            provider_observation_time=provider_observation_time,
            local_processing_time=local_processing_time,
        )
        if record is not None:
            if persist_token_created(self.session_factory, record):
                self.stats["creates_captured"] += 1
            else:
                self.stats["duplicates"] += 1
            return record
        migration = parse_pumpportal_migration(
            payload,
            provider_observation_time=provider_observation_time,
            local_processing_time=local_processing_time,
        )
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

    def _note_message(self) -> None:
        """Record a received raw message (F-03 stats / watchdog).

        F-59: PumpPortal "ok" health is re-asserted here — on actual
        data DELIVERY, throttled to one row per
        ``delivery_health_interval_seconds`` — instead of resting on
        the connect/subscribe rows alone. A connected-but-silent
        socket therefore stops producing fresh "ok" rows and the
        dashboard's staleness rule reads it as an outage (the 60 s
        idle watchdog also tears the connection down)."""
        now = time.monotonic()
        self.messages_received += 1
        self.last_message_monotonic = now
        self.stats["messages_received"] = self.messages_received
        self.stats["last_message_monotonic"] = now
        wall = time.time()
        if wall - self._last_delivery_health_wall >= (
                self.delivery_health_interval_seconds):
            self._last_delivery_health_wall = wall
            self.manager.record_success(
                "pumpportal",
                f"data flowing: {self.messages_received} messages "
                f"delivered on the live connection")

    async def _queue_worker(self, queue: "asyncio.PriorityQueue") -> None:
        """Drain the ingestion queue: parse-out persistence + handling.

        Runs as its own task so database latency never blocks the
        websocket receive loop. F-25 isolation lives here now: one bad
        payload is counted and skipped, never fatal to the feed.

        Handlers that accept the Phase 3 provenance timestamps receive
        them; a legacy single-argument handler (older tests/doubles)
        is called with the payload alone.
        """
        import inspect

        try:
            params = inspect.signature(
                self.handle_pumpportal_payload).parameters
            accepts_times = (
                "provider_observation_time" in params
                or any(p.kind == inspect.Parameter.VAR_KEYWORD
                       for p in params.values()))
        except (TypeError, ValueError):
            accepts_times = True
        while True:
            _prio, _seq, payload, receipt_time = await queue.get()
            try:
                try:
                    if accepts_times:
                        self.handle_pumpportal_payload(
                            payload,
                            provider_observation_time=receipt_time,
                            local_processing_time=utcnow(),
                        )
                    else:
                        self.handle_pumpportal_payload(payload)
                except Exception:
                    self.stats["payload_errors"] += 1
                    log.exception(
                        "PumpPortal payload handling failed; "
                        "continuing with the next message")
            finally:
                queue.task_done()
                self.stats["queue_depth"] = queue.qsize()

    async def _run_pumpportal_once(self, stop_event: asyncio.Event) -> None:
        ws = await self.manager.open_pumpportal()
        self.stats["pumpportal_connected"] = True
        # Phase 3: bounded priority queue between socket and storage.
        # When the queue is full the receive loop WAITS (backpressure)
        # instead of dropping events or buffering without limit.
        queue: asyncio.PriorityQueue = asyncio.PriorityQueue(
            maxsize=self.queue_maxsize)
        worker = asyncio.ensure_future(self._queue_worker(queue))
        seq = 0
        try:
            await ws.send(json.dumps({"method": "subscribeNewToken"}))
            await ws.send(json.dumps({"method": "subscribeMigration"}))
            self.manager.record_success(
                "pumpportal", "subscribed: subscribeNewToken + subscribeMigration"
            )
            last_message = time.monotonic()
            while not stop_event.is_set():
                # F-03 idle-data watchdog: a connection that stays open
                # but delivers nothing is dead weight — raise so the
                # fallback/reconnect path engages instead of the feed
                # silently going stale.
                idle_for = time.monotonic() - last_message
                remaining = self.idle_timeout_seconds - idle_for
                if remaining <= 0:
                    raise ConnectionError(
                        f"PumpPortal idle: no data for "
                        f"{self.idle_timeout_seconds}s"
                    )
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=min(5.0, remaining))
                except asyncio.TimeoutError:
                    continue
                last_message = time.monotonic()
                self._note_message()
                receipt_time = utcnow()
                try:
                    payload = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if isinstance(payload, dict):
                    if queue.full():
                        self.stats["queue_full_waits"] += 1
                    seq += 1
                    await queue.put(
                        (payload_priority(payload), seq, payload,
                         receipt_time))
                    self.stats["queue_depth"] = queue.qsize()
                    if queue.qsize() > self.stats["queue_max_depth"]:
                        self.stats["queue_max_depth"] = queue.qsize()
        finally:
            # Drain what was accepted before the connection ends, so a
            # reconnect never silently loses received events; whatever
            # cannot drain in the window is counted, not hidden. A
            # cancellation (shutdown / reprobe discard) abandons the
            # drain but must never skip releasing the connection.
            cancelled = False
            try:
                await asyncio.wait_for(queue.join(), timeout=5.0)
            except asyncio.TimeoutError:
                self.stats["queue_dropped_on_close"] += queue.qsize()
                log.warning(
                    "PumpPortal close: %d queued payloads undrained",
                    queue.qsize())
            except asyncio.CancelledError:
                cancelled = True
            worker.cancel()
            try:
                await worker
            except BaseException:
                pass
            self.stats["queue_depth"] = queue.qsize()
            self.stats["pumpportal_connected"] = False
            try:
                await self.manager.close_pumpportal()
            except asyncio.CancelledError:
                cancelled = True
            if cancelled:
                raise asyncio.CancelledError()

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
                        # F-25: one bad notification must not tear down
                        # the fallback feed — log it, count it, move on.
                        try:
                            stub = parse_solana_logs_notification(payload)
                            if stub is None:
                                # Phase 3 prototype: this same free
                                # stream carries every pump.fun trade
                                # as a log notification. Trades are
                                # COUNTED (evidence the stream exists
                                # and its volume) but never attributed:
                                # the notification names no mint and no
                                # trader. See DATA_PROVIDER_AUDIT.md.
                                _value = (payload.get("params") or {}).get(
                                    "result", {}).get("value") or {}
                                if is_pump_trade_logs(_value.get("logs")):
                                    self.stats["trade_logs_seen"] += 1
                                continue
                            record = stub
                            tx = await self._fetch_transaction(
                                client, stub.signature)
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
                            # Even when the tx fetch fails, the raw event
                            # is stored (mint stays None — never guessed).
                            if persist_token_created(
                                    self.session_factory, record):
                                self.stats["creates_captured"] += 1
                            else:
                                self.stats["duplicates"] += 1
                        except Exception:
                            self.stats["payload_errors"] += 1
                            log.exception(
                                "solana fallback notification handling "
                                "failed; continuing with the next message")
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
                adopted_exc = await self._run_fallback_with_reprobe(stop_event)
                if adopted_exc is not None:
                    self._record_adopted_failure(adopted_exc)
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
                adopted_exc = await self._run_fallback_with_reprobe(stop_event)
                if adopted_exc is not None:
                    self._record_adopted_failure(adopted_exc)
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

    def _record_adopted_failure(self, exc: BaseException) -> None:
        """Record the failure of a re-probed PumpPortal connection that
        had been adopted as the primary (same wording as a primary
        failure, minus the fallback engagement that already happened)."""
        if isinstance(exc, PumpPortalAlreadyConnected):
            log.warning("PumpPortal slot busy (%s); using fallback", exc)
            self.manager.record_outage("pumpportal", str(exc))
            return
        log.warning("adopted PumpPortal connection ended (%s)", exc)
        self.manager.record_outage(
            "pumpportal",
            f"unavailable, fallback engaged: {type(exc).__name__}: {exc}",
        )

    @staticmethod
    async def _wait_first(tasks, timeout: float):
        """asyncio.wait over ``tasks`` plus a stop waiter is created by
        the caller; this helper just centralises the wait/cleanup."""
        return await asyncio.wait(
            set(tasks), timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED)

    @staticmethod
    async def _cancel_and_reap(task) -> None:
        """Cancel a task (if running) and retrieve its outcome so no
        orphan task or unretrieved exception is left behind."""
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _run_fallback_with_reprobe(
        self, stop_event: asyncio.Event,
    ) -> Optional[BaseException]:
        """Run the Solana fallback while periodically re-probing
        PumpPortal (F-02).

        The fallback runs as a task. Every ``reprobe_interval_seconds``
        a PumpPortal attempt starts as a task; if it is still running
        after ``reprobe_probation_seconds`` AND reports connected, the
        fallback is cancelled and the attempt is adopted as the
        primary — this method then awaits it and returns its exception
        (None when it ended cleanly / on stop). An attempt that fails
        or returns inside the probation window is discarded and the
        fallback keeps running. When the fallback itself ends (its
        failure is recorded by :meth:`_run_fallback_safely`, exactly as
        before), this returns None so the caller falls through to the
        usual backoff-then-retry-PumpPortal flow.
        """
        fallback_task = asyncio.ensure_future(
            self._run_fallback_safely(stop_event))
        attempt_task: Optional[asyncio.Task] = None
        stop_task: Optional[asyncio.Task] = None
        try:
            while not stop_event.is_set() and not fallback_task.done():
                # Wait one reprobe interval, the fallback ending, or a
                # stop request — whichever comes first.
                stop_task = asyncio.ensure_future(stop_event.wait())
                try:
                    await self._wait_first(
                        {fallback_task, stop_task},
                        timeout=self.reprobe_interval_seconds)
                finally:
                    await self._cancel_and_reap(stop_task)
                    stop_task = None
                if stop_event.is_set() or fallback_task.done():
                    break

                # Re-probe PumpPortal (single-slot guard in the manager
                # stays authoritative — never two connections).
                self.stats["reprobe_attempts"] += 1
                attempt_task = asyncio.ensure_future(
                    self._run_pumpportal_once(stop_event))
                stop_task = asyncio.ensure_future(stop_event.wait())
                try:
                    await self._wait_first(
                        {attempt_task, fallback_task, stop_task},
                        timeout=self.reprobe_probation_seconds)
                finally:
                    await self._cancel_and_reap(stop_task)
                    stop_task = None

                if attempt_task.done():
                    # Failed/returned inside probation: discard it and
                    # keep the fallback running.
                    if not attempt_task.cancelled():
                        attempt_task.exception()  # retrieve, do not raise
                    attempt_task = None
                    continue
                if fallback_task.done() or stop_event.is_set():
                    break
                if not self.stats.get("pumpportal_connected"):
                    # Still not connected after probation (e.g. a hung
                    # connect): discard the attempt rather than leave a
                    # second would-be connection lingering.
                    await self._cancel_and_reap(attempt_task)
                    attempt_task = None
                    continue

                # Probation passed and PumpPortal is connected: adopt
                # the attempt as the primary feed.
                self.stats["reprobe_successes"] += 1
                await self._cancel_and_reap(fallback_task)
                try:
                    await attempt_task
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    return exc
                attempt_task = None
                return None
            return None
        finally:
            # No orphan tasks on any path (stop, fallback failure,
            # adoption, or cancellation of this coroutine itself).
            await self._cancel_and_reap(stop_task)
            await self._cancel_and_reap(attempt_task)
            await self._cancel_and_reap(fallback_task)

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
