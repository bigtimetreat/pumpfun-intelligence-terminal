"""Runnable ingestion entry point (Phase 2).

Starts the provider manager, the Pump.fun listener (PumpPortal primary,
Solana public RPC websocket fallback), the PumpSwap/migration tracker and
the DexScreener enrichment poller, and writes a periodic heartbeat to
``system_health``. Stops cleanly on SIGINT / SIGTERM.

Usage (from the project root):

    .venv/bin/python -m ingestion.run_listener
    .venv/bin/python -m ingestion.run_listener --duration 60 \
        --db-path /tmp/smoke.db --solana-only

PAPER TRADING ONLY: this process only observes public data and writes it
to the local research database. No wallet, no keypair, no signing, no
transaction submission — ever.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from typing import Optional

from ingestion.historical_collector import HistoricalCollector
from ingestion.provider_manager import ProviderManager, build_session_factory
from ingestion.pumpfun_listener import PumpFunListener
from ingestion.pumpswap_listener import PumpSwapListener

log = logging.getLogger("ingestion.run_listener")


async def heartbeat_loop(
    manager: ProviderManager,
    stop_event: asyncio.Event,
    pumpfun_listener: PumpFunListener,
    *,
    interval: float = 15.0,
) -> None:
    while not stop_event.is_set():
        detail = (
            f"creates={pumpfun_listener.stats['creates_captured']} "
            f"duplicates={pumpfun_listener.stats['duplicates']} "
            f"migrations={pumpfun_listener.stats['migrations']} "
            f"pumpportal_connected={pumpfun_listener.stats['pumpportal_connected']} "
            f"fallback_active={pumpfun_listener.stats['fallback_active']} "
            f"queue_depth={pumpfun_listener.stats.get('queue_depth', 0)} "
            f"queue_max_depth={pumpfun_listener.stats.get('queue_max_depth', 0)} "
            f"queue_full_waits={pumpfun_listener.stats.get('queue_full_waits', 0)} "
            f"payload_errors={pumpfun_listener.stats.get('payload_errors', 0)} "
            f"trade_logs_seen={pumpfun_listener.stats.get('trade_logs_seen', 0)}"
        )
        manager.heartbeat("ingestion", "Running", detail)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
    manager.heartbeat("ingestion", "Stopped", "clean shutdown")


async def run_ingestion(
    *,
    db_path: Optional[str] = None,
    duration: Optional[float] = None,
    solana_only: bool = False,
    dexscreener_interval: float = 60.0,
    pumpswap_interval: float = 120.0,
) -> PumpFunListener:
    """Run all ingestion components until stopped / duration elapses."""
    session_factory = build_session_factory(db_path)
    manager = ProviderManager(session_factory=session_factory)
    pumpswap = PumpSwapListener(
        manager, session_factory, poll_interval_seconds=pumpswap_interval
    )
    pumpfun = PumpFunListener(
        manager, session_factory, on_migration=pumpswap.handle_migration
    )
    collector = HistoricalCollector(
        manager, session_factory, poll_interval_seconds=dexscreener_interval
    )
    from ingestion.enrichment_collector import EnrichmentCollector
    enrichment = EnrichmentCollector(manager, session_factory)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            pass  # e.g. not in main thread; KeyboardInterrupt still works

    if solana_only:
        pumpfun_task = asyncio.create_task(
            manager.run_with_reconnect(
                "solana_public_rpc",
                lambda: pumpfun.run_solana_fallback(stop_event),
                stop_event,
                max_backoff=60.0,
            )
        )
    else:
        pumpfun_task = asyncio.create_task(pumpfun.run(stop_event))
    tasks = [
        pumpfun_task,
        asyncio.create_task(pumpswap.run(stop_event)),
        asyncio.create_task(collector.run(stop_event)),
        asyncio.create_task(enrichment.run(stop_event)),
        asyncio.create_task(heartbeat_loop(manager, stop_event, pumpfun)),
        # Periodic Solana RPC probe: the WS fallback only runs while
        # PumpPortal is down, so without this the provider's health row
        # would never recover from a single transient fallback failure.
        asyncio.create_task(manager.solana_probe_loop(stop_event)),
    ]
    manager.heartbeat("ingestion", "Running", "ingestion started")
    try:
        if duration:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=duration)
            except asyncio.TimeoutError:
                pass
            stop_event.set()
        else:
            await stop_event.wait()
    except (asyncio.CancelledError, KeyboardInterrupt):
        stop_event.set()
    finally:
        stop_event.set()
        for task in tasks:
            task.cancel()
        try:
            # Bounded teardown: a task stuck in a slow provider call must
            # never hang shutdown indefinitely.
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), timeout=15
            )
        except asyncio.TimeoutError:
            log.warning("some ingestion tasks did not stop within 15s; "
                        "forcing shutdown")
        await manager.close_pumpportal()
        manager.heartbeat("ingestion", "Stopped", "clean shutdown")
    return pumpfun


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None,
                        help="SQLite path (default: PUMPFUN_DB_PATH env or config)")
    parser.add_argument("--duration", type=float, default=None,
                        help="Seconds to run before a clean stop (default: until signal)")
    parser.add_argument("--solana-only", action="store_true",
                        help="Skip PumpPortal; run only the Solana RPC WS fallback")
    parser.add_argument("--dexscreener-interval", type=float, default=60.0)
    parser.add_argument("--pumpswap-interval", type=float, default=120.0)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        listener = asyncio.run(run_ingestion(
            db_path=args.db_path,
            duration=args.duration,
            solana_only=args.solana_only,
            dexscreener_interval=args.dexscreener_interval,
            pumpswap_interval=args.pumpswap_interval,
        ))
    except KeyboardInterrupt:
        return 0
    print(f"ingestion stopped; stats={listener.stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
