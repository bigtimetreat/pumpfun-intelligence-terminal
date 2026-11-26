# ARCHITECTURE MAP — Pump.fun AI Trading Intelligence Terminal

Companion to `COMPREHENSIVE_AUDIT.md` (Phase 1 audit, 2026-11-26). Describes the
system **as it actually is in code**, including where the running shape differs
from the documentation. All components are paper-only: no wallet, signing, or
transaction-submission code exists anywhere in the tree.

## 1. System diagram

```
                        ┌─────────────────────── this VM ───────────────────────┐
                        │                                                       │
  PumpPortal WSS ───────┼──► ingestion/pumpfun_listener ──┐                     │
  (creates+migrations)  │        │ fallback               │                     │
  Solana public WSS ────┼──► ingestion (logsSubscribe     │                     │
  Solana public HTTPS ──┼──►  + getTransaction, probe)    │                     │
  Shyft HTTPS ──────────┼──► ingestion/enrichment_        │                     │
  (public RPC fallback) │    collector (stages A–D)       │                     │
  DexScreener HTTPS ────┼──► ingestion/historical_        │                     │
                        │    collector + pumpswap poller  │                     │
                        │              │                  ▼                     │
                        │              │        ┌───────────────────┐           │
                        │              └───────►│  SQLite DB        │           │
                        │                       │  data/pumpfun.db  │           │
                        │                       │  28 tables        │           │
                        │                       └─────────▲─────────┘           │
                        │                                 │                     │
                        │   runner/paper_trader.py (ONE asyncio process)      │
                        │   ┌──────────────────────────────────────────────┐  │
                        │   │ supervise loop (1 s poll):                   │  │
                        │   │  token processing → feature_engine →         │  │
                        │   │  auditor (token_safety) → deployer flush     │  │
                        │   │  sniper horizons · observation strategies ·  │  │
                        │   │  wallet following · exit sweep (30 s) ·      │  │
                        │   │  alerts (60 s) · state publish (60 s)        │  │
                        │   │ market_state.py (reconstructed curve state)  │  │
                        │   │ execution/* (simulators, fill engine)        │  │
                        │   │ risk/* (limits, sizing, exit manager)        │  │
                        │   │ heartbeat (15 s) · sync push (300 s)         │  │
                        │   └──────────────────────┬───────────────────────┘  │
                        │                          │ snapshot JSON (Bearer)   │
                        └──────────────────────────┼──────────────────────────┘
                                                   ▼
                        Cloudflare Worker (pf-term-api) ──► D1 (snapshots, ≤50 kept)
                                                   ▲
                        Pages frontend (pfterm.pages.dev, app.js fetch-only)

  Supervision: systemd pumpfun-terminal.service (Restart=always, enabled)
               + pumpfun-watchdog.timer (5 min) ── currently BROKEN, see audit F-01
  Local read API: backend/main.py (FastAPI, separate process, on demand only)
```

## 2. Module map and dependencies

### config / foundation
- `backend/core/config.py` — YAML loaders (`settings`, `providers`,
  `strategies`, `risk_limits`), all `lru_cache`d; the only validation is
  `paper_only is True`. Consumed by the backend API and monitoring; the runner
  reads the same YAMLs through it but never checks the paper-only flag.
- `config/settings.yaml` (paper_only, DB path, logging, dead `dashboard_sync.*`
  keys), `config/providers.yaml` (endpoints, Shyft env-var *name*, plan notes),
  `config/strategies.yaml` (spec summary — stale `not_started` statuses, omits
  operative thresholds), `config/risk_limits.yaml` (limits; exit keys unwired).

### database
- `backend/database/schema.py` — all 28 SQLAlchemy tables (single source of
  schema truth; `create_all` in `session.py`, no migrations framework).
- `backend/database/session.py` — engine/sessionmaker for `data/pumpfun.db`.
- `backend/models/__init__.py`, `backend/schemas/__init__.py` — **empty files**;
  the API uses schema classes directly.

### ingestion (`ingestion/`)
- `provider_manager.py` — connection factory (PumpPortal single-connection
  lock, manual HTTP-CONNECT proxy tunnel for websockets, Solana WS connect,
  60 s `getHealth` probe loop, provider health/heartbeat recording),
  deterministic `backoff_delay` (no jitter), `run_with_reconnect`.
  Reads `SHYFT_RPC_URL` from the environment (value never logged).
- `pumpfun_listener.py` — PumpPortal primary loop; Solana `logsSubscribe`
  fallback; per-create `getTransaction` decode; migration forwarding.
- `pumpswap_listener.py` — graduation detection by DexScreener polling
  (newest-30 ungraduated mints, 120 s).
- `transaction_parser.py` — payload → `TokenCreated`/`MigrationRecord`;
  raw-first persistence into `token_events`/`tokens` with signature dedupe;
  Borsh metadata decode; heuristic mint/creator selection on the Solana path.
- `historical_collector.py` — DexScreener market observations (despite the
  name, a poller, not a backfiller): `priority_mints()` (open positions first)
  + newest-30 rotation, 60 s cycles → `market_observations`.
- `enrichment_collector.py` — staged RPC pipeline (A authorities via one
  batched `getMultipleAccounts`; B holders; C create-tx backfill: slot, block
  time, measured dev buy; D same-slot bundle measurement from balance deltas),
  `RpcRateLimiter` with 429 lockouts, Shyft-primary/public-fallback `_rpc`,
  per-stage cooldowns, re-audit after each stage.
- `run_listener.py` — standalone ingestion entry point (tasks + heartbeat +
  probe); tasks are created and never supervised.

### intelligence (`intelligence/`)
- `deployer_analyzer.py` — per-creator point-in-time metrics (`metrics_as_of`)
  and stored profiles; creator classification. Called by the runner's 60 s
  flush and by `feature_engine`.
- `reputation_engine.py` — reputation/risk scores (weighted, shrunk toward 50,
  k=5) and dump probability with a stated basis.
- `bundle_detector.py` — same-slot aggregation over stored events.
  **Production-dead** (test-only caller); the live bundle path is enrichment
  Stage D.
- `insider_detector.py` — insider concentration/sell pressure from stored rows;
  writes back into the bundle row during analysis.
- `funding_analyzer.py` / `wallet_graph.py` — funding-edge construction and
  connected-component clusters over `wallet_relationships`; inputs are empty
  on free data (0 rows, no production writer of `funding_events`).
- `token_history.py`, `common.py` — history queries and shared helpers.

### auditor (`auditor/`)
- `token_safety.py` — runs 7 check functions, classifies the overall verdict
  (REJECTED / HIGH_RISK / INSUFFICIENT_DATA / WARNING / SAFE_FOR_RESEARCH).
  The "eighth layer" (`liquidity_lock_burn`) is covered inside the single
  `liquidity` check and synthesised as UNKNOWN by the dashboard API.
- Checks: `mint_authority.py`, `freeze_authority.py` (authority snapshots);
  `developer_holdings.py`, `holder_concentration.py`, `delegation_auditor.py`
  (holder snapshots); `liquidity_auditor.py` (liquidity snapshots);
  `bundle_auditor.py` (bundle observations). Thresholds in `common.py`.
  Rule: missing data ⇒ UNKNOWN, never PASS — with the bundle-layer exception
  documented as audit finding F-06/F-26.

### scoring (`scoring/`)
- `feature_engine.py` — point-in-time feature builder over stored tables;
  stamps each feature with `feature_available_at`; strategies consume a
  `FeatureView` that hides anything newer than the decision time.
- `launch_score.py` — weighted 0–100 score (missing feature = neutral half
  weight) + the ALIVE/ORGANIC/FLUSH/NOT_CHASING creator benchmark (kept out
  of the score).
- `probability_model.py` — refuses output below 30 labelled outcomes; above
  that emits the global base rate labelled `BASE_RATE_PLACEHOLDER`.
- `calibration.py` — reliability bins / ECE utilities; unused by `predict()`.

### strategies (`strategies/`)
- `base_strategy.py` — `Strategy` protocol, `Decision` (BUY/WAIT/REJECT/EXIT),
  `FeatureView` point-in-time guard.
- `launch_sniper.py` — slot-0 whitelist, 7 horizons × 3 variants (constants in
  code, not YAML).
- `graduation_dip.py`, `momentum_confirmation.py`, `hybrid_adaptive.py`,
  `wallet_following.py` — see the audit §3 for entry logic and the exact
  reasons each has never traded.
- Strategies hold no state, no sizing, no cooldowns; the runner owns all three.

### execution (`execution/`)
- `bonding_curve_simulator.py` — constant-product virtual curve; verified
  launch constants; fee-on-input (buy) / fee-on-output (sell); graduation at
  85.005 SOL net; partial-fill capping at `real_tokens_remaining`.
- `pumpswap_simulator.py` — pool swaps with the 3 verified fee anchors of the
  25-tier schedule (interpolated, never invented).
- `transaction_costs.py` — venue fee split (1.25% = 0.30 creator + 0.95
  protocol) + simulated network costs (0.001505 SOL/attempt).
- `price_impact.py` — spot/impact helpers over curve state.
- `fill_engine.py` — orders priced against the state at `landing_time`
  (decision + assumed latency, default 900 ms); applies intervening trades
  when the provider supplies them.
- `paper_executor.py` — per-strategy in-memory ledger + positions; fills via
  the fill engine; unsellable handling (proceeds ≤ dust ⇒ position flagged,
  headline value 0); realised PnL from net liquidation proceeds. **The ledger
  is not persisted** (audit F-10).

### risk (`risk/`)
- `portfolio_limits.py` — entry gate: bankroll, position/exposure caps,
  concurrency, DB-backed daily-loss halt, 120 s stale-entry block,
  account-loss halt input.
- `position_sizing.py` — `min(0.5, 10% × exit-liquidity, 5% × bankroll)`.
- `exit_manager.py` — rule order: signal exits → stop-loss −25% → (benchmark:
  fixed +100% TP) / (creator_baseline: sell 50% at 2× → 40% trailing) →
  time exit 3 h if gain <+5%. Constants hard-coded; YAML exit keys unwired.
- `emergency_controls.py` — file-backed global/per-strategy halt
  (`data/emergency_halt.json`); blocks entries, never exits.

### runner (`runner/`)
- `paper_trader.py` — the whole live system in one process (see §3 loops).
  Also: position restore with USD-baseline re-anchoring, `_augment_features`
  (DexScreener-derived features), `_route_buy` (risk + sizing + execute),
  `_process_observation` → exit management, `_sweep_time_exits` (30 s),
  `_flush_deployer_metrics` (60 s), snapshot build + push (300 s), alerts
  (60 s), daily report.
- `market_state.py` — `ReconstructedStateProvider`: seeds curve state from
  create events, rescales by sqrt of DexScreener USD price ratios between
  observations, seeds PumpSwap state at migration from tracked net SOL.
  No `intervening_trades`; `get_state` ignores `at_time`.

### monitoring (`monitoring/`)
- `health.py` — `health_summary()` from stored rows (component staleness at
  180 s, provider last-success = max across rows); CLI used by
  `scripts/health_check.sh` (manual only, invoked by nothing scheduled).
- `alerts.py` — provider-outage / emergency-halt / daily-loss-halt checks.
- `audit_log.py` — appends alert rows; swallows its own write failures.

### backend API (`backend/`)
- `main.py` — FastAPI app: `/health`, `/api/system/health`, `/api/tokens`,
  `/api/strategies/status` (hard-codes `not_started` — audit F-17), dashboard
  router. Not part of the always-on path; the dashboard sync imports its
  functions in-process inside the runner.
- `api/dashboard.py` — snapshot section builders for all 12 dashboard pages;
  `provider_statuses()` is the single source for provider status in both
  views; `_price_position()` prices open positions from the latest
  `market_state_snapshots` row (no age check — audit F-31).

### dashboard (`dashboard/`)
- `sync.py` — builds the snapshot (same functions as the local API) and POSTs
  it to the Worker with the Bearer sync token; `--write-static` remains as a
  labelled local debugging copy only.
- `cloudflare-worker/worker.js` — validates `paper_only === true`, stores the
  snapshot in D1 (table from `migrations/0001_snapshots.sql`, newest 50 kept),
  serves `GET /api/snapshot` and `/health`; sends `Cache-Control: no-store`
  and `Vary: Origin` on JSON; CORS restricted to the Pages origin when the
  variable is set, `*` otherwise.
- `frontend/` — `index.html`, `app.js`, `styles.css` (no `snapshot.json` —
  deleted in round 4). `app.js` fetches the Worker API only, 15 s timeout +
  one retry, explicit LIVE DATA UNREACHABLE state on failure; OFFLINE when the
  loaded heartbeat is >900 s old; exponential price formatting below 1e-4.

### backtesting / analytics
- `backtesting/` — event-replay runner, SOL-native `state_replay.py`
  (replays `market_state_snapshots` in a scratch DB), walk-forward splits with
  a structurally untouchable test set, performance metrics, experiment
  manager (versioned, approval-gated configs). 6 runs exist in the DB.
  *(Not read line-by-line in this audit — see COMPREHENSIVE_AUDIT Appendix B.)*
- `analytics/` — daily/weekly Markdown reports (SIMULATED-labelled), strategy
  comparison, trade journal queries including missed opportunities.
  *(Same caveat.)*

### scripts / ops
- `start.sh` (legacy nohup launcher, pid-file guard), `stop.sh`,
  `health_check.sh` (pid + health CLI + alerts dry-run), `backup.sh`
  (sqlite `.backup` or `cp` fallback; unscheduled), `deploy_dashboard.sh`,
  `watchdog.sh` (**broken** — audit F-01), `systemd/` (runner unit
  `Restart=always` + watchdog service/timer; installed copies in
  `/etc/systemd/system/` are byte-identical and enabled).

## 3. Processes and loops (authoritative cadence table)

| # | Loop / task | Where | Cadence | Supervised by |
|---|---|---|---|---|
| 1 | Supervise loop | `paper_trader._supervise_loop` | 1 s poll | process itself |
| 2 | Exit sweep | inside supervise | 30 s | — |
| 3 | Alerts check | inside supervise | 60 s | — |
| 4 | Deployer flush, state publish, daily report | inside supervise | 60 s | — |
| 5 | Wallet-following evaluation | inside supervise | 300 s | — |
| 6 | Observation-strategy throttle | per (strategy, mint) | 60 s | — |
| 7 | Heartbeat | `paper_trader._heartbeat_loop` | 15 s nominal (94–108 s measured under backlog) | nobody |
| 8 | Dashboard sync | `paper_trader._sync_loop` | 300 s | nobody |
| 9 | PumpPortal listener | `pumpfun_listener.run` | continuous | reconnect loop (see F-02/F-03) |
| 10 | Solana WS fallback | `pumpfun_listener.run_solana_fallback` | continuous | listener loop |
| 11 | Solana health probe | `provider_manager.solana_probe_loop` | 60 s | nobody |
| 12 | DexScreener observations | `historical_collector.run` | 60 s | nobody |
| 13 | Graduation polling | `pumpswap_listener.run` | 120 s | nobody |
| 14 | Enrichment cycles | `enrichment_collector.run` | 20 s cycles | nobody |
| 15 | Runner process | systemd `pumpfun-terminal.service` | Restart=always, RestartSec=15 | systemd |
| 16 | Watchdog | systemd timer → `scripts/watchdog.sh` | 5 min | **broken (F-01)** |
| 17 | Backups | `scripts/backup.sh` | manual only | — |

## 4. Data flow (one token's life)

1. **Detect** — PumpPortal create payload (or Solana logs + `getTransaction`)
   → parser → raw `token_events` row + `tokens` row (status CREATED).
2. **Process** — supervise loop takes newest unprocessed tokens (≤25/cycle):
   features built point-in-time → one-shot audit (7 checks over whatever
   snapshots exist — usually none yet) → deployer marked dirty → sniper
   horizons scheduled (decision_time = create + 200…3000 ms).
3. **Enrich** — enrichment stages A–D bank authority/holder/liquidity/bundle
   snapshots over time (newest-300 window, open positions first) and re-audit
   after each stage; deployer metrics flushed every 60 s.
4. **Observe** — DexScreener poller records `market_observations` (open
   positions first, then newest-30); `market_state` rescales reconstructed
   state by observation ratios; states published to `market_state_snapshots`
   every 60 s.
5. **Decide** — sniper on its horizon schedule; dip/momentum/hybrid on new
   observations and migrations (60 s throttle); wallet following every 300 s.
   Every decision lands in `strategy_decisions` with its reason.
6. **Execute** — BUY → risk gate (`portfolio_limits`) → sizing → fill engine
   prices at landing state → `paper_orders`/`paper_fills`/`paper_positions`;
   the post-fill state is pushed back into the state provider.
7. **Exit** — per-observation exit management + 30 s time-exit sweep →
   closing fill → `paper_trades` with net PnL; journal rows throughout
   (`trade_journal`, ~81 k rows, mostly rejections/decisions context).
8. **Publish** — every 300 s the runner builds the dashboard snapshot from
   the DB and pushes it to the Worker → D1 → Pages.

## 5. Database tables (28) and relationships

Only three enforced foreign keys exist: `paper_fills.order_id →
paper_orders.id`, `trade_journal.trade_id → paper_trades.id`,
`backtest_results.run_id → backtest_runs.id`. Everything else is a string join
(`mint`, `creator_wallet`, `strategy`). Row counts: audit snapshot ~17:30 UTC
2026-11-26.

| Table | Rows | Content / keyed by |
|---|---|---|
| tokens | 1,128 | One row per detected launch; `mint` UNIQUE, creator_wallet, slot (8.4% filled), status |
| token_events | 1,170 | Raw events, raw-first; UNIQUE(signature), UNIQUE(event_id); source-tagged |
| creators | 480 | One row per creator wallet |
| deployer_metrics | 2,247 | Append-only point-in-time deployer scores per creator (all rows `as_of` NULL in practice) |
| wallets | 0 | Wallet registry — never populated |
| wallet_relationships | 0 | Funding/cluster edges — never populated |
| funding_events | 0 | No production writer exists |
| bundle_observations | 4 | Same-slot measurements per mint (Stage D) |
| holder_snapshots | 11 | Top-10 / dev-holdings per mint |
| authority_snapshots | 879 | Mint/freeze authority per mint (879 distinct mints) |
| liquidity_snapshots | 11 | Pool state per mint; locked/burned always NULL |
| market_observations | 2,787 | DexScreener USD price observations per mint |
| market_state_snapshots | 5,815 | Runner-exported reconstructed states (dashboard pricing source) |
| feature_snapshots | 42,257 | Decision-time features + launch score per mint |
| audit_results | 14,007 | Per-check + verdict rows per audit run (7 stored check names) |
| strategy_decisions | 91,279 | Every BUY/WAIT/REJECT per strategy/mint with reason |
| paper_positions | 24 | Open/closed simulated positions (strategy, mint) |
| paper_orders | 196 | Simulated orders; UNIQUE(client_order_id) |
| paper_fills | 43 | Fills; FK → paper_orders |
| paper_trades | 24 | Trade lifecycle + `net_pnl_sol` |
| trade_journal | 81,100 | Journal entries; FK → paper_trades (nullable; 81,057 rows are rejection context) |
| backtest_runs | 6 | SOL-native state-replay runs |
| backtest_results | 6 | Per-run results; FK → backtest_runs |
| experiment_configs | 5 | Versioned strategy configs (approval-gated) |
| system_health | 1,580 | Component heartbeats (ingestion, paper_trader) |
| provider_health | 3,365 | Per-provider ok/outage rows + last_success_at |
| agent_activity | 0 | Defined, indexed, never written |
| audit_logs | 132 | Alert/ops audit rows |

Schema quirk worth knowing: every model's `created_at` column is bound to a
Python attribute named `_ts_` in `schema.py`; the dashboard API reads it via
`getattr(r, "_ts_", None)`.

## 6. External dependencies

- **Runtime**: Python 3.12, asyncio, SQLAlchemy + SQLite, FastAPI (local API
  only), websockets, httpx. Node 24 + wrangler for the dashboard deploy.
- **Free data**: PumpPortal WSS (keyless), Solana public RPC (HTTPS/WSS),
  Shyft HTTPS (free tier, key in `.env` only), DexScreener REST (keyless).
- **Unavailable / not held**: Helius (no account), Shyft/Bitquery streaming,
  Yellowstone gRPC — all paywalled; the design's fallbacks cover the gaps at
  lower fidelity.
- **Platform**: Cloudflare Pages + Worker + D1 (free tier) for the dashboard;
  systemd for supervision; this VM's egress is proxy-mediated (websockets use
  a manual CONNECT tunnel in `provider_manager.py`).
- **Part 2B technology audit**: 28 GitHub repos evaluated in
  `github_integrations/` (3 A-essential: solana-py, solders, Optuna; the
  flagged `zldp2002/solana-pumpfun-bot` wallet-stealer is E-rejected and its
  identifiers are hard-stop strings in the dependency report).
