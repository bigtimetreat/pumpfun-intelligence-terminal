# COMPREHENSIVE AUDIT — Pump.fun AI Trading Intelligence Terminal

**Phase 1 (full audit, no modifications).** Audited 2026-11-26, ~17:30–17:40 UTC,
against the local tree (identical to the published repository
`github.com/bigtimetreat/pumpfun-intelligence-terminal`) plus read-only evidence
from the live SQLite database (`data/pumpfun.db`) and `logs/runner.log`.

**Method.** Six parallel read-only audit passes (ingestion/providers; strategies;
execution/risk; intelligence/auditor/scoring; runner/operations; backend/database/
dashboard) plus the project documentation. No existing file was modified; no
process was stopped, restarted, or signalled by the audit; the database was only
opened read-only (`mode=ro` / `immutable=1`) or queried on a copy. Counts are
point-in-time snapshots of a live system and shift by small amounts between
queries; the DB snapshot used for most figures is ~17:30 UTC, 2026-11-26.

**Paper-only verification.** The system contains no wallet, keypair, secret,
signing, or transaction-submission code. Greps across `execution/`, `risk/`,
`runner/market_state.py`, and the config files (for `sign`, `send_transaction`,
`keypair`, `secret`, `private_key`, `wallet`, `mnemonic`, `seed_phrase`) return
only docstrings *denying* such code, the word "signed" in a price-impact comment,
and exit "signals". A "fill" is a deterministic simulation persisted to `paper_*`
tables. `backend/core/config.py:20,32-36` hard-codes `PAPER_ONLY = True` and
raises unless `config/settings.yaml` sets `paper_only: true` — that flag is the
only config validation performed, and the runner itself never checks it; the
paper-only property in practice rests on the absence of live-trading code, which
this audit confirms. **Verdict: paper-only CONFIRMED.**

---

## Executive summary

The terminal's core simulation math is sound and its honesty mechanisms
(UNKNOWN-never-PASS, unsellable valued at 0, point-in-time feature filtering,
landing-time repricing engine) are genuinely implemented. It is nevertheless not
currently a working trading-research system, for reasons that are mostly
structural rather than algorithmic:

1. **It is down again — by its own watchdog.** The systemd watchdog added on
   2026-11-26 queries a table that does not exist (`component_heartbeats`), so it
   computes an infinite heartbeat age on every run and restarts the runner every
   ~5 minutes (`scripts/watchdog.sh:9`; `logs/watchdog.log`). Each restart faces
   ≥33 minutes of backlog reprocessing, so the system never catches up.
2. **No market data has arrived since 2026-11-25 02:58 UTC.** All three
   providers have recorded zero successes since then; post-restart attempts fail
   with proxy-shaped TLS errors (`SSL: WRONG_VERSION_NUMBER`, handshake
   timeouts). The process is "active" while ingesting nothing.
3. **Four of five strategies are structurally incapable of trading** on the data
   the pipeline actually produces (Section 3). Only `launch_sniper` can fire,
   and its live record is 19 closed trades, 0 wins, −0.117652 SOL.
4. **The recorded price series carry almost no real price discovery** — entries
   and exits repeat identical launch-constant prices across unrelated tokens, so
   even the sniper's losing record may be measuring the reconstruction method
   more than the market.
5. The earlier rounds' headline fixes (observation priority, time-exit sweep,
   restart re-anchoring, dashboard fallback removal, price formatting, Shyft
   wiring) are **present in code and regression-tested** — but the same
   starvation pattern survives in three other places (graduation polling,
   enrichment window, non-position observation rotation).

The master findings list (Section 9) contains **22 CONFIRMED BUGS, 9 LIKELY
BUGS, 19 DESIGN LIMITATIONS, 9 DATA SOURCE LIMITATIONS, and 5 STRATEGY
HYPOTHESES**.

---

## 1. Complete project architecture

Single-machine, single-writer design:

- **Runner** (`runner/paper_trader.py`, 1,323 lines): one asyncio process that
  hosts ingestion, token processing, all five strategies, risk/sizing, the paper
  executor, the exit manager, journaling, heartbeats, alerts, a daily report,
  and a 300 s dashboard sync. Supervised (since 2026-11-26) by systemd
  (`pumpfun-terminal.service`, `Restart=always`) plus a 5-minute watchdog timer.
- **Ingestion** (`ingestion/`): PumpPortal websocket (creates + migrations,
  keyless), Solana public-RPC websocket fallback + HTTP, DexScreener REST
  polling, and an enrichment collector (Shyft HTTP primary, public RPC fallback)
  that banks authority/holder/liquidity/bundle snapshots and re-audits tokens.
- **Intelligence & auditor** (`intelligence/`, `auditor/`, `scoring/`):
  deployer profiles and reputation, bundle/insider measurement, wallet graph,
  an eight-layer (seven stored checks) token safety auditor, launch scoring,
  and a base-rate probability placeholder.
- **Strategies** (`strategies/`): five independent strategy classes evaluated
  by the runner against point-in-time feature snapshots.
- **Execution & risk** (`execution/`, `risk/`): bonding-curve and PumpSwap
  simulators, a fill engine with landing-time repricing, portfolio limits,
  position sizing, exit manager, file-backed emergency halt.
- **Storage**: one SQLite database (`data/pumpfun.db`, 28 tables, only 3 real
  foreign keys — everything else joins on unconstrained strings).
- **Read API** (`backend/main.py`, FastAPI): local read endpoints plus the
  dashboard snapshot builder (`backend/api/dashboard.py`).
- **Dashboard**: `dashboard/sync.py` builds a snapshot from the same functions
  as the local API and POSTs it to a Cloudflare Worker
  (`dashboard/cloudflare-worker/worker.js`), which stores it in D1; the Pages
  frontend (`dashboard/frontend/app.js`) fetches the latest snapshot from the
  Worker. Full detail in `ARCHITECTURE_MAP.md`.

## 2. Modules and dependencies

| Area | Modules | Depends on |
|---|---|---|
| config | `backend/core/config.py`; `config/*.yaml` | PyYAML; `lru_cache`d loaders |
| database | `backend/database/schema.py` (28 ORM tables), `session.py` | SQLAlchemy, SQLite |
| ingestion | `provider_manager.py`, `pumpfun_listener.py`, `pumpswap_listener.py`, `transaction_parser.py`, `historical_collector.py`, `enrichment_collector.py`, `run_listener.py` | websockets (via manual proxy CONNECT tunnel), httpx, schema |
| intelligence | `deployer_analyzer.py`, `reputation_engine.py`, `bundle_detector.py`, `insider_detector.py`, `funding_analyzer.py`, `wallet_graph.py`, `token_history.py`, `common.py` | schema |
| auditor | `token_safety.py` + 7 check modules, `common.py` | snapshot tables |
| scoring | `feature_engine.py`, `launch_score.py`, `probability_model.py`, `calibration.py` | schema, intelligence |
| strategies | `base_strategy.py` + 5 strategy modules | scoring features, config |
| execution | `bonding_curve_simulator.py`, `pumpswap_simulator.py`, `fill_engine.py`, `paper_executor.py`, `price_impact.py`, `transaction_costs.py` | schema |
| risk | `exit_manager.py`, `portfolio_limits.py`, `position_sizing.py`, `emergency_controls.py` | config, schema |
| runner | `paper_trader.py`, `market_state.py` | all of the above |
| monitoring | `health.py`, `alerts.py`, `audit_log.py` | schema, config |
| backend API | `main.py`, `api/dashboard.py` | FastAPI, schema |
| dashboard | `sync.py`, `frontend/app.js`, `cloudflare-worker/worker.js` | backend API functions, Cloudflare |
| backtesting | `historical_runner.py`, `state_replay.py`, `walk_forward.py`, `point_in_time.py`, `performance_metrics.py`, `experiment_manager.py` | schema, strategies, execution |
| analytics | `daily_report.py`, `weekly_review.py`, `strategy_comparison.py`, `trade_journal.py` | schema |

Circular-dependency pressure is concentrated in the runner: it imports every
subsystem and also *is* the scheduler, the state provider, and the sync client.

## 3. The five strategies — entry/exit logic and why four never trade

Common facts: no strategy contains its own cooldowns or position limits; those
live in the runner (60 s per-(strategy,mint) evaluation throttle for
observation-driven strategies; 300 s wallet-following sweep) and in
`risk/portfolio_limits.py` (applied only *after* a BUY decision, so the risk
manager explains none of the zero-trade results). No strategy emits EXIT in live
operation; all exits come from `risk/exit_manager.py`. Inputs come from
`scoring/feature_engine.py:build_features` (stored tables only) plus
`runner/paper_trader.py:_augment_features` (DexScreener-derived price features).

### 3.1 launch_sniper — the only trader
- **Entry** (`strategies/launch_sniper.py`): slot-0 feature whitelist only
  (authorities, dev buy, creator allocation, reputation, classification);
  evaluated at 7 horizons (200–3000 ms) × 3 hard-coded variants
  (balanced: dev-buy ≤10%, reputation ≥40; strict: ≤5%, ≥60, unknown rejected;
  dev_buy_zero: 0.0%, ≥0). Point-in-time enforcement is physical (non-whitelisted
  keys are never read) and test-proven.
- **Record**: ~33,000 BUY decisions → 24 filled BUY orders (153 BUY orders
  rejected downstream), 19 closed trades, **0 wins, −0.117652 SOL**. Exits are
  dominated by the 3 h time-exit at −1.1% to −4.6% and by stop-loss gap-throughs
  (−70.4%, −31.4% worst cases).
- **Strict variant**: the reputation ≥60 threshold exists (`launch_sniper.py:38`).
  The owner-facing claim that observed scores "top out ~56" is **refuted** — the
  DB maximum is 63.1098 — but only **1 of 480 creators** reaches ≥60 and strict
  recorded **0 BUYs**, because `reputation_engine.py` shrinks scores toward 50
  with prior weight k=5 (a 1-launch creator caps at 58.3). Effectively impossible,
  not literally impossible.
- The three variants share one `strategy_id`, one bankroll, one 5-position cap
  and one `(strategy, mint)` position key — they are not the independent
  portfolios `config/strategies.yaml` describes.

### 3.2 graduation_dip — zero trades, two stacked causes
- **Entry** (`strategies/graduation_dip.py:14-23`): audit not REJECTED/HIGH_RISK;
  locked+burned ≥99% (UNKNOWN ⇒ REJECT); pool age ≥10 min; dev <5%; top-10 <25%;
  largest bundle group <5; insider <15%; dip 10–35% from the 10-min high;
  sell/buy ratio ≤1.5; `sell_pressure_stabilising` true.
- **Cause 1 (data)**: locked/burned comes only from `liquidity_snapshots`, which
  holds 11 rows with `locked_pct`/`burned_pct` NULL in all 11. Result:
  **2,835 of 2,835 decisions are the single REJECT "liquidity security UNKNOWN"**.
- **Cause 2 (code)**: `sell_pressure_stabilising`, `unique_sell_buy_ratio_5m`
  and `largest_bundle_group_size` are produced by **no live code path** (grep:
  only this strategy and hand-seeded tests reference them). Even with liquidity
  data, the strategy would WAIT forever.

### 3.3 momentum_confirmation — zero trades, features never built
- **Entry** (`strategies/momentum_confirmation.py`): audit gate; strictly
  increasing `unique_buyers_series` ending ≥40; improving
  `buy_sell_imbalance_series` ending >0; sustained `tx_count_series`;
  `price_swing_pct` ≤30%.
- **Cause**: of its six inputs only `volume_series` and `price_swing_pct` are
  ever built live. The four series features exist nowhere in
  `feature_engine.py` or `_augment_features`. The scalar substitutes are empty
  at the source: across 42,317 feature snapshots, `max(unique_buyers) = 0` and
  `buy_sell_imbalance` is never non-NULL, because `feature_engine` counts
  buyers/buys/sells from `token_events` payloads but stored events are
  CREATE/MIGRATION only. **A BUY is structurally unreachable** (1,780 WAIT +
  1,055 REJECT, 0 BUY).

### 3.4 hybrid_adaptive — zero trades, both BUY branches unreachable
- **Entry** (`strategies/hybrid_adaptive.py:13-14,51-68`): branch (i)
  reputation ≥70 + dev-buy ≤10%; branch (ii) confirmed (`unique_buyers` ≥40 and
  `buy_sell_imbalance` >0) + reputation ≥35.
- **Cause**: branch (i) — 0 of 480 creators reach reputation 70 (max 63.11;
  shrinkage caps even a perfect 3-launch creator at 68.75). Branch (ii) — the
  same empty buyer data as §3.3 (`unique_buyers` max 0, imbalance always NULL).

### 3.5 wallet_following — zero trades, inert by construction
- **Entry** (`strategies/wallet_following.py:18-21`): mirror a wallet with
  ≥30 trades, profit factor ≥1.3, drawdown ≤40%, unsellable rate ≤0.20.
- **Cause**: the runner hard-codes `"wallet_stats": {}` (`paper_trader.py:832`)
  and its activity lookup only recognises BUY/SELL/TRADE events, which the free
  feed never stores. Result: 3,416 of 3,416 decisions are WAIT "no
  followed-wallet activity". No code anywhere populates wallet statistics.
  (Also documented as `KNOWN_ISSUES.md` #6.)

## 4. Data providers and their actual capabilities

| Provider | Transport | Actually used for | Limits as configured | Reconnection |
|---|---|---|---|---|
| PumpPortal | WSS `wss://pumpportal.fun/api/data` | `subscribeNewToken`, `subscribeMigration` | One connection only (class-level lock; more ⇒ 1 h ban), ping 20 s | Listener loop, backoff cap 60 s — **but see F-02/F-03: a healthy fallback blocks retry indefinitely, and a data-dead socket is never detected** |
| Solana public RPC | HTTPS + WSS `api.mainnet-beta.solana.com` | WS `logsSubscribe` fallback, per-create `getTransaction`, 60 s `getHealth` probe, enrichment fallback | **No limiter** on the WS/getTransaction/probe paths; enrichment limiter only | Fallback wrapper records outage; probe loop 60 s |
| Shyft | HTTPS JSON-RPC (env `SHYFT_RPC_URL`, value never in code/config) | Enrichment/backfill primary | Free+ 10 req/s; code paces ~6.7 req/s (0.15 s floor) | Per-call fallback to public; Shyft suspends 60 s doubling to 900 s on failure |
| DexScreener | HTTPS REST `/latest/dex/tokens/<mint>` | Market observations; graduation polling | No limiter/backoff; 0.25 s per-mint sleep in two independent pollers; "~300 req/min" exists only as a comment | Fixed-interval loops (60 s / 120 s); 429 treated as a per-mint outage |

Provider health truth (DB): last successes — dexscreener 2026-11-25 02:58:16 UTC,
solana_public_rpc 02:58:12, pumpportal 01:22:21. **Zero successes for any
provider since 02:58 on 2026-11-25**; all 180 provider-health rows written on
2026-11-26 are outages, with `SSL: WRONG_VERSION_NUMBER` / handshake-timeout
errors (this VM's egress is proxy-mediated; the failures are proxy-shaped).
PumpPortal's `last_success_at` also understates its real last delivery: its
health "ok" is logged on connect/subscribe, and pumpportal-sourced token events
continued until 02:56:28 — ~94 minutes after its last "ok" row.

## 5. Database tables and relationships

28 tables defined in `backend/database/schema.py`; the live DB contains exactly
the same 28 (verified against `sqlite_master`). Only **3 real foreign keys**
exist (`paper_fills.order_id`, `trade_journal.trade_id`,
`backtest_results.run_id`); all other linkage is by unconstrained strings
(mint, creator_wallet, strategy). Row counts at audit snapshot (~17:30 UTC
2026-11-26): tokens 1,128; token_events 1,170; creators 480; deployer_metrics
2,247; authority_snapshots 879; holder_snapshots 11; liquidity_snapshots 11;
bundle_observations 4; wallets 0; wallet_relationships 0; funding_events 0;
market_observations 2,787; market_state_snapshots 5,815; feature_snapshots
42,257; audit_results 14,007; strategy_decisions 91,279; paper_positions 24;
paper_orders 196; paper_fills 43; paper_trades 24; trade_journal 81,100;
backtest_runs 6; backtest_results 6; experiment_configs 5; system_health 1,580;
provider_health 3,365; audit_logs 132; agent_activity 0 (defined, never
written). Full table-by-table map in `ARCHITECTURE_MAP.md`.

## 6. Background processes and continuous loops

All inside the single runner process unless noted (`runner/paper_trader.py`):

| Loop | Cadence | Failure behaviour |
|---|---|---|
| Supervise loop | 1 s poll; sub-ticks: exit sweep 30 s, alerts 60 s, deployer flush / state publish / daily report 60 s | Cycle wrapped in try/except (errors counted, logged, loop continues); heavy sub-steps have no internal yields — measured supervise cycle ≈100 s under backlog |
| Heartbeat loop | 15 s nominal | The heartbeat call is **not** wrapped; if it throws, the task dies unobserved. Measured gaps 94–108 s during backlog |
| Dashboard sync loop | 300 s | Push failures caught and counted; loop survives |
| PumpPortal listener / Solana fallback | continuous WS | See F-02/F-03 |
| Solana health probe | 60 s | Records outage rows |
| DexScreener historical collector | 60 s | Per-cycle catch; a store error aborts the cycle |
| PumpSwap graduation poller | 120 s | Per-cycle catch; one mint's error aborts the rest of the cycle |
| Enrichment collector | 20 s cycles, staged A–D | Per-cycle catch; Stage A non-429 errors abort the whole cycle (F-21) |
| Wallet-following evaluation | 300 s (inside supervise) | Per-mint wrapped |
| systemd watchdog timer | 5 min | **Broken — restarts the runner every tick (F-01)** |
| Dashboard Worker/D1/Pages | on push / on fetch | Stateless |

Task supervision gap: `paper_trader.run()` awaits only the stop event; created
tasks are gathered only at shutdown. A dead heartbeat or ingestion task produces
no log, no alert, and no restart while the process keeps "running".

## 7. Error handling and recovery mechanisms

- **Provider layer**: deterministic exponential backoff `min(1·2^n, cap)`
  (no jitter anywhere); PumpPortal single-connection lock; Solana fallback;
  per-call Shyft→public fallback; enrichment `RpcRateLimiter` with 429 lockouts
  (45 s doubling to 900 s, fail-fast during lockout, cleared by any success).
- **Ingestion robustness**: malformed JSON payloads are skipped; parsers return
  None rather than fabricate; create events are stored raw before parsing
  (events with `mint=None` under RPC 429 bursts are kept for later backfill).
- **Runner**: per-mint try/except around token processing, sniper evaluation,
  observations, and exits; supervise cycle fully wrapped; emergency halt is
  file-backed (`data/emergency_halt.json`) and survives restarts; positions are
  restored from DB on startup with USD-baseline re-anchoring (round-3 fix,
  present and regression-tested).
- **Recovery weaknesses**: in-memory processed-token/sniper sets make startup
  reprocessing non-resumable (F-18); the executor's bankroll ledger is *not*
  restored (F-10); exit bookkeeping (peak, sold-half) resets on restore;
  monitoring alerts are written by the runner itself, so a dead runner alerts
  nobody (and did not, for 38 h); `monitoring/audit_log.py` swallows its own
  write failures; health recording swallows DB exceptions by design.
- **Backups**: `scripts/backup.sh` is manual only — no schedule, no rotation,
  no integrity check, and a plain-`cp` fallback against a live DB (a hot `cp`
  taken during this audit failed `integrity_check`; the one real backup, from
  2026-11-24 21:18, passes). Restore has only ever been exercised as a unit
  test of an equivalent Python mechanism, never against the real backup.

## 8. Configuration thresholds (all material values)

- **Risk** (`config/risk_limits.yaml`): bankroll 10 SOL/strategy; max position
  0.5 SOL; max concurrent positions 5/strategy; max total exposure 2.5 SOL;
  max daily simulated loss 1.0 SOL; emergency account-loss halt at 30% of
  bankroll (−3.0 SOL); stale-entry block >120 s. The YAML's exit parameters
  (stop_loss 25, 2x sell 50%, trailing 40%, time exit 3 h) are **not wired** —
  `risk/exit_manager.py:23-29` hard-codes the same values and the runner
  constructs `ExitManager()` with no arguments (F-15 in §9 list numbering —
  see "Exit parameters in YAML are decorative").
- **Exit manager** (`risk/exit_manager.py`): stop-loss −25%; fixed TP +100%
  (benchmark variant only); at 2× sell 50%; trailing stop 40% after the partial;
  time exit 3 h if gain <+5%. All labelled EXPERIMENTAL.
- **Sizing** (`risk/position_sizing.py`): `min(0.5 SOL, 10% × estimated exit
  liquidity, 5% × bankroll)`. Live filled buys are uniformly 0.0472–0.0473 SOL
  because the "exit liquidity" input is the round-trip payout of one max-size
  buy, not pool depth (F-16).
- **Execution**: curve fee 1.25%/side (0.30% creator + 0.95% protocol), charged
  on input for buys and on output for sells — matches the verified pump.fun
  convention; PumpSwap encodes only 3 verified fee anchors (1.25% / 1.20% /
  0.30%) of the real 25-tier schedule (not invented; mid-range fees are
  overstated, i.e. conservative); simulated network costs 0.001505 SOL per
  attempt (priority 0.0005 + tip 0.0010 + base 0.000005), charged even on
  simulated landing failures; assumed landing latency 900 ms; simulated failure
  rate defaults to 0.0 and is never set live (F-19).
- **Curve constants** (`execution/bonding_curve_simulator.py:29-35`): 30 virtual
  SOL / 1,073,000,000 virtual tokens / 793,100,000 real tokens / 1B supply;
  graduation at 85.005 SOL net (115.005 virtual). All match the verified
  launch state; spot at launch = 2.795e-8 SOL.
- **Auditor** (`auditor/common.py:17-24`, EXPERIMENTAL): dev holdings PASS <5%;
  top-10 PASS <25% / FAIL ≥40%; liquidity PASS needs locked+burned ≥99%;
  bundle WARNING ≥5 wallets or ≥0.15 concentration, FAIL ≥10 or ≥0.30;
  delegation WARNING 1 / FAIL ≥2. Overall verdict: any critical FAIL
  (mint/freeze/dev-holdings) ⇒ REJECTED; any other FAIL ⇒ HIGH_RISK; ≥2 UNKNOWN
  ⇒ INSUFFICIENT_DATA; 1 UNKNOWN or any WARNING ⇒ WARNING; all PASS ⇒
  SAFE_FOR_RESEARCH. Live result: 13,867 of 14,007 audit rows are
  INSUFFICIENT_DATA; SAFE_FOR_RESEARCH has never occurred.
- **Scoring**: launch score weights (reputation 20, authority 15, holder
  inverse 15, insider inverse 15, liquidity 10, dev-holdings inverse 10, buyer
  diversity 10, imbalance 5; missing feature = neutral 0.5 of weight).
  Probability model refuses output below 30 labelled outcomes
  (`MIN_LABELLED = 30`) — but see F-13.
- **Reputation**: `raw = 100·(0.40·graduation + 0.30·survival + 0.30·perf)`,
  shrunk toward 50 with k=5. Live distribution over 480 creators: median
  49.1667, 302 creators at exactly 49.1667, max 63.1098.
- **Runner cadences**: §6 table. **Dashboard**: snapshot push 300 s; frontend
  OFFLINE threshold 900 s (3× push interval); backend heartbeat staleness 180 s;
  provider staleness 900 s.
- **Settings drift**: `config/settings.yaml` `dashboard_sync.*` (enabled: false,
  60 s) is ignored — the runner syncs on env vars + 300 s. `config/strategies.yaml`
  still marks every strategy `status: not_started` and omits the operative
  thresholds, which live only as code constants.

## 9. Known bugs and incomplete features — master findings list

### CONFIRMED BUGS

- **F-01. Watchdog restarts the runner every ~5 minutes.**
  `scripts/watchdog.sh:9` queries `MAX(created_at) FROM component_heartbeats`;
  that table does not exist (the real table is `system_health`). The exception
  path prints age 999999, so every timer tick runs `systemctl restart`.
  Evidence: `logs/watchdog.log` — restarts at 17:03, 17:08, 17:13, 17:19, 17:24,
  17:29, 17:35 UTC on 2026-11-26, all "age 999999s"; matching journal stop/start
  pairs (stops take 18–68 s). The supervision added to fix the 38 h outage is
  itself now the largest source of downtime.
- **F-02. A healthy Solana fallback permanently blocks PumpPortal retry.**
  `ingestion/pumpfun_listener.py:226-265`: after any PumpPortal failure the
  listener runs the fallback, which loops `while not stop_event.is_set()`; the
  PumpPortal retry code is only reached after the fallback *fails*. No periodic
  PumpPortal re-probe exists anywhere. A transient drop + a stable fallback =
  PumpPortal never returns for the life of the process.
- **F-03. No idle-data watchdog on PumpPortal.** `_run_pumpportal_once`
  (`pumpfun_listener.py:93-114`) treats a 5 s `recv()` timeout as `continue`,
  forever; "subscribed" success is recorded immediately after `send()`, before
  any data arrives. A ping-alive, data-dead connection never falls back and
  never records an outage.
- **F-04. Enrichment Stage D (bundle measurement) is unreachable when Stages
  A–C have no work.** `_cycle()` returns early at
  `ingestion/enrichment_collector.py:827-831`, before Stage D's candidates are
  computed (line ~888). Tokens needing only a bundle measurement get none until
  unrelated earlier-stage work appears.
- **F-05. A pre-existing public-RPC lockout suspends Shyft by misattribution.**
  `enrichment_collector.py:389-393,418`: `acquire()` runs before the endpoint
  request; if a public lockout is active, the Shyft attempt raises
  `RateLimitedError` before any Shyft traffic, and `_rpc` suspends Shyft for
  ≥60 s anyway.
- **F-06. Zero-evidence bundle measurement becomes an auditor PASS.**
  `aggregate_same_slot_buys` returns concentration 0.0 when no wallet has a
  positive delta — including when **zero** same-slot transactions were fetched
  (`enrichment_collector.py:193-194`). All 4 live `bundle_observations` have
  count 0 / concentration 0.0 with method text stating 0 transactions fetched,
  yet `auditor/bundle_auditor.py` scores that as PASS: the DB holds 5
  `bundle_insider` PASS rows, all for these 4 mints. This is missing data
  becoming PASS, violating the auditor's stated hard rule.
- **F-07. Partial-exit trades record wrong PnL.** On a partial sell the
  executor credits proceeds and removes proportional basis, but
  `PaperTrade.net_pnl_sol` is written only at final close as
  final proceeds − final basis share (`execution/paper_executor.py:183-203`),
  omitting the partial leg entirely. This also corrupts the DB-backed
  daily-loss halt. Latent live: no partial sell has occurred yet (43 fills =
  24 buys + 19 sells, all full).
- **F-08. `sold_half_at_2x` is set before execution.** `risk/exit_manager.py:86-88`
  sets the flag inside `evaluate()`; if `execute_exit` then fails (unsellable /
  landing failure) the 50% sale is never retried and the trailing stop arms as
  if it had happened (`runner/paper_trader.py:1025-1040` only logs the failure).
- **F-09. Signal-driven exits are dead in live operation.** The exit manager
  implements dev-selling / insider-selling / liquidity-deterioration SELL_ALL
  exits (`risk/exit_manager.py:63-73`), but the only live caller passes
  `signals={}` unconditionally (`runner/paper_trader.py:1020-1021`). They fire
  only in unit tests.
- **F-10. The executor's bankroll ledger is not rebuilt on restart.**
  `balance()` derives solely from the in-memory `_ledger`
  (`execution/paper_executor.py:82-86`); `_restore_positions` restores positions
  but never the ledger. After any restart: balance resets to 10 SOL per
  strategy, sizing uses inflated capital, the −30% account-loss halt input
  resets to ~0, and a restored position's eventual sale credits proceeds
  against a cost never debited in-process. (With F-01 restarting the runner
  every ~5 minutes, this is continuously live.)
- **F-11. Graduation-dip confirmation features are produced by no live code.**
  `sell_pressure_stabilising`, `unique_sell_buy_ratio_5m`,
  `largest_bundle_group_size` appear only in `strategies/graduation_dip.py`
  and hand-seeded tests. Even if liquidity data appeared, the strategy would
  WAIT forever at `graduation_dip.py:80`.
- **F-12. Momentum-confirmation series features are never built.**
  `unique_buyers_series`, `buy_sell_imbalance_series`, `tx_count_series`,
  `insider_selling_trend` exist only in `strategies/momentum_confirmation.py`
  and tests; `feature_engine.py` and `_augment_features` never produce them.
  BUY is structurally unreachable.
- **F-13. The probability placeholder emits 1.0 on live data.** The ≥30-label
  gate is met by 80 labelled outcomes that are **all positive** (78 GRADUATED +
  2 PUMPSWAP_ACTIVE; zero tokens ever reach a FAILED/INACTIVE status, so no
  negative label can exist). `scoring/probability_model.py:41-42` would return
  base rate 80/80 = 1.0 — a meaningless "probability" from a one-sided label set.
- **F-14. The sniper's suspicious-creator REJECT can never fire.**
  `strategies/launch_sniper.py:69` tests `classification == "suspicious"`;
  `intelligence/deployer_analyzer.py:classify_creator` emits
  `repeatedly-suspicious` (and the `creators` table contains no `suspicious`
  value). Dead check.
- **F-15. Exit parameters in `risk_limits.yaml` are decorative.** The runner
  constructs `ExitManager()` with no arguments; the hard-coded constants in
  `risk/exit_manager.py:23-29` govern. `load_limits()` merges the YAML only
  into `PortfolioLimits`, which never reads the exit keys. Values coincide
  today, so behaviour is right by accident; editing the YAML changes nothing.
  (Sign convention also differs: YAML +25 vs code −25.0.)
- **F-16. Position sizing's "exit liquidity" input is misdefined.**
  `risk/position_sizing.py` describes available exit depth, but
  `runner/paper_trader.py:144-155` supplies the round-trip payout of one
  max-size (0.5 SOL) buy — a near-constant ~0.47 SOL on a launch curve
  regardless of depth. Every filled live buy is 0.0472–0.0473 SOL (~10.6× below
  the 0.5 cap); depth-scaling never happens and the 2.5 SOL exposure cap can
  never bind (5 × 0.047 ≈ 0.24 SOL).
- **F-17. `/api/strategies/status` hard-codes `not_started`.**
  `backend/main.py` returns `"status": "not_started"` for every strategy while
  launch_sniper has 24 paper trades in the DB.
- **F-18. Startup backlog reprocessing is unbounded and non-resumable.**
  `_processed_tokens`/`_sniper_pending`/`_sniper_done` are in-memory only, so
  every restart re-queues the newest 500 tokens at 25/cycle, each with 21
  already-due sniper evaluations (7 horizons × 3 variants), features rebuilt
  per (mint, horizon). Measured: supervise cycles ≈100 s, ≥33 min of degraded
  operation per restart; across all 2026-11-26 restarts the stop-stats are
  near-identical (tokens_processed 75–100, observations_processed 0,
  sync_pushes 0) — the backlog front is re-decided and abandoned each time.
  Combined with F-01, the system can never catch up.
- **F-19. Simulated landing failures are disabled live.** `simulated_failure_rate`
  defaults to 0.0 (`execution/paper_executor.py:73`) and `PaperTrader` never
  passes a rate (`runner/paper_trader.py:213-216`). Only tests exercise it.
- **F-20. Heartbeat starvation persists despite the cooperative-yield fix.**
  Yields exist only *between* supervise sub-steps (`paper_trader.py:461-479`);
  the heavy sub-steps have none. Measured `paper_trader` heartbeat gaps of
  94–108 s against the 15 s cadence during backlog (DB `system_health`,
  2026-11-26).
- **F-21. A Stage A non-429 HTTP error aborts the entire enrichment cycle.**
  In `ingestion/enrichment_collector.py`, `resp.raise_for_status()` sits
  outside the retry/penalty try block (~line 433); `_fetch_mint_facts` is
  called unwrapped in Stage A, so one such failure skips Stages B–D for that
  cycle, caught only by the collector's generic handler.
- **F-22. SQLite writer contention reaches strategy code.** Repeated
  `sniper evaluation failed … sqlite3.OperationalError: database is locked`
  tracebacks in `logs/runner.log` (e.g. 2026-11-26 17:31:57–17:32:42, 4 in the
  current run). A plain `cp` of the live DB during this audit likewise failed
  `integrity_check` (hot journal) — the single-writer assumption is fragile
  under the runner's own write load.

### LIKELY BUGS

- **F-23. Shyft/public limiter isolation leaks.** A Shyft success calls the
  shared limiter's `reward()` (`enrichment_collector.py:447-448`), clearing a
  public-endpoint lockout/streak — contradicting the isolation comment at
  lines 406-412; and when Shyft is suspended, public fallback calls are still
  paced at the Shyft floor (0.15 s, cap 2.0 s) instead of the public-safe
  profile (2.0 s / 30 s), because the limiter is chosen once at construction.
- **F-24. Public transport errors are penalised as rate limits.** Any transport
  exception with `penalize=True` triggers the 45–900 s lockout
  (`enrichment_collector.py:424-428`), and the 3-attempt in-place retry then
  dies immediately on the lockout check — retries are effectively 1, and a
  proxy hiccup is treated as a rate-limit event.
- **F-25. One bad PumpPortal payload can tear down the primary feed.**
  `handle_pumpportal_payload` is called unwrapped in the receive loop
  (`pumpfun_listener.py:105-114`); persistence swallows only `IntegrityError`,
  so any other DB error from one payload closes the websocket and flips the
  listener into fallback mode.
- **F-26. The bundle auditor PASSes on partial evidence.** If only count *or*
  only concentration is present, the NULL field is silently ignored and PASS
  is reachable (`auditor/bundle_auditor.py:12-19`); UNKNOWN requires both NULL.
- **F-27. The deployer point-in-time audit trail is void in production.** All
  2,266 live `deployer_metrics` rows have `as_of IS NULL` because the sole
  production caller passes no `as_of` (`runner/paper_trader.py:1172`); rows
  accumulate undeduplicated (300 of 480 creators have multiple rows), so "the
  score as of time T" cannot be reconstructed from the stored table.
- **F-28. Insider analysis is not point-in-time and mutates data while
  analysing.** `intelligence/insider_detector.py:30-36` uses the latest bundle
  row regardless of `as_of`, and lines 55-57 write back and commit
  `insider_sell_pressure` during a read analysis. Separately, 1,981 of 14,007
  audit rows have `audited_at IS NULL` with no identified writer, silently
  breaking timestamp-based "latest audit" logic.
- **F-29. Async task deaths are invisible.** `paper_trader.run()` never
  monitors its created tasks; `_heartbeat_loop`'s heartbeat call is unwrapped;
  ingestion tasks in `ingestion/run_listener.py:109-141` are likewise
  unsupervised (never awaited, no done-callbacks). A dead task logs nothing
  until shutdown.
- **F-30. Duplicate-runner protection is incidental.** The pid-file guard lives
  only in `scripts/start.sh:15-23`; the systemd unit overwrites the pid file
  without checking it, and the Python process has no instance lock. Mixed
  systemd + manual starts can run two writers against one SQLite file.
- **F-31. The dashboard prices open positions from state of any age.**
  `backend/api/dashboard.py:_price_position()` uses the latest
  `market_state_snapshots` row with no age check or staleness flag: at audit
  time, positions 13/14/15 are valued from a state exported 2026-11-25
  02:57:57 — ~38.5 h old. Only the note's timestamp betrays the age.

### DESIGN LIMITATIONS

- **F-32. Landing-time repricing is a no-op in live operation.** The fill
  engine genuinely reprices at landing (test-proven), but the live
  `ReconstructedStateProvider` (`runner/market_state.py`) implements no
  `intervening_trades` and its `get_state()` ignores `at_time`; decision and
  landing states are fetched inside one synchronous `execute()` call, so
  nothing can change between them. Queue-position cost exists only at
  observation granularity. (Documented in the module itself.)
- **F-33. Exit decisions trigger on mark/spot, not on exit value.** The runner
  passes `state.spot_price` to the exit manager (`paper_trader.py:1017`); the
  executor's full-exit `valuation()` is never called by the runner. TP/SL/
  trailing/time triggers therefore ignore own-size impact and fees, although
  executed exits and realised PnL are honestly repriced.
- **F-34. Exit evaluation has no staleness gate and a coverage hole.** The 30 s
  sweep only re-evaluates positions aged ≥3 h, evaluating against the last
  (possibly stale) state and recording `mark_stale` only as a journal note. A
  position <3 h old whose mint stops being observed receives no SL/TP/trailing
  checks at all until it ages into the sweep; if the provider has no state,
  the exit check is skipped (logged, but invisible in DB/journal). The 120 s
  stale check in `risk/portfolio_limits.py` applies to entries only.
- **F-35. Restart resets exit bookkeeping.** Restored positions get
  `peak_price = entry_price` and `sold_half_at_2x = False`
  (`runner/paper_trader.py` ~430-437): a position that already sold half can
  sell half again at 2×, trailing stops measure from entry rather than the
  true peak, and restored cost basis drops entry network costs.
- **F-36. Sniper variants are not independent experiments.** 3 variants × 7
  horizons share one `strategy_id`, bankroll, 5-position cap, and
  `(strategy, mint)` position key (`execution/paper_executor.py:110` returns
  `duplicate_position_open`). 33,000 BUY decisions collapsed into 24 fills +
  153 rejected orders — the "identical bankroll per strategy for fair
  comparison" in `config/strategies.yaml` does not hold within the sniper.
- **F-37. The migration fee is never deducted; venue transition is external.**
  `MIGRATION_FEE_SOL = 0.015` is defined (`execution/bonding_curve_simulator.py:35`)
  but used nowhere; a graduation-capping partial buy does not transition the
  position's venue in the executor — pool conversion happens only via the
  provider's migration event (`runner/market_state.py:seed_graduated`).
- **F-38. No jitter in any backoff; all non-websocket loops are fixed-interval.**
  `ingestion/provider_manager.py:168-170,389-415`.
- **F-39. No shared DexScreener budget.** Two independent pollers each sleep
  0.25 s/mint with separate clients; a 429 becomes a per-mint outage row and
  the sweep continues at the same pace.
- **F-40. Starvation windows persist outside the fixed position path.** The
  round-3 fix protects open positions, but: the DexScreener rotation for
  non-position tokens is still newest-30 with no round-robin (a token pushed
  out is never observed again); the PumpSwap graduation checker still uses
  newest-30 (`ingestion/pumpswap_listener.py:83-97`); the enrichment queue is
  drawn only from the newest 300 tokens (`enrichment_collector.py:459-478`),
  which has permanently orphaned the 242 oldest tokens (ids 1–300: 242 have no
  authority snapshot and, absent an open position, can never re-enter).
- **F-41. Provenance degrades at persistence.** PumpPortal creates carry no
  chain/event time (parser sets only observation/processing times,
  `ingestion/transaction_parser.py:165-181`); `TokenEvent.observed_at` merges
  provider-observation and local-processing times; PumpPortal bonding-curve/
  pool fields are parsed but stored only in the raw payload, not on the
  `Token` row; migration events never set `event_time`.
- **F-42. SAFE_FOR_RESEARCH is unreachable on live free data by construction.**
  The enrichment collector deliberately writes liquidity snapshots with
  locked/burned NULL (`enrichment_collector.py:636-654` — the value is copied
  from reconstructed state, not observed), capping the liquidity check at
  WARNING; live locked/burned is non-NULL in 0 of 11 rows. Combined with
  coverage (holder/liquidity 11 of 1,128 mints), no token can ever be SAFE.
- **F-43. `intelligence/bundle_detector.analyze_bundle` is dead code in
  production.** Its only caller is a test; it depends on payload allocation
  fields the live pipeline does not store. The real bundle path is the
  enrichment collector's balance-delta method.
- **F-44. Backups are manual, unscheduled, unrotated, and undrilled.**
  `scripts/backup.sh` has no timer/cron anywhere; its fallback is a plain `cp`
  of a live DB; the newest backup (2026-11-24 21:18) predates the 38 h outage.
  Restore is verified only by a unit test of an equivalent mechanism.
- **F-45. Alerting cannot outlive the thing it monitors.** Alerts are a log
  line plus a DB row, produced inside the runner; there is no external
  notification path (no email/webhook/push). When the runner died on
  2026-11-25, alerting died with it for 38 h.
- **F-46. Point-in-time leaks in deployer metrics.** Against the module's own
  "hard requirement" (`intelligence/deployer_analyzer.py:7-9`): historical
  graduation/failure is computed from each token's *current* `status`
  (`:167-170`), `suspicious_launches` is counted with no `as_of` filter
  (`:212-214`), events with NULL time are always included, and
  `compute_and_store` derives creator first/last-seen from all tokens
  regardless of `as_of`. Negligible at live sub-3 s horizons; material in
  backtests, where these metrics feed decisions about the past.
- **F-47. Schema integrity is by convention only.** 3 foreign keys in 28
  tables; `agent_activity` is defined and indexed but never written;
  `backend/models/__init__.py` and `backend/schemas/__init__.py` are empty
  files (the API uses `schema.py` classes directly).
- **F-48. Health aggregation can mask a stalled component.**
  `backend/api/dashboard.py:_heartbeat()` takes the max heartbeat across all
  components; `monitoring/health.py` loads the full `system_health` and
  `provider_health` tables on every call (1,580+ rows and growing).
- **F-49. Config loads are unvalidated and cached.** Only `paper_only` is
  checked; providers/strategies/risk YAML return unchecked; all loaders are
  `lru_cache`d, so config edits silently require a restart.
- **F-50. The one-shot audit.** The runner audits each mint once, at first
  processing — before enrichment exists (`runner/paper_trader.py:553-560`);
  only the enrichment collector's re-audit ever updates that first verdict.
  249 mints' latest audits are 7/7 UNKNOWN; 867 have exactly the 2 authority
  checks measured.

### DATA SOURCE LIMITATIONS

- **F-51. Shared-egress public-RPC rate limiting.** The VM's egress IP is
  shared; per-method budgets sit near zero for minutes, then open briefly
  (`ingestion/enrichment_collector.py:17-32`). This — not code — capped
  enrichment at 879 authority / 11 holder / 11 liquidity / 4 bundle snapshots
  over 1,128 tokens.
- **F-52. All providers unreachable since 2026-11-25 02:58 UTC.** Post-restart
  attempts fail with `SSL: WRONG_VERSION_NUMBER` and handshake timeouts —
  the signature of the proxy-mediated egress path breaking, not of three
  independent provider outages. 180/180 provider-health rows on 2026-11-26
  are outages. (Root cause is in the egress/proxy layer, outside the repo.)
- **F-53. PumpPortal free tier is creates + migrations only.** Per-trade data
  is metered; there is no per-trade stream, which is the root data cause
  behind wallet_following's inertness and the empty buyer/imbalance features
  (F-12's scalar side). The 1-connection rule also means a second process
  must never open a competing connection.
- **F-54. DexScreener gives USD prices, not curve state.** `runner/market_state.py`
  reconstructs state from USD price *ratios* between observations (sqrt-ratio
  rescale preserving k, first observation only anchors, all movement
  attributed to the tracked venue, other traders' fees ignored, migrated
  pools' `sol_reserve` = tracked net SOL bought = a lower bound). Absolute
  SOL price levels after creation are not observable from the free data.
- **F-55. Slot coverage is 8.4%.** `tokens.slot` is NULL for 1,033 of 1,128
  tokens; PumpPortal create payloads carry no slot, and create-transaction
  backfill reached only 95 tokens.
- **F-56. Bundle measurement window is tiny.** `getSignaturesForAddress`
  limit 40 plus a cap of 6 same-slot transactions fetched; if the create
  signature has scrolled out of the 40, the token is unmeasurable that attempt.
- **F-57. Wallet-graph inputs do not exist on free data.** `funding_events`,
  `wallet_relationships`, `wallets` are all 0 rows and no production code
  writes a funding event; only the dashboard's synthesised creator→mint
  "launched" edges populate the graph page.
- **F-58. Enrichment coverage is the auditor's ceiling.** 13,867 of 14,007
  audit rows are INSUFFICIENT_DATA; latest verdict per mint: 1,110
  INSUFFICIENT_DATA, 10 HIGH_RISK, 8 REJECTED, 0 SAFE, 0 WARNING.
- **F-59. PumpPortal health semantics understate delivery.** "ok" is logged
  on connect/subscribe, not per event (see §4).

### STRATEGY HYPOTHESES

- **F-60. The strict sniper variant is effectively impossible by construction.**
  Reputation shrinkage (k=5 toward 50) caps a 1-launch creator at 58.3 and a
  perfect 3-launch creator at 68.75; live, 1/480 creators reach ≥60 and strict
  has 0 BUYs in ~19,000 decisions. (The threshold itself is a config choice;
  the *interaction* with shrinkage is the finding.)
- **F-61. Hybrid's `enter_immediately` branch (reputation ≥70) is unreachable**
  under the same shrinkage (live max 63.11; 0/480 ≥70).
- **F-62. The sniper's recorded results may not measure the market at all.**
  Entry prices repeat identically across unrelated tokens (2.835689734311077e-08
  in ≥6 trades) and exit prices likewise (2.7652405674742335e-08 in ≥5),
  because positions are priced from generic launch-constant reconstructed
  states. The 38 h-frozen cohort exited at the same −2.48% as the 3 h cohort.
  Combined with 0/19 wins, the recorded edge is indistinguishable from "enter
  at launch constants, exit at launch constants minus fees/impact".
- **F-63. Decision counts are not signal counts.** 33,000 sniper BUY decisions
  vs 24 filled BUY orders: decisions are logged per variant × horizon
  evaluation. Any selectivity/win-rate analysis must be built on orders and
  fills, not `strategy_decisions`.
- **F-64. Every discriminative parameter is an unvalidated experimental
  guess.** Auditor thresholds, reputation weights and shrinkage, launch-score
  weights, the 60-minute dump window, classification cut-offs, MIN_LABELLED=30,
  exit thresholds, sizing fractions — all self-labelled EXPERIMENTAL. Live
  reputation shows weak discrimination: median 49.1667 with 302/480 creators
  at exactly that value (357/480 creators have a single launch).

## 10. Documentation vs code — disagreements

1. `README.md`: "The paper-trading runner runs continuously against the live
   feed" — contradicted by the 38.08 h heartbeat gap and the current
   watchdog restart loop. README's run instructions also still present
   `scripts/start.sh` (nohup) as the way to run it, with no mention of the
   systemd units added 2026-11-26.
2. `README.md` backend instructions use `--port 8000`; `DEPLOYMENT.md` uses
   `--port 8791` for the same backend.
3. `DEPLOYMENT.md` says the full test suite was green at "121 passed";
   `BUILD_STATUS.md` Phase 7 says "123 passed" for the same era. (Later
   rounds report 148 → 161 → 168 → 174; `TEST_RESULTS.md` was not re-read
   line-by-line in this audit.)
4. `BUILD_STATUS.md`'s environment summary still lists Shyft streaming as
   unavailable without noting the round-3 wiring of Shyft HTTP as the
   enrichment primary (documented only in the round-3 addendum and
   `KNOWN_ISSUES.md` #25). `KNOWN_ISSUES.md` #5 likewise still frames the
   public RPC as the gap-coverer without mentioning Shyft.
5. `KNOWN_ISSUES.md` #19 states enrichment calls are paced "1 req / 2 s" —
   true only for the public-RPC profile; with Shyft configured the floor is
   0.15 s (~6.7 req/s). The doc predates the Shyft wiring and was not updated.
6. `DEPLOYMENT.md` describes Worker CORS as "restricted via PAGES_ORIGIN";
   `worker.js` falls back to `Access-Control-Allow-Origin: *` if the variable
   is unset. It *is* set in `wrangler.toml`, so live behaviour matches the doc,
   but the code is not restricted by construction.
7. `dashboard/cloudflare-worker/wrangler.toml` header still says "TEMPLATE.
   Fill in account_id and the D1 database_id" — both are filled in below it.
8. `DEPLOYMENT.md`'s `/health` spec omits the `simulated: true` field the
   Worker actually returns (harmless superset).
9. `config/strategies.yaml` marks all five strategies `not_started` and omits
   the operative thresholds (see §8) — the file reads as a spec summary, not
   the live configuration it appears to be. `backend/main.py` hard-codes the
   same false status into the API (F-17).
10. `KNOWN_ISSUES.md` is, by contrast, accurate where this audit could check
    it: items #12–#26 (provider-health staleness, position pricing, enrichment
    staging, backtesting honesty, provider single-source, observation
    starvation, time-exit sweep, re-anchoring, Shyft mitigation, dashboard
    fallback removal) all verified present in code with regression tests.
    The audit's disagreements with it are the two staleness items (4, 5)
    above, not the fix records.

## Appendix A — Owner-facing claims: verification scorecard

| # | Claim | Verdict |
|---|---|---|
| 1 | Runner ran via `scripts/start.sh` (nohup), died ~2026-11-25 02:58 UTC, down ~38 h unsupervised; systemd + watchdog added 2026-11-26 | **CONFIRMED, with a critical addition.** Last log line 02:58:24; next 17:03:08 on Nov 26 — gap 38 h 04 m; no traceback, no shutdown lines: a silent stop consistent with VM replacement killing an unsupervised nohup process. systemd unit is installed, enabled, byte-identical to `scripts/systemd/`, `Restart=always`. **But the watchdog is broken and restarts the runner every ~5 min (F-01)** — current supervision does not satisfy "reliable": it has traded a silent death for a perpetual restart loop, and startup reprocessing (F-18) means the system never reaches steady state. Gaps: no start limits, no `WatchdogSec`, stops take 18–68 s, duplicate-instance protection is incidental (F-30), nothing supervises the watchdog, and alerts cannot leave the box (F-45). |
| 2 | 17 trades, 12 closed, 0 wins, −0.0911 SOL, all launch_sniper; other four strategies zero | **CONFIRMED for its timestamp; superseded since.** At 2026-11-25 02:51 UTC the DB held exactly 17 trades / 12 closed / 0 wins / −0.091107 SOL (verified by `closed_at` cut-off query). At audit time: **24 trades, 19 closed, 0 wins, −0.117652 SOL**, still 100% launch_sniper; the other four strategies still have zero trades, for the code-level reasons in §3.2–3.5. |
| 3 | Strict variant needs reputation ≥60; observed scores top out ~56 | **PARTIALLY REFUTED.** Threshold confirmed (`launch_sniper.py:38`). Observed maximum is **63.1098**, not ~56 — but only 1/480 creators reach ≥60 and strict has 0 BUYs, so the practical conclusion (effectively impossible) stands; the mechanism is reputation shrinkage (F-60). |
| 4 | Rounds 1–4 fixes (KNOWN_ISSUES #17–26) are in place | **CONFIRMED in code, with pattern recurrence.** Observation priority (`priority_mints()`, open positions first, never dropped by budget) + regression test present; 30 s time-exit sweep present; `_restore_positions` re-anchoring present; dashboard static fallback deleted from `app.js` and `dashboard/frontend/` (no `snapshot.json`), Worker sends `Cache-Control: no-store` + `Vary: Origin`, frontend OFFLINE threshold 900 s = 3× push interval; exponential price formatter present (`app.js:24`); `provider_statuses()` single-source confirmed. The same starvation pattern survives in the graduation poller, the enrichment window, and the non-position rotation (F-40). |
| 5 | Enrichment starved by public-RPC 429s; Shyft wired as primary on 2026-11-25 | **CONFIRMED in code.** `EnrichmentCollector._rpc` tries Shyft first per call (endpoint from env `SHYFT_RPC_URL` only), paced ~6.7 req/s, public fallback per call, Shyft suspension 60 s→900 s without tripping the shared lockout on Shyft's own errors. Three isolation leaks qualify the design (F-05, F-23, F-24). |
| 6 | PumpPortal went into outage 2026-11-25 01:22 UTC and never recovered | **CONFIRMED as recorded; mechanism identified.** `provider_health` last pumpportal success is 01:22:21 (its events actually flowed until 02:56:28 — F-59). Two code traps explain non-recovery: F-02 (healthy fallback blocks retry indefinitely) and F-03 (data-dead socket never detected). Since the 2026-11-26 restart, PumpPortal — like all providers — has recorded zero successes amid proxy-shaped TLS failures (F-52). |
| 7 | Closed sniper trades peaked at ~−1.1% vs entry (10/11 measurable) — fills may not reflect executable conditions | **CONSISTENT, and the audit strengthens the concern.** The fill engine's landing repricing is real but inert live (F-32); exits trigger on mark, not exit value (F-33); recorded entries/exits repeat launch-constant prices across unrelated tokens (F-62); the backtest sample recorded **0 of 189** multi-snapshot mints whose maximum spot ever exceeded its first spot (`KNOWN_ISSUES.md` #20). Whether the −1.1% peaks are market truth or reconstruction artefact cannot be separated with the current data (F-54). |

## Appendix B — Files examined / not inspected

**Examined in full (~100 files):** all of `ingestion/` (8 files) and
`config/providers.yaml`; all of `strategies/` (7) plus `config/strategies.yaml`,
`config/risk_limits.yaml`, `risk/portfolio_limits.py`, `tests/test_strategies.py`;
all of `execution/` (7), `risk/` (5), `runner/market_state.py`,
`config/settings.yaml`; all of `intelligence/` (9), `auditor/` (10), `scoring/`
(5); `runner/paper_trader.py`, `runner/__init__.py`, all of `scripts/` (11,
including `scripts/systemd/*`), all of `monitoring/` (4), `backend/core/config.py`,
`RUNNER.md`, `ENVIRONMENT.md`; `backend/main.py`, `backend/api/dashboard.py`,
`backend/database/schema.py`, `backend/database/session.py`,
`backend/models/__init__.py` (empty), `backend/schemas/__init__.py` (empty),
`dashboard/sync.py`, `dashboard/frontend/app.js`, `dashboard/frontend/index.html`,
`dashboard/cloudflare-worker/worker.js`, `dashboard/migrations/0001_snapshots.sql`,
`DEPLOYMENT.md`, `README.md`, `KNOWN_ISSUES.md`, `BUILD_STATUS.md`. Live evidence:
`data/pumpfun.db` (read-only / copy), `logs/runner.log`, `logs/watchdog.log`,
`systemctl`/`journalctl` state.

**Skimmed:** `tests/test_ingestion.py`, `tests/test_execution.py`,
`tests/test_risk.py`, `tests/test_auditor.py`, `tests/test_intelligence.py`,
`tests/test_scoring.py`, `tests/test_runner.py`, `tests/test_recovery.py`,
`tests/test_dashboard_api.py`, `tests/test_round4_fixes.py`,
`dashboard/cloudflare-worker/wrangler.toml`, `.env.example`.

**Not inspected:** `backtesting/*.py` (6 files) and `analytics/*.py` (4 files)
were not read line-by-line; their behaviour is evidenced only via the DB
(6 backtest runs present) and project docs (`KNOWN_ISSUES.md` #16/#20,
`BUILD_STATUS.md` Phase 6) — treat any backtesting claim in this audit as
doc-sourced, not code-verified. `github_integrations/*.md` (7 files),
`CHANGELOG.md`, `TEST_RESULTS.md`, `RESEARCH_NOTES.md`, `REVIEW_BRIEF.md`,
`dashboard/frontend/styles.css`, and the remaining test files
(`tests/test_acceptance.py`, `tests/test_analytics.py`, `tests/test_backtesting.py`,
`tests/test_foundation.py`, `tests/test_round2_fixes.py`, `tests/test_scoring.py`
beyond skim) were not read. `.env` was deliberately **not** opened (it holds the
Shyft key and sync token; only variable names were confirmed from code).
`data/backups/pumpfun-20261124-211819.db` was integrity-checked only via the
ops pass notes (passes), not opened. Live Cloudflare D1 contents and the
deployed Worker/Pages state were not inspected — dashboard findings are from
local code plus the local DB.
