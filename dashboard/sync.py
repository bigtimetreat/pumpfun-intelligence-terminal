"""Dashboard synchronizer — Phase 8 (spec Parts 17/18).

Builds a compact summary snapshot from the local database (via the same
read functions that back the local dashboard API) and pushes it to the
Cloudflare Worker with an authenticated HTTPS POST. The local machine is
never exposed publicly; this is outbound-only.

Configuration (environment variables, never hard-coded, never logged):
  DASHBOARD_WORKER_URL   e.g. https://pf-term-api.<account>.workers.dev
  DASHBOARD_SYNC_TOKEN   bearer token matching the Worker's SYNC_TOKEN secret

When not configured the sync is disabled gracefully: it logs and skips.
The dashboard is never the authoritative source of trading data (Part 18).

Usage:
  python -m dashboard.sync --once            # build + push (if configured)
  python -m dashboard.sync --once --write-static   # also write frontend/snapshot.json
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib
from datetime import datetime, timezone

log = logging.getLogger("dashboard.sync")

FRONTEND_DIR = pathlib.Path(__file__).resolve().parent / "frontend"


def build_snapshot(db=None) -> dict:
    """Assemble the compact snapshot from the local DB (empty-safe)."""
    from backend.api import dashboard as api
    from backend.database import session as db_session

    own = db is None
    if own:
        db_session.create_all()
        db = db_session.SessionLocal()
    try:
        cc = api.command_center(db)
        # Provider status is computed ONCE here and injected into both
        # sections that render it (round-2 fix): command_center() and
        # operations() are built moments apart while the runner writes
        # health rows continuously, and their independent reads could
        # disagree within a single snapshot.
        providers_once = api.provider_statuses(db)
        cc["provider_health"] = providers_once
        scanner = api.scanner(db, limit=50)
        # Auditor page: lead with mints that actually have stored audit
        # results (most recent first). The scanner's newest tokens may
        # not have been audited yet, and leading with them made the page
        # open on a synthetic all-UNKNOWN mint even when hundreds of
        # real audits exist.
        from sqlalchemy import func as _func

        from backend.database.schema import AuditResult as _AuditResult
        audited_mints = [m for (m,) in db.query(_AuditResult.mint)
                         .group_by(_AuditResult.mint)
                         .order_by(_func.max(_AuditResult.id).desc())
                         .limit(20).all()]
        audits = {}
        for mint in audited_mints:
            audits[mint] = api.auditor(mint, db)
        for tok in scanner["tokens"]:
            if len(audits) >= 20:
                break
            if tok["mint"] not in audits:
                audits[tok["mint"]] = api.auditor(tok["mint"], db)
        operations = api.operations(db)
        operations["providers"] = providers_once
        return {
            "paper_only": True,
            "simulated": True,
            "pnl_label": "SIMULATED paper-trading P&L — not real profits",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "heartbeat": cc["last_heartbeat"],
            "system_online": cc["system_online"],
            "command_center": cc,
            "scanner": scanner,
            "deployers": api.deployers(db, limit=50),
            "wallet_graph": api.wallet_graph(db, limit=200),
            "audits": audits,
            "trades": api.trades(db, limit=50),
            "strategy_comparison": api.strategy_comparison(db),
            "entry_timing": api.entry_timing(db),
            "backtesting": api.backtesting(db, limit=20),
            "operations": operations,
            "journal": api.journal(db, q="", strategy="", limit=50),
            "experiments": api.experiments(db),
        }
    finally:
        if own:
            db.close()


def _post(httpx, url, payload, token):
    """POST JSON honouring an env proxy explicitly.

    httpx's automatic env-proxy parsing rejects some valid proxy URLs
    (observed on the build machine: 'Invalid port' from the *_PROXY vars),
    so when a proxy is configured we rebuild it with quoted userinfo and
    disable trust_env. With no proxy configured, a plain request is used.
    """
    from urllib.parse import quote, urlsplit

    proxy = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
             or os.environ.get("ALL_PROXY") or os.environ.get("all_proxy"))
    headers = {"Authorization": f"Bearer {token}"}
    if not proxy:
        return httpx.post(url, json=payload, headers=headers, timeout=20)
    s = urlsplit(proxy)
    if s.username and s.hostname:
        port = f":{s.port}" if s.port else ""
        proxy = (f"{s.scheme}://{quote(s.username, safe='')}:"
                 f"{quote(s.password or '', safe='')}@{s.hostname}{port}")
    with httpx.Client(proxy=proxy, trust_env=False, timeout=20) as client:
        return client.post(url, json=payload, headers=headers)


def push_snapshot(snapshot: dict) -> bool:
    url = os.environ.get("DASHBOARD_WORKER_URL", "").rstrip("/")
    token = os.environ.get("DASHBOARD_SYNC_TOKEN", "")
    if not url or not token:
        log.info("dashboard sync not configured (DASHBOARD_WORKER_URL / "
                 "DASHBOARD_SYNC_TOKEN unset) — skipping push")
        return False
    import httpx  # local import so --help works without deps

    try:
        resp = _post(httpx, f"{url}/api/snapshot", snapshot, token)
        if resp.status_code == 200:
            log.info("snapshot pushed to worker (%s)", resp.status_code)
            return True
        log.warning("worker rejected snapshot: HTTP %s", resp.status_code)
        return False
    except Exception as exc:  # never crash the caller
        log.warning("snapshot push failed: %s", type(exc).__name__)
        return False


def write_static(snapshot: dict, path: pathlib.Path | None = None) -> pathlib.Path:
    path = path or (FRONTEND_DIR / "snapshot.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    return path


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description="Push a dashboard snapshot to Cloudflare")
    ap.add_argument("--once", action="store_true", help="build one snapshot and push it")
    ap.add_argument("--write-static", action="store_true",
                    help="also write dashboard/frontend/snapshot.json (local debugging copy ONLY — "
                         "the deployed frontend never reads it; removed as a fallback in round 4)")
    args = ap.parse_args()
    if not args.once:
        ap.print_help()
        return 0
    snapshot = build_snapshot()
    if args.write_static:
        log.info("static snapshot written to %s", write_static(snapshot))
    pushed = push_snapshot(snapshot)
    log.info("sync complete: pushed=%s heartbeat=%s", pushed, snapshot["heartbeat"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
