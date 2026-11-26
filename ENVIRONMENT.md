# Part 24 — Environment Inspection (performed 2026-11-24, before implementation)

## Operating system and resources
- OS: Ubuntu 24.04.5 LTS, Linux 7.0.0-44-generic, x86_64.
- CPU: 4 cores visible (shared/throttled allocation on this VM — treat sustained capacity as modest; design for low CPU: single websocket, batched DB writes).
- RAM: 7.7 GiB total (~7 GiB available at inspection).
- Disk: 150 GB volume, 145 GB free. Ample for SQLite research DB + historical cache.
- Continuous running: feasible. Long-running processes survive via the runtime's background-process supervision; start/stop scripts provided. The VM persists between sessions. Caveat: heavy parallel workloads are CPU-throttled, so ingestion is designed as a single async process, not many workers.

## Programming tools present
- Python 3.12.3 (system). Project uses its own venv at `.venv/`.
- Node.js v24.22.1 + npx 10.9.4 (used for wrangler / Cloudflare deploys).
- git 2.43.0.
- Preinstalled Python packages: pandas 2.1.4 (system), numpy 1.26.4, plotly 5.15.0, PyYAML 6.0.1.
- Installed into project venv from PyPI (all free, pinned in requirements.txt): FastAPI, uvicorn, SQLAlchemy, aiosqlite, pydantic, httpx, websockets, scikit-learn, networkx, pytest, pytest-asyncio.

## Cloudflare access
- Cloudflare connector is configured and verified working (two Pages projects, `pfbp` and `pfraw`, were deployed from this machine earlier on 2026-11-24 via wrangler + the connector's credential surrogate; the token value is never printed or stored in this repo).
- Account ID on file for wrangler subprocesses. Free tier only: Pages + Workers + D1 free quotas are sufficient for a telemetry dashboard.

## Data providers — genuinely checked from this machine (2026-11-24)
| Provider | Result | Status |
|---|---|---|
| Solana public RPC (api.mainnet-beta.solana.com) | `getSlot` returned a live slot | FREE & OPERATIONAL — primary no-key fallback (HTTP + websocket logsSubscribe) |
| PumpPortal (pumpportal.fun) | HTTPS 200 | FREE tier reachable; websocket creates+migrations are free per their docs; trades are metered (0.01 SOL / 10k events) so the design subscribes to creates/migrations and samples trades only for shortlisted mints. ONE websocket connection only (multiple → 1-hour ban) — provider manager enforces a single connection. |
| Helius | 401 without API key | FREE TIER EXISTS BUT REQUIRES KEY SIGNUP — no key is held and no account will be created autonomously. Treated as UNAVAILABLE until Garret supplies a free key. Public-RPC fallback covers the gap. |
| DexScreener API | 403 to a bare urllib request (bot-UA filtering); expected to work with a browser User-Agent | FREE, rate-limited (300 req/min pairs) — enrichment/cross-check only; adapter sets a proper UA and treats failures as data outages, never fabricated data. |
| Shyft / Bitquery | Not probed live; both gate gRPC/streaming behind paid tiers per framework research | UNAVAILABLE WITHOUT PAID ACCESS for streaming; documented, not used. |
| Yellowstone gRPC | No free endpoint available without a provider account | UNAVAILABLE (free). Websocket fallback used instead. |
| Jito | Documentation public; bundle submission is a live-trading action | DOCS ONLY — not used; this system never submits transactions. |
| GitHub API | 200 unauthenticated | FREE & OPERATIONAL for Part 2B research. |
| PyPI | 200 | FREE & OPERATIONAL. |

## Which services can be used without payment
PyPI packages, Solana public RPC (HTTP+WS), PumpPortal free websocket (creates/migrations), DexScreener free REST, GitHub API, Cloudflare free tier (Pages/Workers/D1). Everything else is documented as unavailable/paid and is not silently substituted.

## Historical data sources genuinely accessible
- Live collection going forward (our own recorder) — the primary dataset; point-in-time by construction.
- DexScreener pair snapshots for graduated tokens (polling-grade, not sub-second).
- Solana public RPC transaction history for specific mints/signatures (rate-limited; suitable for targeted backfill, not bulk sub-second replay).
- NOT available free: bulk sub-second historical trade streams (Bitquery/Shyft/Helius paid). Consequence, stated plainly: the 200 ms–3 s entry-timing experiment can only be validated on forward-collected live data, not on purchased history. The backtester is honest about the precision of whatever dataset it is fed.

## Safety posture
Paper-trading only, enforced in code: there is no wallet, keypair, or signing code anywhere in this project, and the execution package contains no transaction-submission path. Simulated capital only (10 SOL fictional bankroll per strategy).
