"""Real-time bonding-curve state stream (data-pipeline programme).

WHY THIS MODULE EXISTS
----------------------
Until 2026-11-26 the only market-data input to the paper runner was
the DexScreener HTTP poller: a 60 s inter-cycle sleep plus ~14 s of
sequential per-mint fetches — a measured median observation gap of
74 s for open positions (see DATA_PIPELINE_ROOT_CAUSE.md). No
streaming path fed market state at all: PumpPortal's trade
subscriptions are metered and API-key/funded-wallet gated (official
fees page, effective 2026-05-01), so they are excluded by the
paper-only / $0 rules.

The free real-time source that was always available is the standard
Solana websocket ``accountSubscribe`` on the **bonding-curve
account** of each tracked mint. That account *is* the curve state:
every buy and sell rewrites it, and the notification carries the full
account, which decodes to the exact post-trade reserves — no
per-trade RPC calls, no polling interval anywhere in the path.

TRANSPORT: one websocket to the Solana public RPC endpoint
(``ProviderManager.solana_ws_url``), via the existing proxy-aware
``connect_websocket``. Documented public limits (solana.com cluster
docs): 100 req/10 s per IP, 40 concurrent connections — one
connection with a self-capped subscription set (default 150) sits
far inside them. Commitment is ``processed`` with a per-mint slot
ordering guard: a stale or reordered notification never moves state
backwards. Liveness is the websocket protocol ping (20 s); there is
deliberately NO data-idle watchdog — a quiet token is legitimately
silent, and the PumpPortal F-03 experience showed data-idle
teardowns misfiring on healthy connections.

DECODE: the pump.fun BondingCurve account layout (Anchor):
8-byte discriminator ``sha256("account:BondingCurve")[:8]``, then
``virtual_token_reserves`` u64, ``virtual_sol_reserves`` u64,
``real_token_reserves`` u64, ``real_sol_reserves`` u64,
``token_total_supply`` u64, ``complete`` bool (newer accounts append
creator and further fields; only the first 49 bytes are read).
Verified against live chain data before deployment
(2026-11-26): decoded ``token_total_supply`` was exactly 10**15 and
``virtual - real`` token reserves exactly 279,900,000 — the known
constant virtual/real offset — and virtual SOL was >= the mint's
create-payload value. Units convert lamports -> SOL (1e9) and token
base units -> whole tokens (1e6, pump.fun uses 6 decimals).
Pre-deployment probing of 60+ live accounts also found two anomaly
classes, handled by the plausibility envelope at the offer gate
(``plausible_curve_state``): mayhem-mode curves legitimately drain
virtual SOL toward zero as the mayhem agent sells its second
billion tokens in, while a minority of never-traded classic
accounts carry an impossible virtual-SOL value from creation and
are rejected (the mint stays on the DexScreener poller).

PROVENANCE: every applied update is persisted to
``curve_state_updates`` with source ``solana_rpc_ws`` and data class
CONFIRMED (chain state read directly), stamped with slot and local
receipt time — the Phase 3 provenance rules, kept.

PAPER TRADING ONLY: read-only subscription; no wallet, no signing,
no transaction submission anywhere in this module.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import struct
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from backend.database.schema import CurveStateUpdate
from execution.bonding_curve_simulator import CurveState
from ingestion.data_classification import CONFIRMED
from ingestion.provider_manager import (
    backoff_delay, connect_websocket, make_http_client,
)
from ingestion.transaction_parser import SOURCE_SOLANA_WS

log = logging.getLogger(__name__)

LAMPORTS_PER_SOL = 1_000_000_000
TOKEN_BASE_UNITS = 1_000_000  # pump.fun tokens use 6 decimals

BONDING_CURVE_DISCRIMINATOR = hashlib.sha256(
    b"account:BondingCurve").digest()[:8]
# discriminator(8) + 5 x u64(40) + complete bool(1)
_MIN_ACCOUNT_LEN = 49


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def decode_bonding_curve_account(data: bytes) -> Optional[dict]:
    """Decode a pump.fun BondingCurve account's reserve fields.

    Returns None for anything that is not a bonding-curve account
    (wrong length or discriminator) — never a guessed state.
    """
    if not data or len(data) < _MIN_ACCOUNT_LEN:
        return None
    if data[:8] != BONDING_CURVE_DISCRIMINATOR:
        return None
    (virtual_tokens_raw, virtual_sol_raw, real_tokens_raw,
     _real_sol_raw, total_supply_raw) = struct.unpack_from("<QQQQQ", data, 8)
    return {
        "virtual_sol": virtual_sol_raw / LAMPORTS_PER_SOL,
        "virtual_tokens": virtual_tokens_raw / TOKEN_BASE_UNITS,
        "real_tokens_remaining": real_tokens_raw / TOKEN_BASE_UNITS,
        "total_supply": total_supply_raw / TOKEN_BASE_UNITS,
        "complete": data[48] != 0,
    }


# Plausibility envelope for a decoded state, established empirically
# against 60+ live accounts on 2026-11-26 (DATA_PIPELINE_ROOT_CAUSE.md
# section 6): every sampled account satisfied the total-supply and
# reserve-offset invariants exactly. The virtual-SOL band differs by
# token class. A classic curve launches at 30 SOL virtual and
# graduates near ~115 SOL, and its virtual token reserves can never
# exceed the launch figure. A mayhem-mode curve carries a second
# billion tokens that the mayhem agent sells into the curve, so
# virtual SOL can legitimately be drained toward zero and virtual
# token reserves can approach ~2.073B — sub-30 SOL values observed
# live (0.05–15 SOL) were all mayhem tokens and decode correctly.
# Separately, a minority of never-traded CLASSIC accounts carry an
# out-of-band value in the virtual-SOL field from creation (75,806
# and 144,198 SOL observed on accounts whose token reserves sit at
# pristine launch state and which have exactly one lifetime
# signature — the create). Those states are rejected at the offer
# gate so a corrupt mark can never reach exit pricing; the mint
# simply stays on the DexScreener poller, as before this stream.
EXPECTED_TOTAL_SUPPLY = 1_000_000_000.0
EXPECTED_RESERVE_OFFSET_TOKENS = 279_900_000.0
CLASSIC_MAX_VIRTUAL_TOKENS = 1_074_000_000.0
MAYHEM_MAX_VIRTUAL_TOKENS = 2_080_000_000.0
MAX_VIRTUAL_SOL = 130.0
CLASSIC_MIN_VIRTUAL_SOL = 25.0


def plausible_curve_state(decoded: dict, *, mayhem: bool) -> bool:
    """True when a decoded state is structurally a usable curve state
    for its token class (see the envelope note above)."""
    if decoded.get("total_supply") != EXPECTED_TOTAL_SUPPLY:
        return False
    offset = decoded["virtual_tokens"] - decoded["real_tokens_remaining"]
    if abs(offset - EXPECTED_RESERVE_OFFSET_TOKENS) > 1.0:
        return False
    if decoded["virtual_sol"] > MAX_VIRTUAL_SOL:
        return False
    if mayhem:
        return decoded["virtual_tokens"] <= MAYHEM_MAX_VIRTUAL_TOKENS
    return (
        decoded["virtual_sol"] >= CLASSIC_MIN_VIRTUAL_SOL
        and decoded["virtual_tokens"] <= CLASSIC_MAX_VIRTUAL_TOKENS
    )


def curve_state_from_decoded(decoded: dict) -> CurveState:
    """Exact chain reserves -> the simulator's CurveState."""
    return CurveState(
        virtual_sol=float(decoded["virtual_sol"]),
        virtual_tokens=float(decoded["virtual_tokens"]),
        real_tokens_remaining=float(decoded["real_tokens_remaining"]),
    )


def decode_multiple_accounts(body: dict, accounts: list) -> list:
    """Parse a ``getMultipleAccounts`` response into
    ``(account, decoded, slot)`` triples (undecodable/missing
    accounts skipped). Pure function — unit-tested without a network.
    """
    result = (body or {}).get("result") or {}
    slot = (result.get("context") or {}).get("slot")
    values = result.get("value") or []
    out = []
    for account, value in zip(accounts, values):
        if not isinstance(value, dict):
            continue
        data_field = value.get("data")
        if not (isinstance(data_field, (list, tuple)) and data_field):
            continue
        try:
            raw = base64.b64decode(data_field[0])
        except (ValueError, TypeError):
            continue
        decoded = decode_bonding_curve_account(raw)
        if decoded is not None:
            out.append((account, decoded, slot))
    return out


class CurveStream:
    """accountSubscribe stream over tracked bonding-curve accounts.

    ``desired_provider`` is a zero-arg callable returning an ordered
    ``{mint: bonding_curve_account}`` mapping (highest priority
    first); it is consulted on every reconcile tick and the set is
    diffed against live subscriptions. ``on_update`` is a sync
    callable ``(mint, CurveState, slot, received_at, complete)``
    invoked by the applier for each applied (persisted) update.
    """

    def __init__(
        self,
        manager,
        session_factory=None,
        on_update: Optional[Callable] = None,
        *,
        desired_provider: Optional[Callable[[], dict]] = None,
        mayhem_provider: Optional[Callable[[], dict]] = None,
        max_subscriptions: int = 150,
        commitment: str = "processed",
        reconcile_interval_seconds: float = 10.0,
        apply_interval_seconds: float = 0.1,
        delivery_health_interval_seconds: float = 60.0,
    ):
        self.manager = manager
        self.session_factory = session_factory or manager.session_factory
        self.on_update = on_update
        self.desired_provider = desired_provider
        self.mayhem_provider = mayhem_provider
        # mint -> is_mayhem_mode, refreshed at reconcile/sync time;
        # an unknown mint defaults to the strict classic envelope.
        self._mayhem_by_mint: dict[str, bool] = {}
        self.max_subscriptions = int(max_subscriptions)
        self.commitment = commitment
        self.reconcile_interval_seconds = float(reconcile_interval_seconds)
        self.apply_interval_seconds = float(apply_interval_seconds)
        self.delivery_health_interval_seconds = float(
            delivery_health_interval_seconds)
        self._desired_static: dict[str, str] = {}
        # Connection-scoped subscription bookkeeping.
        self._accounts: dict[str, dict] = {}   # account -> {mint, sub_id, req_id}
        self._by_sub: dict[int, str] = {}      # sub_id -> account
        self._pending_reqs: dict[int, str] = {}  # request id -> account
        self._req_counter = 0
        # Latest unapplied update per mint (state snapshots coalesce:
        # a newer slot replaces a pending older one — nothing is lost
        # that a later notification would not supersede anyway).
        self._pending: dict[str, tuple] = {}
        self._last_slot: dict[str, int] = {}
        self._last_delivery_health_wall = 0.0
        self.stats = {
            "connections": 0,
            "reconnects": 0,
            "updates_received": 0,
            "updates_applied": 0,
            "out_of_order_dropped": 0,
            "rejected_implausible": 0,
            "decode_errors": 0,
            "subscribe_errors": 0,
            "persist_errors": 0,
            "callback_errors": 0,
            "initial_sync_updates": 0,
            "initial_sync_errors": 0,
            "active_subscriptions": 0,
            "last_update_at": None,
        }

    # ------------------------------------------------------------------
    # Desired set
    # ------------------------------------------------------------------

    def set_desired(self, mapping: dict) -> None:
        """Directly set the desired {mint: account} mapping (used
        when no desired_provider callable was supplied)."""
        self._desired_static = dict(mapping or {})

    def set_mayhem_flags(self, mapping: dict) -> None:
        """Directly set {mint: is_mayhem_mode} flags (used when no
        mayhem_provider callable was supplied)."""
        self._mayhem_by_mint = {
            mint: bool(flag) for mint, flag in (mapping or {}).items()}

    def _refresh_mayhem(self) -> None:
        if self.mayhem_provider is None:
            return
        try:
            flags = self.mayhem_provider() or {}
        except Exception:
            log.exception("curve stream mayhem_provider failed; "
                          "keeping previous flags")
            return
        self._mayhem_by_mint = {
            mint: bool(flag) for mint, flag in flags.items()}

    def _current_desired(self) -> dict:
        if self.desired_provider is not None:
            try:
                desired = dict(self.desired_provider() or {})
            except Exception:
                log.exception("curve stream desired_provider failed; "
                              "keeping previous subscriptions")
                return {info["mint"]: account
                        for account, info in self._accounts.items()}
        else:
            desired = dict(self._desired_static)
        if len(desired) > self.max_subscriptions:
            desired = dict(list(desired.items())[: self.max_subscriptions])
        return desired

    # ------------------------------------------------------------------
    # Message handling (synchronous; unit-testable without a network)
    # ------------------------------------------------------------------

    def handle_message(self, msg: dict, *,
                       received_at: Optional[datetime] = None) -> bool:
        """Route one websocket message. True when it was consumed."""
        if not isinstance(msg, dict):
            return False
        # Subscription confirmation / error for one of our requests.
        req_id = msg.get("id")
        if req_id is not None and req_id in self._pending_reqs:
            account = self._pending_reqs.pop(req_id)
            info = self._accounts.get(account)
            if "error" in msg:
                self.stats["subscribe_errors"] += 1
                log.warning("curve stream subscribe failed for %s: %s",
                            account, msg.get("error"))
                self._accounts.pop(account, None)
                return True
            result = msg.get("result")
            if info is not None and isinstance(result, int):
                info["sub_id"] = result
                info["req_id"] = None
                self._by_sub[result] = account
                self.stats["active_subscriptions"] = len(self._by_sub)
            return True
        if msg.get("method") != "accountNotification":
            return False
        params = msg.get("params") or {}
        sub_id = params.get("subscription")
        account = self._by_sub.get(sub_id)
        if account is None:
            return False
        info = self._accounts.get(account)
        if info is None:
            return False
        result = params.get("result") or {}
        value = result.get("value") or {}
        data_field = value.get("data")
        raw: Optional[bytes] = None
        if isinstance(data_field, (list, tuple)) and data_field:
            try:
                raw = base64.b64decode(data_field[0])
            except (ValueError, TypeError):
                raw = None
        decoded = decode_bonding_curve_account(raw) if raw else None
        if decoded is None:
            self.stats["decode_errors"] += 1
            return True
        slot = (result.get("context") or {}).get("slot")
        self._offer(info["mint"], account, decoded, slot,
                    received_at or utcnow())
        return True

    def _offer(self, mint: str, account: str, decoded: dict,
               slot: Optional[int], received_at: datetime) -> bool:
        """Queue one decoded state for application, slot-ordered.

        Shared by the notification path and the initial sync: at
        ``processed`` commitment a notification can arrive reordered,
        and a ``confirmed`` sync snapshot can be older than a
        processed update already applied — in both cases the guard
        below never lets a mint's state move backwards.

        The plausibility gate runs first: a structurally impossible
        state for the mint's token class (see plausible_curve_state)
        is counted and dropped without consuming the slot guard, so
        a corrupt mark can never reach state or exit pricing.
        """
        if not plausible_curve_state(
                decoded, mayhem=self._mayhem_by_mint.get(mint, False)):
            self.stats["rejected_implausible"] += 1
            return False
        if slot is not None:
            last = self._last_slot.get(mint)
            if last is not None and slot <= last:
                self.stats["out_of_order_dropped"] += 1
                return False
            self._last_slot[mint] = slot
        self._pending[mint] = (account, decoded, slot, received_at)
        self.stats["updates_received"] += 1
        self.stats["last_update_at"] = received_at.isoformat()
        self._note_delivery()
        return True

    def _note_delivery(self) -> None:
        """F-59 pattern: provider 'ok' health is re-asserted on actual
        data delivery, throttled — not on connect alone."""
        wall = time.time()
        if wall - self._last_delivery_health_wall >= (
                self.delivery_health_interval_seconds):
            self._last_delivery_health_wall = wall
            try:
                self.manager.record_success(
                    "solana_public_rpc",
                    f"curve stream delivering: {self.stats['updates_received']} "
                    f"account updates over {len(self._by_sub)} subscriptions")
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Applying updates: persist (provenance) + downstream callback
    # ------------------------------------------------------------------

    def _persist(self, mint: str, account: str, state: CurveState,
                 slot: Optional[int], received_at: datetime,
                 complete: bool) -> None:
        session = self.session_factory()
        try:
            session.add(CurveStateUpdate(
                mint=mint, account=account, slot=slot,
                virtual_sol=state.virtual_sol,
                virtual_tokens=state.virtual_tokens,
                real_tokens_remaining=state.real_tokens_remaining,
                spot_price_sol=state.spot_price,
                complete=1 if complete else 0,
                source=SOURCE_SOLANA_WS, data_class=CONFIRMED,
                received_at=received_at,
            ))
            session.commit()
        except Exception:
            session.rollback()
            self.stats["persist_errors"] += 1
            log.exception("curve update persist failed for %s", mint)
        finally:
            session.close()

    def drain_pending(self) -> int:
        """Apply every pending update (persist + callback). Returns
        the number applied. Called by the applier loop; also directly
        callable in tests."""
        applied = 0
        while self._pending:
            mint, (account, decoded, slot, received_at) = (
                self._pending.popitem())
            state = curve_state_from_decoded(decoded)
            self._persist(mint, account, state, slot, received_at,
                          bool(decoded["complete"]))
            self.stats["updates_applied"] += 1
            applied += 1
            if self.on_update is not None:
                try:
                    self.on_update(mint, state, slot, received_at,
                                   bool(decoded["complete"]))
                except Exception:
                    self.stats["callback_errors"] += 1
                    log.exception("curve stream on_update failed for %s",
                                  mint)
        return applied

    async def _applier_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                self.drain_pending()
            except Exception:
                log.exception("curve stream applier failed; continuing")
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=self.apply_interval_seconds)
            except asyncio.TimeoutError:
                pass
        self.drain_pending()  # final flush on shutdown

    # ------------------------------------------------------------------
    # Subscription management
    # ------------------------------------------------------------------

    def _next_req_id(self) -> int:
        self._req_counter += 1
        return self._req_counter

    async def _reconcile(self, ws) -> None:
        """Diff the desired set against live subscriptions."""
        self._refresh_mayhem()
        desired = self._current_desired()
        desired_accounts = {account: mint for mint, account in desired.items()}
        # Unsubscribe accounts no longer desired.
        for account in list(self._accounts):
            if account in desired_accounts:
                continue
            info = self._accounts.pop(account)
            sub_id = info.get("sub_id")
            if sub_id is not None:
                self._by_sub.pop(sub_id, None)
                try:
                    await ws.send(json.dumps({
                        "jsonrpc": "2.0", "id": self._next_req_id(),
                        "method": "accountUnsubscribe",
                        "params": [sub_id],
                    }))
                except Exception:
                    pass  # connection is dying anyway; state resets
            self.stats["active_subscriptions"] = len(self._by_sub)
        # Subscribe newly desired accounts.
        for mint, account in desired.items():
            if account in self._accounts:
                self._accounts[account]["mint"] = mint
                continue
            req_id = self._next_req_id()
            self._accounts[account] = {
                "mint": mint, "sub_id": None, "req_id": req_id}
            self._pending_reqs[req_id] = account
            await ws.send(json.dumps({
                "jsonrpc": "2.0", "id": req_id,
                "method": "accountSubscribe",
                "params": [account, {
                    "encoding": "base64",
                    "commitment": self.commitment,
                }],
            }))

    def _reset_connection_state(self) -> None:
        self._accounts.clear()
        self._by_sub.clear()
        self._pending_reqs.clear()
        self.stats["active_subscriptions"] = 0

    async def _initial_sync(self) -> None:
        """Fetch current reserves for every desired account once per
        connection (``getMultipleAccounts``, <=100 accounts per call,
        Shyft HTTP when configured else the public endpoint).

        Without this, a quiet token's state would wait for its next
        trade after every (re)connect; with it, open positions hold
        exact chain marks from startup. Offers pass through the same
        slot guard as notifications, so a sync snapshot can never
        overwrite a fresher streamed update. Failures are counted and
        logged — the stream itself is unaffected.
        """
        self._refresh_mayhem()
        desired = self._current_desired()
        if not desired:
            return
        mint_by_account = {account: mint for mint, account in desired.items()}
        accounts = list(mint_by_account)
        url = (getattr(self.manager, "shyft_rpc_url", None)
               or self.manager.solana_http_url)
        try:
            async with make_http_client() as client:
                for start in range(0, len(accounts), 100):
                    chunk = accounts[start:start + 100]
                    resp = await client.post(url, json={
                        "jsonrpc": "2.0", "id": 1,
                        "method": "getMultipleAccounts",
                        "params": [chunk, {
                            "encoding": "base64",
                            "commitment": "confirmed",
                        }],
                    }, timeout=20.0)
                    resp.raise_for_status()
                    received_at = utcnow()
                    for account, decoded, slot in decode_multiple_accounts(
                            resp.json(), chunk):
                        if self._offer(mint_by_account[account], account,
                                       decoded, slot, received_at):
                            self.stats["initial_sync_updates"] += 1
        except Exception as exc:
            self.stats["initial_sync_errors"] += 1
            log.warning("curve stream initial sync failed: %s", exc)

    # ------------------------------------------------------------------
    # Connection loop (reconnect + resubscribe, existing backoff helper)
    # ------------------------------------------------------------------

    async def _run_once(self, stop_event: asyncio.Event) -> None:
        ws = await connect_websocket(
            self.manager.solana_ws_url, ping_interval=20,
            close_timeout=5, open_timeout=20,
        )
        self._reset_connection_state()
        self.stats["connections"] += 1
        self.manager.record_success(
            "solana_public_rpc",
            "curve stream connected (accountSubscribe on bonding curves)")
        applier = asyncio.ensure_future(self._applier_loop(stop_event))
        sync_task = asyncio.ensure_future(self._initial_sync())
        try:
            await self._reconcile(ws)
            while not stop_event.is_set():
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=self.reconcile_interval_seconds)
                except asyncio.TimeoutError:
                    await self._reconcile(ws)
                    continue
                received_at = utcnow()
                try:
                    msg = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if isinstance(msg, dict):
                    self.handle_message(msg, received_at=received_at)
        finally:
            sync_task.cancel()
            applier.cancel()
            for task in (sync_task, applier):
                try:
                    await task
                except BaseException:
                    pass
            self._reset_connection_state()
            try:
                await ws.close()
            except Exception:
                pass

    async def run(self, stop_event: asyncio.Event) -> None:
        """Run the stream until stopped; reconnect with backoff and
        resubscribe everything (account state self-heals: the next
        notification after a gap carries full current reserves)."""
        attempt = 0
        while not stop_event.is_set():
            try:
                await self._run_once(stop_event)
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats["reconnects"] += 1
                log.warning("curve stream connection failed: %s", exc)
                self.manager.record_outage(
                    "solana_public_rpc",
                    f"curve stream: {type(exc).__name__}: {exc}")
            if stop_event.is_set():
                break
            delay = backoff_delay(attempt, cap=60.0)
            attempt += 1
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    def stats_snapshot(self) -> dict:
        return {"enabled": True, **self.stats}
