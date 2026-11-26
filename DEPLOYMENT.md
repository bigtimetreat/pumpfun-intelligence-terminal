# DEPLOYMENT.md — Pump.fun AI Trading Intelligence Terminal

PAPER TRADING ONLY. Everything deployed here displays SIMULATED paper
results; simulated P&L is labelled simulated in the API payloads and the UI.

## Phase 8 — Cloudflare Dashboard (deployed 2026-11-24)

- **Frontend (Cloudflare Pages):** https://pfterm.pages.dev
  (project `pfterm`, source `dashboard/frontend/` — plain HTML/CSS/JS, no build step)
- **API (Cloudflare Worker):** https://pf-term-api.bigtimetreat.workers.dev
  (worker `pf-term-api`, source `dashboard/cloudflare-worker/worker.js`)
  - `GET /health` → `{status:"ok", paper_only:true}`
  - `GET /api/snapshot` → latest snapshot from D1 (public read)
  - `POST /api/snapshot` → requires `Authorization: Bearer <SYNC_TOKEN>` (401 otherwise, verified live)
- **Database (Cloudflare D1):** `pf-term-db`, table `snapshots`
  (migration `dashboard/migrations/0001_snapshots.sql`, applied remotely; worker keeps the newest 50 snapshots)
- Worker CORS is restricted via the `PAGES_ORIGIN` var in
  `dashboard/cloudflare-worker/wrangler.toml` (set to the Pages origin).
- The frontend reads ONLY the Worker API (`window.PF_API_BASE` in
  `dashboard/frontend/index.html`). Round 4 (2026-11-25) removed the
  former static `snapshot.json` fallback: it silently rendered
  build-time data as if current whenever the API fetch failed. Now a
  failed fetch (15 s timeout + one retry) renders an explicit LIVE
  DATA UNREACHABLE state, `snapshot.json` is not deployed, and the
  Worker sends `Cache-Control: no-store` + `Vary: Origin`. The page
  shows an OFFLINE banner whenever a loaded snapshot's local engine
  heartbeat is stale or missing. (2026-11-24 fix: the frontend staleness limit is 15 minutes —
  3x the ~5-minute snapshot push interval. The original 180 s limit was
  shorter than the push interval itself, so the header flashed OFFLINE
  during normal operation. The backend's own 180 s staleness check is
  evaluated at snapshot-build time against the local 15 s heartbeat and
  is unchanged.)

### Sync configuration (local engine → Worker)

Environment variables only — no values are stored in this repo:

- `DASHBOARD_WORKER_URL` — the Worker URL above
- `DASHBOARD_SYNC_TOKEN` — must match the Worker's `SYNC_TOKEN` secret

Run one sync: `.venv/bin/python -m dashboard.sync --once`
(`--write-static` writes a local debugging copy to
`dashboard/frontend/snapshot.json`; the frontend never reads it and it
must not be deployed — round 4).
When the variables are unset the sync logs and skips — it never crashes.

**Sync token wiring (DONE in Phase 7, 2026-11-24):** a fresh random
`SYNC_TOKEN` was set on the Worker via `wrangler secret put` and the local
side written to the gitignored project `.env` (mode 600; the value is
never printed or committed). Verified live: authenticated push returned
HTTP 200 and `GET /api/snapshot` returned the pushed snapshot. To rotate,
choose a new token and set both sides to the same value:

```bash
cd dashboard/cloudflare-worker
npx wrangler secret put SYNC_TOKEN        # paste your token when prompted
# locally:
export DASHBOARD_WORKER_URL=https://pf-term-api.bigtimetreat.workers.dev
export DASHBOARD_SYNC_TOKEN=<same token>
```

Note: `dashboard/sync.py` builds its HTTPS proxy explicitly from the
standard `*_PROXY` env vars because httpx's automatic env-proxy parsing
rejects this machine's proxy URL (`InvalidURL: Invalid port`).

### Redeploy commands

```bash
# Frontend
npx wrangler pages deploy dashboard/frontend --project-name pfterm

# Worker (from dashboard/cloudflare-worker/, wrangler.toml already filled in)
npx wrangler deploy

# D1 migrations
npx wrangler d1 migrations apply pf-term-db --remote
```

Wrangler auth on this machine: pass the Cloudflare credential surrogate
as `CLOUDFLARE_API_TOKEN` plus
`CLOUDFLARE_ACCOUNT_ID=58f19c8f9d2ee737189eafa2fd52bbde` in the
environment of the `npx wrangler` subprocess (see the custom Cloudflare
connector helper). Never commit or log the token.

### Verified live on 2026-11-24

- Worker `/health` 200; `GET /api/snapshot` served the empty-state
  payload before any push and the real snapshot (with `received_at`)
  after one authenticated sync push (HTTP 200).
- `POST /api/snapshot` without a token returned HTTP 401.
- Pages URL serves the app shell with the Worker API base configured.
- Local backend: all 12 `/api/dashboard/*` endpoints returned 200 on the
  real (empty) database; full test suite green (121 passed).

## Local backend

```bash
.venv/bin/python -m uvicorn backend.main:app --port 8791
# read API: /health, /api/system/health, /api/tokens, /api/strategies/status,
# plus the 12 dashboard endpoints under /api/dashboard/*
```
