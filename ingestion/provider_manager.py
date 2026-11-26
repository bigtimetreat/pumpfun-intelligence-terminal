"""Provider connection management + health tracking (Phase 2).

Owns the provider connections for ingestion, records provider health and
outages in the database (``provider_health`` rows), writes component
heartbeats (``system_health`` rows), and provides reconnect-with-backoff
for the long-running listeners.

HARD RULE — PumpPortal: at most ONE PumpPortal websocket connection may
exist at a time (multiple connections trigger a 1-hour ban from
PumpPortal). This is enforced with a process-wide slot guarded by a lock:
:meth:`ProviderManager.acquire_pumpportal_slot` returns False when the
slot is already taken, and :meth:`ProviderManager.open_pumpportal`
refuses to open a second connection. Nothing in this package may open a
PumpPortal websocket except through this manager.

PAPER TRADING ONLY: observation connections only — no wallet, keypair,
signing or transaction submission anywhere in this module.
"""
from __future__ import annotations

import asyncio
import base64
import os
import pathlib
import random
import socket
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from urllib.parse import unquote, urlparse

import httpx
import websockets
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.core.config import database_path, load_providers
from backend.database.schema import Base, ProviderHealth, SystemHealth


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def build_session_factory(db_path: str | pathlib.Path | None = None):
    """Create a SQLAlchemy session factory for the research database.

    Database path resolution: explicit argument, else the
    ``PUMPFUN_DB_PATH`` environment variable (used by smoke tests to point
    at a scratch DB), else the configured production path.
    """
    if db_path is None:
        env_path = os.environ.get("PUMPFUN_DB_PATH")
        db_path = pathlib.Path(env_path) if env_path else database_path()
    path = pathlib.Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        # F-22: several processes/components share this SQLite file.
        # WAL + a generous busy timeout + NORMAL synchronous keep
        # concurrent writers from failing with "database is locked"
        # while staying crash-safe enough for a research database.
        try:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=30000")
                cursor.execute("PRAGMA synchronous=NORMAL")
            finally:
                cursor.close()
        except Exception:
            pass

    Base.metadata.create_all(bind=engine)
    # Phase 3: additive columns on existing tables (create_all does
    # not add columns to tables that already exist).
    from backend.database.migrations import ensure_added_columns
    ensure_added_columns(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


# ---------------------------------------------------------------------------
# Network egress helpers
#
# This VM reaches the internet through an HTTP forward proxy configured in
# the environment (HTTPS_PROXY et al.); direct egress is blocked.
# * httpx honours an explicit ``proxy=`` argument, but its env parsing
#   (trust_env) chokes on this environment's NO_PROXY list, so clients are
#   built with trust_env=False and the proxy passed explicitly.
# * websockets 14.1 has no proxy support at all, so websocket connections
#   are tunnelled through the proxy with an explicit HTTP CONNECT below.
# Proxy credentials come from the environment only and are never logged.
# ---------------------------------------------------------------------------

def env_proxy_url() -> Optional[str]:
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy",
                 "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(name)
        if value:
            return value
    return None


def _ssl_context() -> "ssl.SSLContext":
    """TLS context trusting the system / egress CA bundle.

    httpx's default (certifi) does NOT include this environment's egress
    proxy CA, so TLS to some hosts (e.g. DexScreener) fails verification
    through the proxy. The system bundle — SSL_CERT_FILE when set, else
    OpenSSL defaults — verifies both proxied and direct chains. This
    still fully verifies certificates; it never disables verification.
    """
    import ssl

    cafile = os.environ.get("SSL_CERT_FILE")
    if cafile and pathlib.Path(cafile).exists():
        return ssl.create_default_context(cafile=cafile)
    return ssl.create_default_context()


def make_http_client(**kwargs) -> httpx.AsyncClient:
    """httpx client that works in this proxied environment."""
    proxy = env_proxy_url()
    if proxy:
        kwargs.setdefault("proxy", proxy)
    kwargs.setdefault("verify", _ssl_context())
    return httpx.AsyncClient(trust_env=False, **kwargs)


async def _open_connect_tunnel(proxy_url: str, target_host: str,
                               target_port: int) -> socket.socket:
    """Open a TCP socket to target_host:target_port via HTTP CONNECT."""
    parsed = urlparse(proxy_url)
    proxy_host = parsed.hostname
    proxy_port = parsed.port or 3128
    if not proxy_host:
        raise ConnectionError("proxy URL in environment has no host")
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setblocking(False)
    try:
        await loop.sock_connect(sock, (proxy_host, proxy_port))
        lines = [
            f"CONNECT {target_host}:{target_port} HTTP/1.1",
            f"Host: {target_host}:{target_port}",
            "Proxy-Connection: keep-alive",
        ]
        if parsed.username:
            user = unquote(parsed.username)
            password = unquote(parsed.password or "")
            token = base64.b64encode(f"{user}:{password}".encode()).decode()
            lines.append(f"Proxy-Authorization: Basic {token}")
        request = ("\r\n".join(lines) + "\r\n\r\n").encode()
        await loop.sock_sendall(sock, request)
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = await asyncio.wait_for(loop.sock_recv(sock, 4096), timeout=20)
            if not chunk:
                raise ConnectionError("proxy closed the CONNECT tunnel")
            buffer += chunk
            if len(buffer) > 65536:
                raise ConnectionError("proxy CONNECT response too large")
        status_line = buffer.split(b"\r\n", 1)[0].decode("latin-1")
        if " 200 " not in f" {status_line} " and not status_line.rstrip().endswith("200"):
            raise ConnectionError(
                f"proxy CONNECT refused for {target_host}: {status_line}"
            )
    except Exception:
        sock.close()
        raise
    return sock


async def connect_websocket(url: str, **kwargs):
    """websockets.connect that tunnels through the env proxy when set."""
    proxy = env_proxy_url()
    if not proxy:
        return await websockets.connect(url, **kwargs)
    parsed = urlparse(url)
    target_port = parsed.port or (443 if parsed.scheme == "wss" else 80)
    sock = await _open_connect_tunnel(proxy, parsed.hostname, target_port)
    kwargs.pop("sock", None)
    return await websockets.connect(url, sock=sock, **kwargs)


def backoff_delay(attempt: int, *, base: float = 1.0, cap: float = 30.0) -> float:
    """Exponential backoff with equal jitter (F-38).

    The raw delay doubles per attempt (1s, 2s, 4s, ... capped at
    ``cap``); the returned delay is drawn from the upper half of that
    window — raw/2 + uniform(0, raw/2) — so concurrent reconnectors
    de-synchronise instead of retrying in lockstep, while never
    waiting longer than the raw exponential delay."""
    raw = min(base * (2 ** max(attempt, 0)), cap)
    return raw / 2 + random.uniform(0, raw / 2)


class PumpPortalAlreadyConnected(RuntimeError):
    """Raised when a second PumpPortal connection is attempted."""


class ProviderManager:
    """Owns provider endpoints, health recording and the PumpPortal slot."""

    # Process-wide guard: even across manager instances, only one
    # PumpPortal connection slot exists in this process.
    _pumpportal_guard = threading.Lock()
    _pumpportal_slot_taken = False

    def __init__(
        self,
        session_factory=None,
        providers_config: Optional[dict[str, Any]] = None,
    ):
        self.session_factory = session_factory or build_session_factory()
        config = providers_config
        if config is None:
            try:
                config = load_providers().get("providers", {})
            except Exception:
                config = {}
        self.providers: dict[str, Any] = config or {}

        pp = self.providers.get("pumpportal", {}) or {}
        self.pumpportal_url: str = pp.get(
            "websocket_url", "wss://pumpportal.fun/api/data"
        )
        sol = self.providers.get("solana_public_rpc", {}) or {}
        self.solana_http_url: str = sol.get(
            "http_url", "https://api.mainnet-beta.solana.com"
        )
        # Shyft (free tier; key lives ONLY in the SHYFT_RPC_URL env var,
        # i.e. .env — never in config files, logs or docs). Primary HTTP
        # JSON-RPC for enrichment/backfill when configured. The free
        # plan is HTTP-only (no websocket), so the websocket paths and
        # the health probe stay on the public endpoint, which also
        # remains the HTTP fallback if Shyft errors.
        self.shyft_rpc_url: Optional[str] = (
            os.environ.get("SHYFT_RPC_URL") or None)
        self.solana_ws_url: str = sol.get(
            "websocket_url", "wss://api.mainnet-beta.solana.com"
        )
        dex = self.providers.get("dexscreener", {}) or {}
        self.dexscreener_base_url: str = dex.get(
            "base_url", "https://api.dexscreener.com"
        )
        self._pumpportal_ws = None

    # ------------------------------------------------------------------
    # Health / outage / heartbeat recording
    # ------------------------------------------------------------------

    def record_health(
        self, provider: str, status: str, detail: Optional[str] = None,
        *, success: bool = False,
    ) -> bool:
        """Record a provider health row. Returns True when the row was
        committed, False when the write failed — DB write failures must
        be visible to callers (Phase 2 reliability), not swallowed."""
        session = self.session_factory()
        try:
            session.add(ProviderHealth(
                provider=provider,
                status=status,
                last_success_at=utcnow() if success else None,
                detail=(detail or "")[:2000] or None,
            ))
            session.commit()
            return True
        except Exception:
            session.rollback()
            return False
        finally:
            session.close()

    def record_outage(self, provider: str, detail: str) -> None:
        """Record a provider outage. Missing data is an outage, never a
        reason to fabricate values."""
        self.record_health(provider, "outage", detail)

    def record_success(self, provider: str, detail: Optional[str] = None) -> None:
        self.record_health(provider, "ok", detail, success=True)

    # ------------------------------------------------------------------
    # Solana public RPC health probe
    # ------------------------------------------------------------------

    async def probe_solana_health(self) -> bool:
        """Lightweight HTTP probe of the Solana public RPC endpoint.

        The WS ``logsSubscribe`` fallback only runs while PumpPortal is
        down, so without this probe the provider's health rows would only
        ever be written by the fallback path — one transient fallback
        failure (e.g. a slow proxy handshake) would then sit as the
        latest row forever, even with the endpoint perfectly healthy,
        because nothing ever writes a later success. Probing ``getHealth``
        over HTTP via the proxy-aware client keeps the recorded health
        truthful; the detail string states plainly that the WS fallback
        is standby, not the thing being measured here.
        """
        try:
            async with make_http_client() as client:
                resp = await client.post(
                    self.solana_http_url,
                    json={"jsonrpc": "2.0", "id": 1, "method": "getHealth"},
                    timeout=15.0,
                )
                resp.raise_for_status()
                body = resp.json()
            if not isinstance(body, dict) or body.get("result") != "ok":
                raise RuntimeError(f"getHealth returned {body!r}")
        except Exception as exc:
            self.record_outage(
                "solana_public_rpc",
                f"HTTP probe failed: {type(exc).__name__}: {exc}",
            )
            return False
        self.record_success(
            "solana_public_rpc",
            "HTTP probe ok (getHealth); WS logsSubscribe fallback is "
            "standby — it engages only when PumpPortal is down",
        )
        return True

    async def solana_probe_loop(
        self, stop_event: asyncio.Event, *, interval: float = 60.0,
    ) -> None:
        """Probe solana_public_rpc every ``interval`` seconds until stopped."""
        while not stop_event.is_set():
            await self.probe_solana_health()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    def heartbeat(
        self, component: str, status: str = "Running",
        detail: Optional[str] = None,
    ) -> bool:
        """Write a component heartbeat row. Returns True on a
        successful commit, False when the write failed, so a watchdog
        can tell a dead database apart from a dead component."""
        session = self.session_factory()
        try:
            session.add(SystemHealth(
                component=component,
                status=status,
                last_heartbeat=utcnow(),
                detail=(detail or "")[:2000] or None,
            ))
            session.commit()
            return True
        except Exception:
            session.rollback()
            return False
        finally:
            session.close()

    # ------------------------------------------------------------------
    # PumpPortal single-connection enforcement
    # ------------------------------------------------------------------

    @classmethod
    def acquire_pumpportal_slot(cls) -> bool:
        """Take the one PumpPortal slot. False when it is already taken."""
        with cls._pumpportal_guard:
            if cls._pumpportal_slot_taken:
                return False
            cls._pumpportal_slot_taken = True
            return True

    @classmethod
    def release_pumpportal_slot(cls) -> None:
        with cls._pumpportal_guard:
            cls._pumpportal_slot_taken = False

    @classmethod
    def pumpportal_slot_taken(cls) -> bool:
        with cls._pumpportal_guard:
            return cls._pumpportal_slot_taken

    async def open_pumpportal(self):
        """Open THE PumpPortal websocket (the only one allowed).

        Raises PumpPortalAlreadyConnected if a connection is already
        open. On connect failure the slot is released, an outage is
        recorded, and the exception propagates so the caller can engage
        the fallback. No API key is invented: the configured URL is used
        exactly as configured.
        """
        if not self.acquire_pumpportal_slot():
            raise PumpPortalAlreadyConnected(
                "PumpPortal connection already open; refusing a second "
                "connection (PumpPortal bans multiple connections)."
            )
        try:
            ws = await connect_websocket(
                self.pumpportal_url, ping_interval=20, close_timeout=5,
                open_timeout=15,
            )
        except Exception as exc:
            self.release_pumpportal_slot()
            self.record_outage(
                "pumpportal", f"connect failed: {type(exc).__name__}: {exc}"
            )
            raise
        self._pumpportal_ws = ws
        # F-59: this row records CONNECTIVITY only. Delivery-backed
        # "ok" rows are written by the listener as messages arrive
        # (see PumpFunListener._note_message); a connection that never
        # delivers data must not read as a healthy feed.
        self.record_success(
            "pumpportal", "websocket connected (no data delivered yet)")
        return ws

    async def close_pumpportal(self) -> None:
        ws, self._pumpportal_ws = self._pumpportal_ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        self.release_pumpportal_slot()

    # ------------------------------------------------------------------
    # Reconnect helper
    # ------------------------------------------------------------------

    async def run_with_reconnect(
        self,
        provider: str,
        coro_factory: Callable[[], Any],
        stop_event: asyncio.Event,
        *,
        max_backoff: float = 30.0,
    ) -> None:
        """Run ``coro_factory()`` until ``stop_event`` is set, reconnecting
        with exponential backoff and recording outages on failure."""
        attempt = 0
        while not stop_event.is_set():
            try:
                await coro_factory()
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # provider dropped / errored
                self.record_outage(
                    provider, f"connection lost: {type(exc).__name__}: {exc}"
                )
                delay = backoff_delay(attempt, cap=max_backoff)
                attempt += 1
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
