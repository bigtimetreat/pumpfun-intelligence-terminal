"""On-chain enrichment collector (Phase 3 data supply).

The eight-layer auditor reads AuthoritySnapshot / HolderSnapshot /
LiquiditySnapshot / BundleObservation rows — but in the original build
NOTHING ever wrote them, so every audit check for every live token
returned UNKNOWN. This collector supplies the missing data over HTTP
JSON-RPC (free tiers, read-only calls, via the provider manager's
proxy-aware HTTP client).

ROUND-3 — SHYFT PRIMARY. When ``SHYFT_RPC_URL`` is configured (key in
.env only), every enrichment RPC goes to Shyft first (free+ plan:
10 req/s, HTTP only — the websockets stay on PumpPortal / the public
endpoint), paced at ~6-7 req/s, with the public endpoint as fallback.
A Shyft failure does NOT trip the shared limiter's lockout (that
signal belongs to the public endpoint and would block the fallback);
instead Shyft is suspended collector-side (60 s, doubling to 15 min)
and the call falls through to the public endpoint.

ROUND-2 REDESIGN — pacing under a hostile rate limit. The public RPC
rate-limits this machine's shared egress IP hard: bursts from OTHER
tenants of the same egress keep the per-method budget near zero for
minutes at a time, then windows open briefly (measured live: a single
200 followed by 429s even at 30 s spacing; at other times several
calls in a row succeed). The collector is therefore built to be
patient and opportunistic rather than merely "polite":

* EVERY call goes through one shared :class:`RpcRateLimiter`:
  token-bucket pacing starting at 1 request / 2 s, and — decisively —
  a LOCKOUT on 429: consecutive rate-limit responses back the whole
  collector off for 45 s, 90 s, 180 s ... up to 15 min, during which
  calls fail fast instead of hammering the closed window. A success
  clears the lockout and relaxes the interval toward the floor.
* Work is STAGED and banked incrementally, so one open window is never
  wasted: (A) authority snapshots for up to 10 mints from ONE batched
  ``getMultipleAccounts`` call, stored immediately; (B) holder data
  (largest accounts + delegation evidence + developer holdings) for
  one mint at a time; (C) create-transaction backfill (slot, block
  time, creator's measured initial buy); (D) the launch-window bundle
  measurement. The auditor re-runs after every stage that lands.
* The queue is PRIORITIZED at every stage: tokens with open paper
  positions first, then the newest scanner tokens.
* A liquidity snapshot is derived from the runner's published
  reconstructed market state (no RPC cost): the observed curve/pool
  balance only — locked/burned stays unclaimed, so the auditor's
  liquidity layer reports WARNING, never a fabricated PASS.
* The bundle pass measures the launch window only when it is
  obtainable: ``getSignaturesForAddress`` must contain the create
  signature (otherwise the token is left unmeasured and the dashboard
  says "n/a (free data)"), and same-slot transactions are aggregated
  from their token-balance deltas. Nothing is estimated beyond what
  those transactions actually show.

Anything the RPC does not return is left unwritten — the corresponding
check stays UNKNOWN, never a fabricated PASS.

PAPER TRADING ONLY: read-only RPC observation; no wallet, no signing.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

import httpx

from backend.database.schema import (
    AuthoritySnapshot, BundleObservation, FeatureSnapshot, HolderSnapshot,
    LiquiditySnapshot, MarketStateSnapshot, PaperPosition, Token,
)
from ingestion.provider_manager import ProviderManager, make_http_client

log = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Pure parsing / aggregation helpers (unit-tested offline)
# ----------------------------------------------------------------------

def parse_mint_info(info: dict) -> Optional[dict]:
    """Extract authority/supply facts from a jsonParsed mint info dict.

    ``supply`` in the parsed mint info is in RAW base units; ``supply_ui``
    is the human-unit supply (raw / 10**decimals) that uiAmount figures
    from getTokenLargestAccounts must be divided by. (Round-1 code
    divided uiAmounts by the raw supply, understating every percentage
    by 10**decimals — invisible only because enrichment never landed.)

    Returns None when the parsed info is missing or malformed — callers
    must treat that as "unknown", never as revoked.
    """
    if not isinstance(info, dict):
        return None
    try:
        supply = float(info.get("supply"))
    except (TypeError, ValueError):
        return None
    if supply <= 0:
        return None

    def _authority(value):
        # jsonParsed encodes a revoked/absent authority as null.
        return "revoked" if value is None else "active"

    decimals = info.get("decimals")
    supply_ui = None
    if isinstance(decimals, int) and decimals >= 0:
        supply_ui = supply / (10 ** decimals)
    return {
        "mint_authority": _authority(info.get("mintAuthority")),
        "freeze_authority": _authority(info.get("freezeAuthority")),
        "supply": supply,
        "supply_ui": supply_ui,
        "decimals": decimals,
    }


def top10_concentration_pct(largest: list, supply_ui: float) -> Optional[float]:
    """Top-10 share of supply (%) from getTokenLargestAccounts entries.

    ``supply_ui`` must be the UI-unit supply (see parse_mint_info)."""
    amounts = []
    for entry in largest or []:
        try:
            amounts.append(float(entry.get("uiAmount")))
        except (TypeError, ValueError, AttributeError):
            continue
    if not amounts or not supply_ui:
        return None
    amounts.sort(reverse=True)
    return round(sum(amounts[:10]) / supply_ui * 100.0, 4)


def balance_deltas(tx: dict, mint: str) -> dict:
    """Per-owner raw token balance change for ``mint`` in one transaction
    (post - pre, from the transaction's token balance lists)."""
    meta = (tx or {}).get("meta") or {}

    def collect(entries):
        out: dict[str, float] = {}
        for e in entries or []:
            if not isinstance(e, dict) or e.get("mint") != mint:
                continue
            owner = e.get("owner")
            try:
                amt = float((e.get("uiTokenAmount") or {}).get("amount"))
            except (TypeError, ValueError):
                continue
            if owner:
                out[owner] = out.get(owner, 0.0) + amt
        return out

    post = collect(meta.get("postTokenBalances"))
    pre = collect(meta.get("preTokenBalances"))
    return {o: post.get(o, 0.0) - pre.get(o, 0.0)
            for o in set(post) | set(pre)}


def parse_create_tx_facts(tx: dict, mint: str,
                          creator: Optional[str]) -> Optional[dict]:
    """Slot / block time / creator initial buy from the create transaction.

    The creator's initial buy is their positive raw balance delta for
    the mint inside the create transaction itself — a measurement, not
    an inference. Returns None for a malformed transaction."""
    if not isinstance(tx, dict) or tx.get("slot") is None:
        return None
    deltas = balance_deltas(tx, mint)
    dev_raw = deltas.get(creator) if creator else None
    return {
        "slot": int(tx["slot"]),
        "block_time": tx.get("blockTime"),
        "dev_buy_raw": dev_raw if (dev_raw is not None and dev_raw > 0) else None,
    }


def aggregate_same_slot_buys(txs: list, mint: str, creator: Optional[str],
                             supply_raw: float):
    """Aggregate same-slot buy transactions into a bundle measurement.

    Returns (wallet_count, concentration_fraction, per_wallet_rows) over
    NON-CREATOR wallets with a positive balance delta for the mint.
    Concentration is the summed positive delta / raw supply — exactly
    what the fetched transactions show, nothing more."""
    per_wallet: dict[str, float] = {}
    for tx in txs or []:
        for owner, delta in balance_deltas(tx, mint).items():
            if delta > 0 and owner != creator:
                per_wallet[owner] = per_wallet.get(owner, 0.0) + delta
    rows = [{"wallet": w, "raw_amount": amt,
             "allocation_fraction": (amt / supply_raw) if supply_raw else None}
            for w, amt in sorted(per_wallet.items(), key=lambda kv: -kv[1])]
    concentration = (sum(per_wallet.values()) / supply_raw
                     if supply_raw and per_wallet else 0.0)
    return len(per_wallet), round(concentration, 6), rows


def delegation_summary(token_account_infos: list, supply_ui: Optional[float]):
    """Delegation evidence among the largest token accounts.

    A delegate is "suspicious" (the auditor's layer-8 wording) when one
    delegate pubkey controls >= 2 of the largest accounts, or controls
    delegated balances >= 10% of supply. Returns (delegations, count).
    Evidence covers ONLY the accounts inspected — the caller records
    that basis in the snapshot payload."""
    by_delegate: dict[str, dict] = {}
    for info in token_account_infos or []:
        if not isinstance(info, dict):
            continue
        delegate = info.get("delegate")
        if not delegate:
            continue
        try:
            amt = float((info.get("delegatedAmount") or {}).get("uiAmount") or 0.0)
        except (TypeError, ValueError):
            amt = 0.0
        entry = by_delegate.setdefault(
            delegate, {"delegate": delegate, "accounts": 0, "delegated_ui": 0.0})
        entry["accounts"] += 1
        entry["delegated_ui"] += amt
    delegations, suspicious = [], 0
    for entry in by_delegate.values():
        entry["suspicious"] = bool(
            entry["accounts"] >= 2
            or (supply_ui and entry["delegated_ui"] >= 0.10 * supply_ui))
        if entry["suspicious"]:
            suspicious += 1
        delegations.append(entry)
    return delegations, suspicious


# ----------------------------------------------------------------------
# Rate limiting with lockout
# ----------------------------------------------------------------------

class RateLimitedError(RuntimeError):
    """The RPC endpoint rate-limited the call (HTTP 429 or JSON-RPC
    error body carrying a 429 / 'Too many requests'), or the shared
    limiter is inside a rate-limit lockout window."""


class RpcRateLimiter:
    """Shared pacing budget for enrichment RPC calls.

    Normal pacing: one call per ``interval`` seconds (starts at
    ``min_interval``). A rate-limit response doubles the interval
    (capped) AND starts a lockout: 45 s, doubling per consecutive
    lockout to a 15-minute cap, during which :meth:`acquire` raises
    :class:`RateLimitedError` immediately — the collector stops
    spending calls on a closed window and simply waits for the next
    cycle. Any success clears the lockout/streak and relaxes the
    interval back toward the floor."""

    LOCKOUT_BASE_SECONDS = 45.0
    LOCKOUT_CAP_SECONDS = 900.0

    def __init__(self, min_interval: float = 2.0, max_interval: float = 30.0):
        self.min_interval = float(min_interval)
        self.max_interval = float(max_interval)
        self.interval = float(min_interval)
        self._next_ok = 0.0
        self._lockout_until = 0.0
        self._streak = 0
        self._lock = asyncio.Lock()

    @property
    def lockout_remaining(self) -> float:
        return max(0.0, self._lockout_until - time.monotonic())

    async def acquire(self) -> None:
        if self.lockout_remaining > 0:
            raise RateLimitedError(
                f"RPC rate-limit lockout: {self.lockout_remaining:.0f}s left")
        async with self._lock:
            now = time.monotonic()
            wait = max(0.0, self._next_ok - now)
            self._next_ok = max(now, self._next_ok) + self.interval
        if wait > 0:
            await asyncio.sleep(wait)

    def penalize(self) -> None:
        self._streak += 1
        self.interval = min(self.max_interval, self.interval * 2.0)
        lockout = min(self.LOCKOUT_CAP_SECONDS,
                      self.LOCKOUT_BASE_SECONDS
                      * (2 ** min(self._streak - 1, 5)))
        self._lockout_until = max(self._lockout_until,
                                  time.monotonic() + lockout)
        self._next_ok = max(self._next_ok, self._lockout_until)

    def reward(self) -> None:
        # A success proves the window is open: clear the lockout and
        # restart pacing from now (penalize pushed _next_ok out to the
        # lockout end; leaving it there would stall the next call for
        # the full lockout even though calls are succeeding again).
        self._streak = 0
        self._lockout_until = 0.0
        self._next_ok = min(self._next_ok, time.monotonic())
        self.interval = max(self.min_interval, self.interval * 0.85)


# ----------------------------------------------------------------------
# Collector
# ----------------------------------------------------------------------

class EnrichmentCollector:
    """Periodically enriches tokens with on-chain snapshots, staged and
    prioritized, inside a strict RPC rate budget with 429 lockouts."""

    def __init__(
        self,
        manager: ProviderManager,
        session_factory=None,
        *,
        poll_interval_seconds: float = 20.0,
        authority_batch: int = 10,
        holder_per_cycle: int = 1,
        create_tx_per_cycle: int = 1,
        bundle_per_cycle: int = 1,
        cooldown_seconds: float = 300.0,
        limiter: Optional[RpcRateLimiter] = None,
    ):
        self.manager = manager
        self.session_factory = session_factory or manager.session_factory
        self.poll_interval_seconds = poll_interval_seconds
        self.authority_batch = authority_batch
        self.holder_per_cycle = holder_per_cycle
        self.create_tx_per_cycle = create_tx_per_cycle
        self.bundle_per_cycle = bundle_per_cycle
        self.cooldown_seconds = cooldown_seconds
        # F-05/F-23: the limiters are PER ENDPOINT. One shared limiter
        # let a public-endpoint lockout block Shyft calls entirely, and
        # let a Shyft success clear a public lockout it knew nothing
        # about. A custom limiter (test injection) is used for both.
        if limiter is not None:
            self.limiter_public = limiter
            self.limiter_shyft = limiter
        else:
            self.limiter_public = RpcRateLimiter(
                min_interval=2.0, max_interval=30.0)
            # Shyft free tier allows 10 req/s; pace at ~6-7 req/s.
            self.limiter_shyft = RpcRateLimiter(
                min_interval=0.15, max_interval=2.0)
        # Backward compatibility: ``limiter`` aliases the PUBLIC
        # endpoint's limiter (the endpoint the round-2 lockout
        # semantics and existing callers/tests refer to).
        self.limiter = self.limiter_public
        # Shyft suspension state (see module docstring): while
        # monotonic() < _shyft_suspended_until, RPCs go straight to the
        # public endpoint; the suspension doubles per failure (60 s
        # floor, 15 min cap) and resets on any Shyft success.
        self._shyft_suspended_until = 0.0
        self._shyft_suspension = 0.0
        # Cooldowns are PER STAGE: banking a mint's authority snapshot
        # must not cool the same mint out of the holder stage — stages
        # are meant to progress independently as windows open.
        self._attempted: dict[tuple[str, str], float] = {}
        self.stats = {"enriched": 0, "failed": 0, "cycles": 0, "bundled": 0}

    # ------------------------------------------------------------------
    # RPC plumbing (all calls pass through the endpoint's own limiter)
    # ------------------------------------------------------------------

    def _rpc_endpoints(self) -> list[str]:
        """Ordered RPC endpoints for one call: Shyft first when
        configured and not suspended, the public endpoint always last
        (and alone when Shyft is unconfigured or suspended)."""
        public = self.manager.solana_http_url
        shyft = getattr(self.manager, "shyft_rpc_url", None)
        if shyft and time.monotonic() >= self._shyft_suspended_until:
            return [shyft, public]
        return [public]

    def _suspend_shyft(self) -> None:
        """Take Shyft out of rotation after a failure (60 s, doubling
        to a 15 min cap; reset by any Shyft success). Suspension is
        collector-side and separate from the per-endpoint limiters:
        tripping the PUBLIC limiter's lockout for a Shyft failure
        would block the fallback itself (F-05/F-23)."""
        if self._shyft_suspension <= 0:
            self._shyft_suspension = 60.0
        else:
            self._shyft_suspension = min(900.0, self._shyft_suspension * 2)
        self._shyft_suspended_until = time.monotonic() + self._shyft_suspension

    def _limiter_for(self, url: str) -> RpcRateLimiter:
        """The limiter owning ``url``'s pacing budget: Shyft is any
        endpoint other than the manager's public Solana URL (the same
        test :meth:`_rpc` has always used)."""
        if url != self.manager.solana_http_url:
            return self.limiter_shyft
        return self.limiter_public

    async def _rpc(self, client, method: str, params: list,
                   attempts: int = 3):
        """One RPC call, paced by each endpoint's OWN limiter, trying
        each endpoint from :meth:`_rpc_endpoints` in order. A Shyft
        failure suspends Shyft (see :meth:`_suspend_shyft`) and falls
        through to the public endpoint for this call; public failures
        keep the round-2 semantics implemented in :meth:`_rpc_via`."""
        last_exc: Optional[Exception] = None
        for url in self._rpc_endpoints():
            is_shyft = url != self.manager.solana_http_url
            try:
                result = await self._rpc_via(
                    client, url, method, params, attempts)
            except RateLimitedError:
                if is_shyft:
                    self._suspend_shyft()
                    continue
                raise
            except Exception as exc:
                last_exc = exc
                if is_shyft:
                    self._suspend_shyft()
                    continue
                raise
            if is_shyft:
                self._shyft_suspension = 0.0
            return result
        assert last_exc is not None
        raise last_exc

    async def _rpc_via(self, client, url: str, method: str, params: list,
                       attempts: int, *, penalize: bool = True):
        """The per-endpoint attempt loop (round-2 semantics, split by
        endpoint in Phase 2). Every pacing action — acquire, penalize,
        reward — applies ONLY to ``url``'s limiter, so one endpoint's
        lockout/success can never affect the other's budget (F-05/F-23).

        F-24: transport failures (and HTTP error statuses surfaced by
        ``raise_for_status``) are NOT rate-limit signals — they retry
        in place WITHOUT penalizing the limiter, and the last one is
        raised once attempts are exhausted. A rate-limit response
        (HTTP 429, or an RPC error body carrying 429 / -32429 / 'too
        many requests') penalizes this endpoint's limiter and fails
        the call fast — further attempts would only spend the closed
        window."""
        limiter = self._limiter_for(url)
        last_exc: Optional[Exception] = None
        for _ in range(max(1, attempts)):
            await limiter.acquire()  # raises immediately in lockout
            try:
                resp = await client.post(
                    url,
                    json={"jsonrpc": "2.0", "id": 1, "method": method,
                          "params": params},
                    timeout=25.0,
                )
            except Exception as exc:  # transport error (proxy hiccup etc.)
                last_exc = exc
                continue  # F-24: retry in place, never penalize
            if resp.status_code == 429:
                if penalize:
                    limiter.penalize()
                raise RateLimitedError("solana RPC rate limited (HTTP 429)")
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                # An HTTP error status is a transport-class failure for
                # pacing purposes: retry in place, no penalize (F-24).
                last_exc = exc
                continue
            body = resp.json()
            error = body.get("error")
            if error:
                message = str(error.get("message")
                              if isinstance(error, dict) else error)
                code = error.get("code") if isinstance(error, dict) else None
                if code in (429, -32429) or "too many requests" in message.lower():
                    if penalize:
                        limiter.penalize()
                    raise RateLimitedError(
                        f"solana RPC rate limited: {message}")
                raise RuntimeError(f"{method} RPC error: {error}")
            limiter.reward()
            return body.get("result")
        assert last_exc is not None
        raise last_exc

    # ------------------------------------------------------------------
    # Queue construction (priority: open positions, then newest)
    # ------------------------------------------------------------------

    def _cooled(self, stage: str, mint: str) -> bool:
        last = self._attempted.get((stage, mint))
        return last is None or (time.monotonic() - last) >= self.cooldown_seconds

    def _priority_tokens(self, session) -> list[Token]:
        """All recent tokens in priority order: open-position mints
        first (in position order), then newest tokens (id desc)."""
        open_mints = [m for (m,) in session.query(PaperPosition.mint)
                      .filter(PaperPosition.status == "OPEN")
                      .distinct().all()]
        rows = (session.query(Token)
                .order_by(Token.id.desc()).limit(300).all())
        by_mint = {t.mint: t for t in rows}
        ordered, seen = [], set()
        for mint in open_mints:
            tok = by_mint.get(mint)
            if tok is None:
                tok = session.query(Token).filter_by(mint=mint).first()
            if tok is not None and tok.mint not in seen:
                seen.add(tok.mint)
                ordered.append(tok)
        for tok in rows:
            if tok.mint not in seen:
                seen.add(tok.mint)
                ordered.append(tok)
        return ordered

    def _stage_queues(self):
        session = self.session_factory()
        try:
            have_auth = {m for (m,) in session.query(
                AuthoritySnapshot.mint).distinct().all()}
            have_holder = {m for (m,) in session.query(
                HolderSnapshot.mint).distinct().all()}
            tokens = self._priority_tokens(session)
            authority = [t for t in tokens
                         if t.mint not in have_auth
                         and self._cooled("auth", t.mint)]
            holders = [t for t in tokens
                       if t.mint in have_auth and t.mint not in have_holder
                       and self._cooled("holder", t.mint)]
            create_tx = [t for t in tokens
                         if t.slot is None and t.creation_signature
                         and self._cooled("create", t.mint)]
            return authority, holders, create_tx
        finally:
            session.close()

    def _bundle_candidates(self) -> list[Token]:
        session = self.session_factory()
        try:
            measured = {m for (m,) in session.query(
                BundleObservation.mint).distinct().all()}
            tokens = self._priority_tokens(session)
            return [t for t in tokens
                    if t.slot is not None and t.creation_signature
                    and t.mint not in measured
                    and self._cooled("bundle", t.mint)]
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Stage A: authority snapshots, batched + banked immediately
    # ------------------------------------------------------------------

    async def _fetch_mint_facts(self, client, mints: list[str]) -> dict:
        """Batched mint infos: ONE getMultipleAccounts call for all."""
        if not mints:
            return {}
        result = await self._rpc(
            client, "getMultipleAccounts",
            [mints, {"encoding": "jsonParsed", "commitment": "confirmed"}])
        facts = {}
        for mint, value in zip(mints, (result or {}).get("value") or []):
            if not value:
                continue
            info = (((value.get("data") or {}).get("parsed") or {}).get("info"))
            parsed = parse_mint_info(info)
            if parsed is not None:
                facts[mint] = parsed
        return facts

    def _store_authority(self, mint: str, facts: dict) -> None:
        now = datetime.now(timezone.utc)
        session = self.session_factory()
        try:
            session.add(AuthoritySnapshot(
                mint=mint, mint_authority=facts["mint_authority"],
                freeze_authority=facts["freeze_authority"], snapshot_at=now,
                source="solana_rpc_getMultipleAccounts"))
            session.commit()
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Stage B: holder snapshots (concentration, dev holdings, delegation)
    # ------------------------------------------------------------------

    async def enrich_one(self, client, mint: str, creator: Optional[str],
                         facts: dict) -> bool:
        """The holder stage for one mint (mint facts already known)."""
        supply_ui = facts.get("supply_ui")
        largest = await self._rpc(
            client, "getTokenLargestAccounts",
            [mint, {"commitment": "confirmed"}])
        largest_entries = (largest or {}).get("value") or []
        top10 = top10_concentration_pct(largest_entries, supply_ui)

        # Delegation evidence + owner sums from the largest accounts
        # themselves (one batched call).
        delegations, suspicious_count = [], 0
        owner_sums: dict[str, float] = {}
        addresses = [e.get("address") for e in largest_entries[:20]
                     if e.get("address")]
        if addresses:
            infos = await self._rpc(
                client, "getMultipleAccounts",
                [addresses, {"encoding": "jsonParsed",
                             "commitment": "confirmed"}])
            parsed_infos = []
            for value in (infos or {}).get("value") or []:
                if not value:
                    continue
                info = (((value.get("data") or {}).get("parsed") or {})
                        .get("info"))
                if isinstance(info, dict):
                    parsed_infos.append(info)
                    owner = info.get("owner")
                    try:
                        amt = float((info.get("tokenAmount") or {})
                                    .get("uiAmount") or 0.0)
                    except (TypeError, ValueError):
                        amt = 0.0
                    if owner:
                        owner_sums[owner] = owner_sums.get(owner, 0.0) + amt
            delegations, suspicious_count = delegation_summary(
                parsed_infos, supply_ui)

        dev_pct = None
        if creator and supply_ui:
            owned = await self._rpc(
                client, "getTokenAccountsByOwner",
                [creator, {"mint": mint}, {"encoding": "jsonParsed"}])
            total = 0.0
            found = False
            for entry in (owned or {}).get("value") or []:
                try:
                    amount = (entry["account"]["data"]["parsed"]["info"]
                              ["tokenAmount"]["uiAmount"])
                    total += float(amount)
                    found = True
                except (KeyError, TypeError, ValueError):
                    continue
            if not found and creator in owner_sums:
                # Fall back to the creator's balance among the largest
                # accounts (a lower bound, but a measured one).
                total = owner_sums[creator]
            dev_pct = round(total / supply_ui * 100.0, 4)

        now = datetime.now(timezone.utc)
        session = self.session_factory()
        try:
            session.add(HolderSnapshot(
                mint=mint, holder_count=None,
                top10_concentration_pct=top10,
                developer_holdings_pct=dev_pct, snapshot_at=now,
                raw_payload=json.dumps({
                    "source": "solana_rpc",
                    "largest_accounts": [
                        {"address": e.get("address"),
                         "ui_amount": e.get("uiAmount")}
                        for e in largest_entries[:20]],
                    "delegations": delegations,
                    "suspicious_delegate_count": suspicious_count,
                    "delegation_basis": (
                        "top-20 largest token accounts inspected via "
                        "getMultipleAccounts (jsonParsed)"),
                })))
            # Liquidity: the observed reconstructed balance only. No
            # locked/burned claim is made, so the auditor's liquidity
            # layer can at best report WARNING for it — by design.
            state = (session.query(MarketStateSnapshot)
                     .filter_by(mint=mint)
                     .order_by(MarketStateSnapshot.id.desc()).first())
            token = session.query(Token).filter_by(mint=mint).first()
            if state is not None:
                liquidity_sol = (state.virtual_sol if state.venue == "curve"
                                 else state.sol_reserve)
                age_min = None
                anchor = (token.block_time or token.detected_at) if token else None
                if anchor is not None:
                    anchor = (anchor if anchor.tzinfo is not None
                              else anchor.replace(tzinfo=timezone.utc))
                    age_min = max(0.0, (now - anchor).total_seconds() / 60.0)
                session.add(LiquiditySnapshot(
                    mint=mint, pool_address=None,
                    liquidity_sol=liquidity_sol,
                    locked_pct=None, burned_pct=None,
                    pool_age_minutes=age_min, snapshot_at=now,
                    source="runner_market_state_snapshot"))
            session.commit()
        finally:
            session.close()
        return True

    # ------------------------------------------------------------------
    # Stage C: create-transaction backfill (slot, block time, dev buy)
    # ------------------------------------------------------------------

    async def _create_tx_pass(self, client, mint: str,
                              creator: Optional[str],
                              supply_raw: Optional[float]) -> bool:
        session = self.session_factory()
        try:
            token = session.query(Token).filter_by(mint=mint).first()
            signature = token.creation_signature if token else None
        finally:
            session.close()
        if not signature:
            return False
        tx = await self._rpc(
            client, "getTransaction",
            [signature, {"encoding": "json",
                         "maxSupportedTransactionVersion": 0,
                         "commitment": "confirmed"}])
        facts = parse_create_tx_facts(tx, mint, creator)
        if facts is None:
            return False
        now = datetime.now(timezone.utc)
        session = self.session_factory()
        try:
            token = session.query(Token).filter_by(mint=mint).first()
            if token is not None:
                if token.slot is None:
                    token.slot = facts["slot"]
                if token.block_time is None and facts["block_time"]:
                    token.block_time = datetime.fromtimestamp(
                        int(facts["block_time"]), tz=timezone.utc)
            if facts["dev_buy_raw"] and supply_raw:
                pct = round(facts["dev_buy_raw"] / supply_raw * 100.0, 4)
                session.add(FeatureSnapshot(
                    mint=mint,
                    features_json=json.dumps({
                        "features": {
                            "dev_buy_pct": pct,
                            "dev_buy_source": "create_transaction_rpc",
                        },
                        "feature_available_at": {"dev_buy_pct": "enrichment_rpc"},
                    }),
                    feature_available_at=now,
                    model_version="enrichment_rpc_v2"))
            session.commit()
        finally:
            session.close()
        return True

    # ------------------------------------------------------------------
    # Stage D: bundle measurement (launch window, when obtainable)
    # ------------------------------------------------------------------

    async def bundle_one(self, client, token: Token) -> bool:
        """Measure same-slot buying for one token. Returns False (and
        writes nothing) when the launch window cannot be obtained —
        e.g. the create signature has already scrolled out of the
        signature window the free RPC will show us."""
        mint, slot, signature = token.mint, token.slot, token.creation_signature
        creator = token.creator_wallet
        sigs = await self._rpc(
            client, "getSignaturesForAddress", [mint, {"limit": 40}])
        entries = sigs or []
        if not any(e.get("signature") == signature for e in entries):
            return False
        same_slot = [e["signature"] for e in entries
                     if e.get("slot") == slot
                     and e.get("signature") != signature
                     and not e.get("err")][:6]
        facts = (await self._fetch_mint_facts(client, [mint])).get(mint)
        supply_raw = facts.get("supply") if facts else None
        if not supply_raw:
            return False
        txs = []
        observed = []
        for sig in same_slot:
            tx = await self._rpc(
                client, "getTransaction",
                [sig, {"encoding": "json",
                       "maxSupportedTransactionVersion": 0,
                       "commitment": "confirmed"}])
            if tx:
                txs.append(tx)
                observed.append({"signature": sig, "slot": slot,
                                 "event_type": "SAME_SLOT_TX"})
        count, concentration, per_wallet = aggregate_same_slot_buys(
            txs, mint, creator, supply_raw)
        # The creator's own initial allocation, from the create tx.
        creator_alloc = None
        create_tx = await self._rpc(
            client, "getTransaction",
            [signature, {"encoding": "json",
                         "maxSupportedTransactionVersion": 0,
                         "commitment": "confirmed"}])
        if create_tx:
            dev_facts = parse_create_tx_facts(create_tx, mint, creator)
            if dev_facts and dev_facts["dev_buy_raw"]:
                creator_alloc = round(
                    dev_facts["dev_buy_raw"] / supply_raw, 6)
        now = datetime.now(timezone.utc)
        session = self.session_factory()
        try:
            session.add(BundleObservation(
                mint=mint, slot=slot,
                observed_grouping=json.dumps({
                    "transactions": observed,
                    "per_wallet": per_wallet,
                    "basis": ("getSignaturesForAddress (limit 40) contained "
                              "the create signature; same-slot transactions "
                              "fetched via getTransaction and aggregated "
                              "from token-balance deltas"),
                }),
                inferred_relationship=json.dumps({
                    "potentially_related_wallets": [r["wallet"] for r in per_wallet],
                    "language": ("potentially related — shared creation slot "
                                 "only; identity NOT asserted"),
                    "jito_bundle_assumed": False,
                }),
                bundle_wallet_count=count,
                estimated_bundle_concentration=concentration,
                creator_initial_allocation=creator_alloc,
                related_wallet_allocation=None,
                fresh_wallet_percentage=None,
                calculation_method=(
                    f"Creation slot {slot}: {len(txs)} same-slot transaction(s) "
                    f"fetched (cap 6) from the 40 most recent signatures for "
                    f"the mint; concentration = summed positive non-creator "
                    f"token-balance deltas / raw supply. Same-slot "
                    f"co-occurrence is observed grouping only; it is NOT "
                    f"assumed to be a single Jito bundle."),
                observed_at=now))
            session.commit()
        finally:
            session.close()
        return True

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def _reaudit(self, mint: str) -> None:
        from auditor.token_safety import audit_token
        session = self.session_factory()
        try:
            audit_token(session, mint)
        finally:
            session.close()

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            self.stats["cycles"] += 1
            try:
                await self._cycle()
            except RateLimitedError as exc:
                # Window closed (or lockout running): end the cycle
                # quietly; the next cycle retries after the interval.
                log.info("enrichment paused: %s", exc)
            except Exception:
                log.exception("enrichment cycle failed; continuing")
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=self.poll_interval_seconds)
            except asyncio.TimeoutError:
                pass

    async def _cycle(self) -> None:
        authority_q, holder_q, create_q = self._stage_queues()
        # F-04: Stage D candidates are computed BEFORE the early
        # return — otherwise the bundle stage is unreachable whenever
        # the Stage A–C queues happen to be empty.
        bundle_q = self._bundle_candidates()
        if not (authority_q or holder_q or create_q or bundle_q):
            return
        async with make_http_client() as client:
            # Stage A: one batched call banks authority snapshots for
            # up to `authority_batch` priority mints at once.
            facts_by_mint: dict[str, dict] = {}
            if authority_q:
                batch = authority_q[: self.authority_batch]
                # F-21: a non-429 failure of the batched fetch must not
                # abort the whole cycle — log it, count the batch as
                # failed, and continue with empty facts to Stage B.
                # RateLimitedError still ends the cycle quietly (the
                # run loop treats it as "window closed").
                fetched = True
                try:
                    facts_by_mint = await self._fetch_mint_facts(
                        client, [t.mint for t in batch])
                except RateLimitedError:
                    raise
                except Exception as exc:
                    fetched = False
                    facts_by_mint = {}
                    self.stats["failed"] += len(batch)
                    for tok in batch:
                        self._attempted[("auth", tok.mint)] = time.monotonic()
                    log.warning(
                        "stage A mint-facts fetch failed for %d mint(s); "
                        "continuing cycle without them: %s",
                        len(batch), exc)
                if fetched:
                    for tok in batch:
                        self._attempted[("auth", tok.mint)] = time.monotonic()
                        facts = facts_by_mint.get(tok.mint)
                        if facts is None:
                            self.stats["failed"] += 1
                            continue
                        self._store_authority(tok.mint, facts)
                        await self._reaudit(tok.mint)
                        self.stats["enriched"] += 1
            # Stage B: holder data, one mint at a time (the expensive
            # stage: 3 calls per mint).
            for tok in holder_q[: self.holder_per_cycle]:
                self._attempted[("holder", tok.mint)] = time.monotonic()
                try:
                    facts = facts_by_mint.get(tok.mint)
                    if facts is None:
                        facts = (await self._fetch_mint_facts(
                            client, [tok.mint])).get(tok.mint)
                    if facts is None:
                        self.stats["failed"] += 1
                        continue
                    await self.enrich_one(client, tok.mint,
                                          tok.creator_wallet, facts)
                    await self._reaudit(tok.mint)
                    self.stats["enriched"] += 1
                except RateLimitedError:
                    raise
                except Exception as exc:
                    self.stats["failed"] += 1
                    log.warning("enrichment failed for %s: %s", tok.mint, exc)
            # Stage C: create-transaction backfill (1 call per mint).
            for tok in create_q[: self.create_tx_per_cycle]:
                self._attempted[("create", tok.mint)] = time.monotonic()
                try:
                    facts = facts_by_mint.get(tok.mint)
                    supply_raw = facts.get("supply") if facts else None
                    if supply_raw is None:
                        f = (await self._fetch_mint_facts(
                            client, [tok.mint])).get(tok.mint)
                        supply_raw = f.get("supply") if f else None
                    await self._create_tx_pass(
                        client, tok.mint, tok.creator_wallet, supply_raw)
                except RateLimitedError:
                    raise
                except Exception as exc:
                    self.stats["failed"] += 1
                    log.warning("create-tx backfill failed for %s: %s",
                                tok.mint, exc)
            # Stage D: bundle measurements, few per cycle, same budget.
            # Iterates the list precomputed at the top of the cycle
            # (F-04), so it runs even when Stages A–C had no work.
            for token in bundle_q[: self.bundle_per_cycle]:
                self._attempted[("bundle", token.mint)] = time.monotonic()
                try:
                    if await self.bundle_one(client, token):
                        self.stats["bundled"] += 1
                        await self._reaudit(token.mint)
                except RateLimitedError:
                    raise
                except Exception as exc:
                    log.warning("bundle measurement failed for %s: %s",
                                token.mint, exc)
