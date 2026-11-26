# CHANGELOG — Pump.fun AI Trading Intelligence Terminal

Paper trading only throughout. All dates 2026-11-24 (the build was
executed in one continuous programme on that date, in the Document 1
Part 21 build order).

## Phase 9 — Reliability (2026-11-24)
- Added `tests/test_acceptance.py`: every Document 1 Part 20 acceptance
  item mapped to an automated test — new tests for token detection/storage,
  duplicate events, unknown-authority and missing-liquidity auditor
  behaviour, five-strategy independent decisions, duplicate client_order_id
  rejection, P&L reconciliation recomputed from stored fills/fees,
  dashboard returning seeded DB records, dashboard offline on stale
  heartbeat (and online on fresh), restart without losing history, and a
  static scan proving no signing/submission code path exists; pre-existing
  coverage referenced rather than duplicated.
- Added `tests/test_recovery.py`: SQLite online-backup + restore with
  history intact, backup-of-missing-DB failure, auditor behaviour on
  corrupt/missing snapshots, and runner restart semantics on a temp DB
  (storage idempotent; no duplicate token/event rows).
- Final documentation: TEST_RESULTS.md, KNOWN_ISSUES.md, CHANGELOG.md,
  RESEARCH_NOTES.md; README.md corrected to the final state.

## Phase 8 — Dashboard (2026-11-24)
- Twelve dashboard pages (FastAPI read API + static frontend), deployed
  to Cloudflare Pages at https://pfterm.pages.dev with a Worker API and
  D1 snapshot store; authenticated local→Worker→D1 sync chain proven
  live (401 without token, 200 with). See DEPLOYMENT.md.

## Phase 7 — Paper trading runner (2026-11-24)
- `runner/paper_trader.py`: one async process running ingestion,
  watchlist audit/score, all five strategies, risk/sizing, paper
  executor, exit manager, journal, heartbeat, alerts, daily report and
  5-minute dashboard sync. Honest state reconstruction in
  `runner/market_state.py` (create events, own fills, DexScreener ratios;
  no fabricated state). `monitoring/` (health, alerts, audit log) and
  `scripts/` (start/stop/health/backup/deploy). Live smoke run: real
  tokens processed, paper BUYs filled, clean shutdown.

## Phase 6 — Research (2026-11-24)
- Event-replay backtester with point-in-time FeatureStore and no
  survivorship filtering (dead/unsellable mints stay in results),
  walk-forward splits with a structurally untouchable test set, Part 14
  metrics before AND after costs, versioned experiment configs, four
  baselines, the Part 22 status classifier, trade journal with queryable
  missed opportunities, and SIMULATED-labelled daily/weekly reports.

## Phase 5 — Execution (2026-11-24, built with Phase 4)
- Bonding-curve and PumpSwap simulators with verified constants, fee
  calculations (fee-on-input convention), slippage/price-impact model,
  fill engine that re-prices at landing-time state (queue-position cost),
  failed/partial fills, exit manager, and the paper executor with
  per-strategy bankrolls tracked from fills only.

## Phase 4 — Strategies (2026-11-24)
- Five independent strategies: launch sniper (feature-whitelist enforced
  by test), graduation dip, momentum confirmation, hybrid adaptive, and
  wallet following (risk-adjusted evidence bar, not recent-P&L chasing).

## Phase 3 — Intelligence (2026-11-24)
- Deployer database and point-in-time deployer metrics, wallet
  relationship graph, funding analysis, bundle detection (observed facts
  kept separate from inferred relationships), insider detection, and the
  eight-layer token safety auditor (missing data = UNKNOWN, never PASS).

## Phase 2 — Data collection (2026-11-24)
- PumpPortal websocket listener (keyless, single-connection enforced),
  Solana websocket fallback (decoded real creates), transaction parser,
  provider manager with proxy tunnelling and health/outage recording,
  DexScreener market observations. Live-verified against real launches.

## Phase 1 — Foundation (2026-11-24)
- Project structure, YAML config (settings/providers/strategies/risk),
  SQLite schema for all 27 Part 18 tables, FastAPI backend skeleton,
  paper-only enforcement in the config loader.

## Phase 2B — GitHub research (2026-11-24)
- Document 2 research: 28 repositories evaluated and registered
  (3 essential / 4 useful / 8 experimental / 11 unnecessary / 2 rejected,
  including one confirmed wallet-stealer). See
  `github_integrations/GITHUB_TECHNOLOGY_REPORT.md` and
  `github_integrations/SECURITY_AUDIT.md`.

## Phase 0 — Environment inspection (2026-11-24)
- Part 24 inspection: OS/tools/disk, Cloudflare access, and genuine
  free-vs-paid status of every data provider, recorded in ENVIRONMENT.md.
