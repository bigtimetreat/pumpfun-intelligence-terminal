# CHANGELOG — Pump.fun AI Trading Intelligence Terminal

Paper trading only throughout. No wallet, key, signing, or live-trading
code exists or was added in any phase below.

This file was rewritten in Phase 10 (documentation consolidation,
2026-11-26) from the phase reports listed with each section. Where a
phase report does not record a detail (for example the exact file of a
minor change), the entry says **"not recorded in the phase report"**
rather than guessing. Finding numbers (F-nn) refer to
`COMPREHENSIVE_AUDIT.md` §9; B-nn numbers refer to the Phase 8 audit
notes (`backtesting/PHASE8_AUDIT_NOTES.md`).

Entries are split into **Confirmed fixes** (bug fixes with regression
tests) and **Experimental improvements / research** (harnesses,
research, and proposals that were *not* adopted into the live path).

Suite counts by phase (full suite, `pytest tests/ -q`, as recorded in
each phase report):

| Phase | Before | After |
|---|---|---|
| 2 — Reliability | 174 passed | 200 passed |
| 3 — Data ingestion | 200 passed | 217 passed |
| 4 — Strategies | 217 passed | 230 passed |
| 5 — First-block research | 230 passed | 238 passed |
| 6 — Deployer intelligence | 238 passed | 253 passed |
| 7 — Execution & exits | 253 passed | 302 passed |
| 8 — Backtesting & research | 302 passed | 312 passed |
| 9 — Dashboard & reporting | 312 passed | 331 passed |

---

# Section 1 — Confirmed fixes

## Phase 2 — Reliability (2026-11-26; source: RELIABILITY_REPORT.md)

### C-01 — Egress-proxy variables missing from the systemd environment (F-52)
- **Files:** project `.env` (values copied programmatically, never
  printed or logged), `.env.example`; startup diagnostic in
  `runner/paper_trader.py`.
- **Original problem:** the systemd unit's only environment source,
  `.env`, contained no egress-proxy variables, so every provider call
  attempted direct egress (blocked on this VM) and all three providers
  recorded zero successes from 2026-11-25 02:58 UTC until the fix
  (~39 hours). Proven by a two-environment probe using the project's
  own helpers: shell env succeeded, systemd-like env failed with
  byte-identical `SSL: WRONG_VERSION_NUMBER` errors.
- **Exact fix:** the proxy variable names (`http_proxy`, `https_proxy`,
  `HTTP_PROXY`, `HTTPS_PROXY`, `no_proxy`, `NO_PROXY`, `ALL_PROXY`,
  `all_proxy`, `SSL_CERT_FILE`) were copied programmatically from the
  operator shell environment into `.env`; `.env.example` documents the
  names and why they are required; the runner now logs a loud startup
  WARNING when `env_proxy_url()` is `None`.
- **Reason:** the failure mode was silent; providers looked "down"
  while the process was healthy.
- **Tests:** live verification, not a unit test — at the coordinated
  restart (18:02:46 UTC) all three providers were `ok` within 45 s and
  live market data resumed (tokens tracked 1,128 → 1,212 in the first
  hour). Suite: 174 → 200 passed for the phase as a whole.

### C-02 — Backoff had no jitter (F-38)
- **File:** `ingestion/provider_manager.py` (`backoff_delay()`).
- **Original problem:** exact exponential delays; reconnecting
  components retried in lockstep.
- **Exact fix:** equal jitter — `raw/2 + random.uniform(0, raw/2)`
  where `raw = min(base * 2**attempt, cap)`; signature unchanged.
- **Tests added:** 2 (bounds and variation over repeated calls; custom
  base/cap). Phase suite result: 200 passed.

### C-03 — DB write failures swallowed by provider health writers
- **File:** `ingestion/provider_manager.py` (`heartbeat()`,
  `record_health()`).
- **Original problem:** both swallowed exceptions and returned `None`;
  a failing DB was indistinguishable from a failing component.
- **Exact fix:** both return `True` on commit, `False` on exception
  (rollback/close behaviour unchanged).
- **Tests added:** 2 (True against a tmp DB; False against a broken
  session factory).

### C-04 — SQLite contention: no WAL / busy timeout (F-22, factory side)
- **File:** `ingestion/provider_manager.py`
  (`build_session_factory()`).
- **Original problem:** engine created with no WAL or busy timeout;
  writers failed instantly with "database is locked".
- **Exact fix:** a `connect` event listener runs
  `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=30000`,
  `PRAGMA synchronous=NORMAL` per connection, guarded by try/except.
- **Tests added:** 1 (pragmas verified on a live connection); live
  contention drill: with one connection holding `BEGIN EXCLUSIVE`, a
  second writer waited and committed 3.0 s after release (previously
  instant failure).

### C-05 — Data-dead PumpPortal socket never detected (F-03)
- **File:** `ingestion/pumpfun_listener.py`.
- **Original problem:** a 5 s `recv()` timeout was treated as
  `continue` forever; a ping-alive, data-dead connection never fell
  back.
- **Exact fix:** the loop tracks last-message monotonic time (any raw
  message resets it); the recv wait is capped at the remaining idle
  budget and expiry raises
  `ConnectionError("PumpPortal idle: no data for Xs")` into the
  existing fallback path. New kwarg `idle_timeout_seconds=60.0`; stats
  `messages_received`, `last_message_monotonic`.
- **Tests added:** 1 (fake websocket, 0.3 s timeout, raises and updates
  stats).

### C-06 — One bad payload could tear down the primary feed (F-25)
- **File:** `ingestion/pumpfun_listener.py`.
- **Original problem:** `handle_pumpportal_payload` was called
  unwrapped in the receive loop; the fallback's parse/persist block
  was likewise unwrapped.
- **Exact fix:** both wrapped in try/except → error-level log,
  `stats["payload_errors"] += 1`, loop continues.
- **Tests added:** 2 (raising handler/parser → loop continues, error
  counted, feed stays active).

### C-07 — Healthy fallback permanently blocked PumpPortal retry (F-02)
- **File:** `ingestion/pumpfun_listener.py`.
- **Original problem:** `run()` awaited the fallback until stop;
  PumpPortal was never re-probed.
- **Exact fix:** new `_run_fallback_with_reprobe()` — the fallback
  runs as a task; every `reprobe_interval_seconds` (default 120 s) a
  PumpPortal attempt runs as a task; if it is still running after
  `reprobe_probation_seconds` (default 20 s) **and**
  `stats["pumpportal_connected"]` is true, the fallback is cancelled
  and the attempt adopted as primary. Failed attempts are discarded
  and reaped; all tasks are cancelled/awaited in `finally` blocks;
  `CancelledError` propagates; the single-connection guard is
  untouched. Stats: `reprobe_attempts`, `reprobe_successes`.
- **Reason / note:** the 20 s + connected probation heuristic is a new
  mechanism; the reliability report flags it as the phase's one
  judgement call, pinned by unit tests and observable via its stats.
- **Tests added:** 4 (adoption on success, attempts counted on
  failure, prompt clean exit on stop, fallback-failure fall-through).

### C-08 — Rate-limiter isolation leaks between endpoints (F-05/F-23)
- **File:** `ingestion/enrichment_collector.py`.
- **Original problem:** one shared `RpcRateLimiter` meant a
  public-endpoint lockout blocked Shyft before any Shyft traffic, a
  Shyft success cleared a public lockout, and `_rpc` suspended Shyft
  for the public endpoint's failures.
- **Exact fix:** two limiters — `limiter_public` (2.0 s / 30 s
  profile) and `limiter_shyft` (0.15 s / 2.0 s); a constructor-injected
  custom limiter is still used for both (test compatibility);
  `self.limiter` remains as an alias of `limiter_public`. `_rpc_via`
  selects the limiter by endpoint and applies acquire/penalize/reward
  only to it.
- **Tests added:** 3 (public lockout does not block Shyft; Shyft
  success does not clear a public lockout; public success does not
  clear a Shyft lockout). One pre-existing assertion in
  `tests/test_round2_fixes.py` was updated (see C-21).

### C-09 — Transport errors penalised as rate limits (F-24)
- **File:** `ingestion/enrichment_collector.py`.
- **Original problem:** any transport exception (e.g. a proxy hiccup)
  called `penalize()`, creating 45–900 s lockouts and making in-place
  retries die on the lockout check.
- **Exact fix:** transport exceptions retry in place with **no**
  penalize and raise the last exception after attempts are exhausted;
  `httpx.HTTPStatusError` failures (e.g. HTTP 500) are treated
  identically. Genuine rate-limit signals (HTTP 429, RPC codes
  429/-32429, "too many requests") still penalize that endpoint's
  limiter and raise `RateLimitedError`.
- **Tests added:** 3 (transport error and HTTP 500 retry without
  penalizing; HTTP 429 penalizes only its own endpoint).

### C-10 — A Stage A non-429 error aborted the whole enrichment cycle (F-21)
- **File:** `ingestion/enrichment_collector.py`.
- **Original problem:** Stage A's `_fetch_mint_facts` call was
  unwrapped.
- **Exact fix:** `RateLimitedError` still ends the cycle quietly; any
  other exception logs a warning, counts the batch in
  `stats["failed"]`, and the cycle continues to Stage B.
- **Tests added:** 1 (Stage A failure → cycle completes, Stage D still
  runs).

### C-11 — Stage D unreachable when Stages A–C had no work (F-04)
- **File:** `ingestion/enrichment_collector.py`.
- **Original problem:** `_cycle()` returned early before bundle
  candidates were computed.
- **Exact fix:** candidates are computed before the early return,
  included in the empty check, and Stage D iterates the precomputed
  list.
- **Tests added:** 1 (Stage D reached with A–C queues verifiably
  empty).

### C-12 — Async task deaths were invisible (F-29)
- **File:** `runner/paper_trader.py`.
- **Original problem:** `run()` awaited only the stop event; a dead
  heartbeat/ingestion task produced no log, no alert, no restart.
- **Exact fix:** new `_spawn_supervised(name, factory)` — the wrapper
  re-runs the component's coroutine factory on unexpected return or
  exception (`CancelledError` propagates), increments
  `stats["task_restarts"]`, and waits `backoff_delay(attempt, cap=30)`
  interruptibly before restarting. Applied to the heartbeat, supervise
  and sync loops and to every real ingestion component. Custom
  `ingestion_factory` tasks (tests) are not wrapped; they get a
  done-callback that logs non-cancellation exceptions at error level.
  Shutdown semantics unchanged (cancel + 15 s gather).
- **Tests added:** 2 (raise-once task restarted and counted with
  prompt shutdown; immediate-return task not hot-looped).

### C-13 — Heartbeat failures could kill the heartbeat loop
- **File:** `runner/paper_trader.py` (`_heartbeat_loop`).
- **Original problem:** a heartbeat exception or silent DB failure was
  not detected in-process.
- **Exact fix:** the heartbeat call is wrapped; an exception or an
  explicit `False` return increments `stats["db_write_failures"]` and
  logs an error; the loop cannot die from a heartbeat failure. The
  heartbeat detail string gained `task_restarts=`,
  `db_write_failures=` and `sniper_pending=` (queue depth). Because a
  failing DB means a stale `system_health` heartbeat, the external
  watchdog (C-17) restarts the service.
- **Tests added:** 1 (heartbeat double that raises, then returns
  False, then succeeds — loop survives, failures counted, detail
  carries the counters).

### C-14 — Duplicate-runner protection was incidental (F-30)
- **File:** `runner/paper_trader.py` (`acquire_instance_lock()`,
  wired into `main()`).
- **Original problem:** only `scripts/start.sh` had a pid guard; the
  systemd path had none and the process had no instance lock — a
  second PumpPortal connection risks a provider ban.
- **Exact fix:** `fcntl.flock(LOCK_EX | LOCK_NB)` on
  `logs/runner.lock`, taken before the trader is constructed; on
  failure it logs an error and exits with code 2.
- **Tests added:** 1 unit test (second acquire returns None;
  re-acquire after release succeeds) plus a live drill: a second
  invocation against the live runner exited with code 2 in under 2 s
  and the running instance was unaffected.

### C-15 — SQLite contention, backend side (F-22)
- **File:** `backend/database/session.py` (`make_engine()`).
- **Exact fix:** registers the same connect listener as C-04 (WAL,
  `busy_timeout=30000`, `synchronous=NORMAL`), guarded by try/except.
- **Tests:** covered by the phase suite; a separate test count for
  this file is not recorded in the phase report.

### C-16 — Health aggregation masked stalls and scanned whole tables (F-48, monitoring side)
- **File:** `monitoring/health.py`.
- **Original problem:** every call loaded the full `system_health`
  (1,580+ rows) and `provider_health` (3,365+ rows) tables.
- **Exact fix:** latest-per-group subqueries (`MAX(id)` per
  component/provider; `MAX(last_success_at)` per provider). The
  summary dict shape and every existing `format_summary()` line are
  unchanged (test-verified). New `summary["metrics"]`:
  `runner_uptime_seconds` (heartbeat walk, ≤20,000 rows, stopping at a
  >300 s gap or a `Stopped` row), `last_event_at` /
  `last_event_age_seconds`, `provider_ok_events_24h` /
  `provider_outage_events_24h`, `db_query_latency_ms`; one `metrics:`
  line appended to `format_summary()`.
- **Tests added:** 2 (seeded tmp DB — uptime walk stops at an 800 s
  gap, counts exclude a 48 h-old row, existing keys unchanged; empty
  DB — metrics degrade to None/0 honestly).

### C-17 — Watchdog restarted the runner every ~5 minutes (F-01)
- **File:** `scripts/watchdog.sh` (rebuilt).
- **Original problem:** it queried `MAX(created_at) FROM
  component_heartbeats` — a table that does not exist — so every tick
  read age 999999 and restarted the runner (log evidence: restarts at
  17:03, 17:08, 17:13, 17:19, 17:24, 17:29, 17:35 UTC on 2026-11-26).
  Each restart faced the ≥33-minute startup reprocessing (F-18), so
  the system never caught up.
- **Exact fix:** reads `MAX(last_heartbeat) FROM system_health WHERE
  component = 'paper_trader'` (the real heartbeat, the same source
  `monitoring/health.py` uses), DB opened read-only; staleness
  threshold 900 s (matches the dashboard; `WATCHDOG_STALE_SECONDS`
  override); **measurement failure (missing DB/table/rows, parse
  error) logs an ERROR and exits 0 without restarting**; every check
  is logged to `logs/watchdog.log`; `--dry-run` mode reports the
  decision without acting.
- **Tests / verification:** repeated dry-runs against the live DB
  returned correct decisions; the first real tick logged a correct
  no-op during the kill test. Timer re-enabled only after these
  passes. Live kill test: `kill -9` → systemd restarted the service
  in 15 s (`RestartSec`), heartbeat resumed, providers `ok` again by
  18:08:53 UTC.

### C-18 — Backups manual, unrotated, and the mechanism itself failed (F-44)
- **Files:** `scripts/backup.sh` (rebuilt), `scripts/backup_and_verify.sh`
  (new), `pumpfun-backup.{service,timer}` (see C-20).
- **Original problem:** the sqlite3 CLI's `.backup` returned "database
  is locked" at 0 s, 30 s and 60 s busy timeouts against the live DB
  under the runner's write load.
- **Exact fix:** `backup.sh` performs the online backup via the
  project Python (`sqlite3.Connection.backup`, source timeout 120 s)
  and removes a partial destination on failure so a truncated file is
  never mistaken for a backup; its interface is unchanged.
  `backup_and_verify.sh` runs the backup, verifies the newest file
  (`PRAGMA integrity_check` = ok + core table counts readable),
  prunes backups older than 14 days, and logs to `logs/backup.log`.
- **Verification:** post-fix drill via the scheduled unit completed
  unattended in 4m24 s with verification passed; a restore drill read
  the 2026-11-24 backup with the project's own tooling (database OK,
  all 28 tables present, `integrity_check` ok).

### C-19 — Log growth unbounded; no logrotate binary on this VM
- **Files:** `scripts/rotate_logs.sh` (new), policy in
  `scripts/logrotate/pumpfun-terminal`, `pumpfun-logs.{service,timer}`.
- **Original problem:** `logs/runner.log` grew unboundedly (9.1 MB in
  ~2 days, including the restart-churn period).
- **Exact fix:** `rotate_logs.sh` implements the policy in shell:
  daily, keep 7 compressed generations, copytruncate semantics (the
  runner's systemd-append fd keeps working).
- **Verification:** live drill — `runner.log` (9,135,032 bytes) →
  `runner.log.20261126.gz` (661,149 bytes), truncated in place; the
  runner kept logging into the fresh file within the same minute.

### C-20 — systemd supervision completed and hardened
- **Files:** `scripts/systemd/` — `pumpfun-terminal.service` updated;
  `pumpfun-watchdog.{service,timer}`, `pumpfun-backup.{service,timer}`,
  `pumpfun-logs.{service,timer}` enabled.
- **Exact fix:** the terminal service gained
  `StartLimitIntervalSec=600` / `StartLimitBurst=20` (runaway guard)
  and `TimeoutStopSec=90`; `Restart=always`, `RestartSec=15`,
  `EnvironmentFile` and `ExecStart` unchanged. Installed units and
  `scripts/systemd/` copies are identical; `systemd-analyze verify`
  passes; the service is enabled (`WantedBy=multi-user.target`) —
  boot start verified by enablement, not by rebooting the VM (a
  reboot test was not permitted).
- **Reason:** supervision must live outside the monitored process and
  survive as repo copies because VM replacements wipe
  `/etc/systemd/system` (see KNOWN_ISSUES.md).

### C-21 — One pre-existing test asserted the removed buggy design
- **File:** `tests/test_round2_fixes.py`
  (`test_shyft_primary_used_when_healthy`).
- **Change:** it asserted `collector.limiter.min_interval <= 0.15` —
  i.e. the single shared Shyft-paced limiter that C-08 removes.
  Updated to assert the isolated design
  (`limiter_shyft.min_interval <= 0.15`, `limiter is limiter_public`,
  public `min_interval == 2.0`). No other existing test was modified
  in Phase 2.
- **Phase 2 totals:** 26 new tests (20 ingestion + 6 runner/monitoring);
  final full suite **200 passed, 0 failed**.

## Phase 3 — Data ingestion (2026-11-26; sources: DATA_PROVIDER_AUDIT.md, DATA_QUALITY_REPORT.md)

### C-22 — Event provenance merged two different timestamps (F-41)
- **Files:** `ingestion/transaction_parser.py`
  (`persist_token_created` / `persist_migration`),
  `ingestion/pumpfun_listener.py` (receipt/processing stamping).
- **Original problem:** provider-observation time and local
  processing time were merged into `observed_at`; migration events
  never set any processing time. Chain timestamp, slot, signature,
  receipt time and processing time were not separately preserved.
- **Exact fix:** `observed_at` is written from the provider-observation
  time only and the new `processed_at` from the local processing
  time, for creates and migrations. The PumpPortal receive loop
  captures receipt time at socket read and the queue worker stamps
  processing time at handling. Within-slot transaction ordering is
  recorded as UNKNOWN (no free provider exposes it); arrival order is
  preserved by row id.
- **Tests:** in `tests/test_phase3_ingestion.py` (17 new tests for the
  phase) — provenance at persistence for all four event shapes and
  listener timestamp pass-through. Phase suite: 200 → 217 passed.
- **Live verification:** post-restart, new `token_events` rows carry
  `processed_at` and `data_class=OBSERVED`; processing delay on the
  new pipeline measured p50 0.0 s / p95 0.13 s / max 0.98 s on the
  first 26 events (vs 3 fallback events >60 s old-pipeline).

### C-23 — No data classification existed (new modules)
- **Files created:** `ingestion/data_classification.py`,
  `ingestion/data_quality.py`. Schema: additive columns via
  `backend/database/migrations.py` (`ensure_added_columns`,
  idempotent, ALTER TABLE ADD COLUMN only), wired into both
  session-factory paths (`build_session_factory`,
  `backend/database/session.py::create_all`).
- **Exact change:** classification vocabulary CONFIRMED / OBSERVED /
  RECONSTRUCTED / INFERRED / UNKNOWN with assignment rules:
  `token_events.data_class` (CONFIRMED when decoded from a fetched
  transaction; OBSERVED for PumpPortal reports, DexScreener
  detections and log-only stubs; UNKNOWN otherwise);
  `market_observations.data_class` = OBSERVED;
  `market_state_snapshots.data_class` = RECONSTRUCTED for every row,
  plus a `last_observation_at` export and
  `ReconstructedStateProvider.observation_age_seconds()` / `is_stale()`
  helpers. Bundle observations keep their observed-grouping (OBSERVED)
  vs inferred-relationship (INFERRED) split. Pre-Phase-3 rows keep
  `data_class = NULL` and are reported as UNCLASSIFIED_PRE_PHASE3 —
  never backfilled with guesses.
- **`ingestion/data_quality.py::ingestion_quality()`** computes, from
  the database only: event counts by source/type/class; provenance
  completeness %; provider-latency and processing-delay percentiles;
  out-of-order arrivals (slot regressions within a source);
  enrichment coverage per snapshot table; open-position observation
  staleness buckets; market-observation classification and txn-count
  coverage; provider outage rows (24 h) as the failed-enrichment proxy
  (labelled a proxy). Wired into `monitoring/health.py` (guarded, so a
  measurement failure can never take health down).
- **Tests:** classification rules, migration idempotency on a
  pre-Phase-3 schema, staleness helpers + export labelling, and
  `ingestion_quality` measurements on a seeded database — all in
  `tests/test_phase3_ingestion.py`.

### C-24 — PumpPortal receive loop persisted synchronously; no queue
- **File:** `ingestion/pumpfun_listener.py`.
- **Original problem:** one slow database write stalled the feed;
  there was no queue and no backpressure accounting.
- **Exact fix:** a bounded `asyncio.PriorityQueue` (default maxsize
  1000) sits between the socket and a dedicated worker task. When the
  queue is full the receive loop *waits* — true backpressure — and
  counts the wait (`queue_full_waits`). Nothing is silently dropped;
  on connection close the queue is drained (5 s window) and any
  residue is counted (`queue_dropped_on_close`). Priorities
  (`payload_priority`): creates 0 → migrations 1 → other/acks 2.
  Queue depth / max depth / full-waits are in the listener stats and
  the ingestion heartbeat detail (`ingestion/run_listener.py`).
- **Tests:** queue priority ordering in
  `tests/test_phase3_ingestion.py`. (One Phase 2 listener test doubles
  the payload handler with a single-argument function; the queue
  worker therefore detects whether the handler accepts the Phase 3
  provenance timestamps and calls it accordingly — no Phase 2 test
  was changed.)

### C-25 — PumpPortal health "ok" meant connected, not delivering (F-59)
- **File:** `ingestion/pumpfun_listener.py`
  (`PumpFunListener._note_message`); semantics documented in
  DATA_PROVIDER_AUDIT.md §3.5.
- **Original problem:** "ok" was recorded at connect and at subscribe;
  a connected but data-dead socket kept a fresh-looking "ok".
- **Exact fix:** health semantics are delivery-based. The connect
  row's detail states "websocket connected (no data delivered yet)";
  the listener re-asserts `record_success("pumpportal", "data
  flowing: N messages delivered…")` on actual message receipt,
  throttled to one row per 60 s. Combined with the dashboard's
  existing rule (a success older than 900 s reads as outage) and the
  60 s idle watchdog (C-05), a silent connection now degrades to
  outage on both mechanisms.
- **Tests:** F-59 throttled delivery health test in
  `tests/test_phase3_ingestion.py`; live rows verified post-restart
  ("data flowing: N messages delivered on the live connection").

### C-26 — DexScreener buy/sell counts were discarded
- **File:** `ingestion/historical_collector.py`
  (`parse_market_observation`, `store_observation`).
- **Original problem:** the `txns` windows — the only free buy/sell
  activity data available to this system — were not stored.
- **Exact fix:** `parse_market_observation` extracts `txns` h1/h24
  buys/sells; `store_observation` persists them plus
  `data_class=OBSERVED`. Missing windows stay None. Counts are
  transaction counts, never relabelled as unique buyers (the provider
  does not report distinct wallets).
- **Tests:** txn-count extraction/storage tests in
  `tests/test_phase3_ingestion.py`.

### C-27 — DexScreener rate budget managed per-poller, not collectively (F-39)
- **File:** `ingestion/historical_collector.py` (`fetch_token_pairs`).
- **Original problem:** both DexScreener pollers (market observations
  + PumpSwap graduation checks) paced themselves independently
  against the documented 300 requests/min budget.
- **Exact fix:** both pollers share one process-wide pacing gate
  (`DEXSCREENER_GATE`, 0.25 s minimum interval) inside
  `fetch_token_pairs`.
- **Tests:** a dedicated test for the shared gate is not recorded in
  the phase report; phase suite 200 → 217 passed overall.

### C-28 — Provider capabilities undocumented in config
- **File:** `config/providers.yaml`.
- **Exact change:** a `capabilities:` documentation block per provider
  (transport, subscriptions, rate limits, slot/timestamp
  availability, raw-transaction availability, trade-data
  availability, reconnection behaviour, data class). Documentation
  only — provider code reads the same endpoint keys as before.
- **Tests:** none (documentation-only change).

## Phase 4 — Strategies (2026-11-26; source: STRATEGY_AUDIT.md)

**No threshold value was changed in this phase. No strategy was made
to trade.** The sniper's live behaviour changed in exactly one way
(C-29).

### C-29 — Sniper's suspicious-creator REJECT was dead code (F-14)
- **File:** `strategies/launch_sniper.py:69-74`.
- **Original problem:** the strategy tested
  `classification == "suspicious"`, a value
  `intelligence/deployer_analyzer.py::classify_creator` never emits
  (its vocabulary is `insufficient-info`, `new`, 
  `repeatedly-suspicious`, `high-frequency`,
  `established-favourable`, `established-poor`). The dedicated safety
  gate never fired.
- **Exact fix:** comparison changed to `"repeatedly-suspicious"`, with
  a comment recording why. This makes the sniper *stricter*, never
  looser.
- **Tests added:** 2 in `tests/test_phase4_strategies.py` —
  `test_sniper_rejects_repeatedly_suspicious_creator`,
  `test_sniper_old_dead_value_no_longer_compared`. Phase suite:
  217 → 230 passed.

### C-30 — Strategies had no way to report missing data (new module)
- **File created:** `strategies/availability.py`; helpers in
  `strategies/base_strategy.py`.
- **Original problem:** strategies whose required inputs had never
  existed emitted per-token WAIT/REJECT churn that implied diligence
  against data that was never there (e.g. graduation_dip: 3,492
  REJECTs, 99.7% one "liquidity UNKNOWN" reason; wallet_following:
  3,863 WAITs, 100% "no followed-wallet activity for this mint").
- **Exact fix:** a per-strategy requirements registry
  (`availability.py::REQUIREMENTS`) with live probes (create
  payloads, deployer metrics, trade stream, liquidity lock/burn,
  wallet stats), plus `_unavailable_missing()` /
  `_data_unavailable()` helpers in the base strategy (WAIT decision,
  DSU in reason + metadata). Statuses flip independently as data
  appears.
- **Tests added:** 2 probe tests including flip behaviour
  (`test_availability_probes_flip_as_data_appears`).

### C-31 — DATA SOURCE UNAVAILABLE gates on three strategies
- **Files:** `strategies/graduation_dip.py`,
  `strategies/momentum_confirmation.py`,
  `strategies/wallet_following.py`; availability wiring in
  `runner/paper_trader.py` (`_current_data_availability()`, 60 s TTL
  cache, fail-open to previous snapshot, injected as
  `extra["data_availability"]`).
- **Exact fix:** each strategy short-circuits to a DSU decision naming
  its missing inputs, driven by the C-30 probes; the per-token safety
  logic is unchanged and resumes automatically if the data ever
  exists. graduation_dip names liquidity lock/burn observation +
  per-trade sell/buy series; momentum_confirmation names the
  per-trade unique-buyer series; wallet_following names the
  followed-wallet activity stream + wallet risk-adjusted stats (the
  stats probe returns False *by construction*, so a future producer
  flips availability without touching the strategy).
- **Tests added:** graduation_dip 2 (DSU fires; seeded BUY path
  intact), momentum 1, wallet_following 2 (DSU fires; seeded follow
  BUY intact), plus 1 for the runner's availability injection.
- **Live verification:** post-restart, graduation_dip 49,
  momentum_confirmation 49, wallet_following 55 decisions — all DSU
  with missing inputs named; launch_sniper and hybrid_adaptive
  evaluated normally.

### C-32 — Strategy status endpoint hard-coded "not_started" (F-17)
- **Files:** `strategies/status.py` (new),
  `backend/main.py` (`/api/strategies/status`),
  `config/strategies.yaml` (static snapshot corrected).
- **Original problem:** the endpoint hard-coded `not_started` for
  every strategy; the yaml snapshot claimed all five `not_started`,
  "None are implemented".
- **Exact fix:** `strategy_statuses()` computes, per strategy:
  availability status, missing inputs, total decisions, BUY
  decisions, position rows, last decision time; the endpoint serves
  it (response is a superset of the old shape). The yaml snapshot was
  corrected (evaluating / data_source_unavailable) with a header
  noting live status is computed.
- **Tests:** 1 new status test in `tests/test_phase4_strategies.py`;
  `tests/test_foundation.py` updated — it had asserted the F-17
  pretence (`status == "not_started"` for all) and now asserts the
  real status vocabulary (same precedent as C-21).

### C-33 — `largest_bundle_group_size` never produced (F-11, buildable third)
- **File:** `scoring/feature_engine.py`.
- **Original problem:** pure name mismatch — the bundle detector
  computes the value under `bundle_wallet_count` and the feature
  engine never aliased it, so graduation_dip's bundle-group gate read
  a feature no live code produced.
- **Exact fix:** the feature engine now exposes
  `largest_bundle_group_size` from the bundle observation. Semantics
  verified in `intelligence/bundle_detector.py:38-66`: the detector
  observes exactly one grouping per mint, so its non-creator wallet
  count *is* the size of the largest observed group.
- **Tests added:** 1 —
  `test_feature_engine_exposes_largest_bundle_group_size`.
- **Not fixed — unbuildable:** `unique_sell_buy_ratio_5m` and
  `sell_pressure_stabilising` (graduation_dip's other F-11 features)
  require per-trade data that does not exist on the free feeds; they
  are covered by the DSU reporting (C-31), not invented.

### C-34 — Phase 3 txn-count columns never surfaced as series (F-12, buildable part)
- **File:** `runner/paper_trader.py` (`_augment_features`).
- **Original problem:** momentum_confirmation's gating input — an
  increasing unique-buyer series — cannot exist (stored events are
  CREATE/MIGRATION only, so `unique_buyers` is 0 in every snapshot),
  and the buildable series (`unique_buyers_series`,
  `buy_sell_imbalance_series`, `tx_count_series`) were constructed by
  no live code at all; only `volume_series` existed.
- **Exact fix:** `_augment_features` now surfaces `tx_count_series`
  and `buy_sell_imbalance_series` from the Phase 3 `txns_h1_buys` /
  `txns_h1_sells` columns on `market_observations`. Provenance is
  documented in code: provider-reported aggregate transaction
  counts, **not** unique buyers. `unique_buyers_series` itself
  remains unbuildable and is a DSU input (C-31).
- **Tests added:** 1 — `test_runner_surfaces_txn_count_series` (exact
  series values asserted).
- **Phase 4 totals:** 13 new tests in
  `tests/test_phase4_strategies.py`; suite 217 → **230 passed**, zero
  regressions; one coordinated runner restart with live decision flow
  verified.

## Phase 6 — Deployer intelligence (2026-11-26; source: DEPLOYER_INTELLIGENCE_AUDIT.md)

(Phase 5 made no live-path change; its harness is entry X-02 in
Section 2.)

### C-35 — `metrics_as_of` leaked future information four ways (F-46)
- **File:** `intelligence/deployer_analyzer.py`.
- **Original problem:** deployer metrics were computed as *current
  state* and consumed at decision time. (1) Graduation read
  `tok.status` (current) — and its event-type check looked for
  GRADUATED/GRADUATION, which no stored event ever has, so current
  status was the *only* graduation source. (2) FAILED-family status
  counted at any past `as_of`, though the status carries no
  timestamp. (3) `suspicious_launches` counted over ALL bundle rows
  regardless of `as_of`. (4) Events/snapshots with NULL timestamps
  were always included (cannot be proven ≤ T).
- **Exact fix:** with `as_of` given, graduation requires a stored
  MIGRATION / GRADUATED / GRADUATION event at/before `as_of`;
  as-of failure counts event-evidenced failures only, with
  current-status failures reported in
  `extra["untimeable_failed_status"]`, never leaked into the rate;
  one as-of-filtered bundle set feeds both the suspicious count and
  the concentration; NULL-time rows are excluded whenever `as_of` is
  given. Current status is used only when `as_of=None` ("now").
  Creator first/last-seen are also bounded by `as_of` when one is
  given.
- **Reason / materiality:** because `scoring/feature_engine.build_features`
  calls `metrics_as_of(..., as_of=decision_time)`, the leak reached
  *live* decisions. Measured: at 904 historical launch decision
  points of repeat creators, the old status-based graduation rate
  differs from the corrected event-based rate at 97 points (10.7%) —
  always inflated in the sampled examples (e.g. 0.25 vs 0.0).
- **Tests:** leak-proof tests in `tests/test_phase6_deployer.py` (each
  fails against the pre-Phase-6 behaviour):
  `test_graduation_needs_event_not_current_status`,
  `test_graduation_counts_event_even_if_status_lags`,
  `test_null_time_event_cannot_prove_as_of`,
  `test_suspicious_launches_filtered_by_as_of`. Phase suite:
  238 → 253 passed.

### C-36 — Stored deployer metrics could not reconstruct any historical score (F-27)
- **File:** `intelligence/deployer_analyzer.py`
  (`compute_and_store`).
- **Original problem:** `deployer_metrics.as_of` was NULL on
  4,369/4,369 rows (the sole production caller passed no `as_of`);
  rows accumulated undeduplicated.
- **Exact fix:** `compute_and_store` always stamps the row with the
  moment it describes (supplied `as_of`, else computation time) and
  updates an existing (creator, as_of) row in place.
- **Tests:** `test_compute_and_store_stamps_as_of_and_dedupes`,
  `test_compute_and_store_seen_window_bounded`.
- **Live verification:** 319 stamped rows within ~2 minutes of the
  fix going live, vs 0 before. Pre-Phase-6 rows remain `as_of` NULL —
  they cannot be retro-stamped honestly and were not backfilled.

### C-37 — `insider_analysis` mutated evidence during a read (F-28)
- **File:** `intelligence/insider_detector.py`.
- **Original problem:** it used the latest bundle row regardless of
  `as_of` and **wrote back + committed** `insider_sell_pressure`
  during a read.
- **Exact fix:** the bundle row is now the latest observed at/before
  `as_of` (NULL-time excluded); the analysis is purely read-only —
  the computed pressure is returned, never persisted. It has no
  production callers, so the behaviour change is contained.
- **Tests:** `test_insider_analysis_respects_as_of_and_never_writes`.

### C-38 — New as-of deployer profile layer + outcome labelling
- **File created:** `intelligence/deployer_profile.py`.
- **What it does:** `profile_as_of(session, creator_wallet, as_of)`
  (explicit `as_of` required; prior launches strictly before it)
  answers "what was knowable about this creator at moment T?" for
  all 16 spec fields, each as `{value, data_class, evidence[, detail]}`
  using the Phase 3 data classes. `outcome_label_as_of()` provides
  reusable labelling with written-down EXPERIMENTAL definitions:
  GRADUATED (migration event at/before T, OBSERVED); RUG (not
  graduated; trajectory ends ≤2% of peak); COLLAPSED (≤20% of peak,
  above the RUG line); SURVIVED (trajectory evidence, neither);
  UNKNOWN (fewer than 2 usable snapshots, or last snapshot <30 min
  after launch — right-censored, not guessed). Trajectory prices are
  `market_state_snapshots.spot_price_sol` (RECONSTRUCTED), so
  RUG/COLLAPSED/SURVIVED are INFERRED. Unmeasured is never
  zero-filled: all sell-side fields return `value=None`, class
  UNKNOWN.
- **Buildability verdict (measured):** 5 of 16 fields live as-of,
  3 partial, **8 not buildable from stored data** — every one traces
  to the Phase 3 ceiling: no trade (buy/sell) events are ingested,
  and the wallet/funding graph tables had no producers.
- **Tests:** `test_profile_outcomes_and_no_future_contamination`
  (centrepiece: profile snapshotted, then a future launch, future
  migration and future price collapse inserted; the as-of profile is
  byte-identical), `test_profile_sell_fields_are_unknown_never_zero`,
  plus profile window counts and outcome-label severity tests in
  `tests/test_phase6_deployer.py` (14 new tests for the phase).
- **Updated test:** `tests/test_intelligence.py::test_deployer_metrics_and_point_in_time`
  had seeded statuses only and asserted the status-based (leaky)
  rates; it now seeds MIGRATION events and asserts graduation 0.5
  from events, as-of failure 0.0 with `untimeable_failed_status == 1`,
  survival 1.0.

### C-39 — Wallet relationships: empty schema given a producer
- **Files created:** `intelligence/relationship_builder.py`.
  **File changed:** `intelligence/funding_analyzer.py` (Phase 6 class
  stamps).
- **Original problem:** `wallet_relationships` had 0 rows and no
  metadata producer; `funding_events` had no production writer
  (F-57).
- **Exact change:** `build_all_relationships` produces rows under a
  written evidence standard, every row carrying evidence source,
  confidence (EXPERIMENTAL ordinal grade, not a probability),
  detection method, classification, and first/last observed
  timestamps: CONFIRMED LINK = a stored artefact directly evidences
  the link (a funding transfer; the transfer is confirmed, identity
  is never asserted); STRONG INFERENCE (confidence 0.6) = two
  creators share an exact metadata URI used by no other creator AND
  launch under the same (name, symbol) under it; WEAK INFERENCE
  (0.3) = a shared URI also used by others, or a shared funding
  source. Hard rules: same-slot co-occurrence is never evidence;
  common funding is not ownership; (name, symbol) alone produced no
  rows (57 cross-creator repeated pairs counted and deliberately
  excluded); a public-template URI used by >10 creators was excluded.
  The funding analyzer now stamps the same classes on rows it writes
  (direct/repeated → CONFIRMED LINK, shared source → WEAK INFERENCE)
  with first/last observed from event times.
- **Live result:** 48 rows produced from live data — 30 STRONG
  INFERENCE, 18 WEAK INFERENCE, 0 CONFIRMED LINK (`funding_events`
  is empty, so no stored artefact evidences any wallet↔wallet link).
  Idempotent on re-run (keyed upserts).
- **Tests:** relationship classification tiers (STRONG/WEAK/template
  exclusion/no name-symbol-only rows) and funding class stamps in
  `tests/test_phase6_deployer.py`.

### C-40 — Decision features the analyzer computed were never surfaced
- **File:** `scoring/feature_engine.py` (`build_features`); model
  version bumped to `phase6-features-v1`.
- **Original problem:** Phase 5's census found `historical_survival_rate`
  and `deployer_metrics.launches_24h/7d` existed in the analyzer but
  were absent from decision features, so the sniper could not use
  them.
- **Exact fix:** `build_features` now also emits
  `historical_survival_rate`, `deployer_launches_24h`,
  `deployer_launches_7d` (additive keys only). The launch sniper
  already whitelists `historical_survival_rate` (it never reads it —
  a strategy decision, not this phase's).
- **Tests:** feature-surfacing test in `tests/test_phase6_deployer.py`.
  Live verification: 3,993 feature snapshots carried the new fields
  within minutes of the restart.
- **Phase 6 totals:** 14 new tests + 1 updated intelligence test;
  suite 238 → **253 passed**, zero regressions. Files changed in the
  phase: `intelligence/deployer_analyzer.py` (F-46/F-27),
  `intelligence/insider_detector.py` (F-28),
  `intelligence/funding_analyzer.py` (class stamps),
  `scoring/feature_engine.py` (feature surfacing); created:
  `intelligence/deployer_profile.py`,
  `intelligence/relationship_builder.py`,
  `tests/test_phase6_deployer.py`, DEPLOYER_INTELLIGENCE_AUDIT.md.

## Phase 7 — Execution & exits (2026-11-26; source: EXECUTION_AUDIT.md)

Suite: 253 → **302 passed** (37 new math/fees tests, 12 new executor
tests), zero regressions. Recorded history was never rewritten by any
fix. Verification items 1–8 and 12 (bonding-curve math, PumpSwap,
protocol/creator fees, slippage, price impact, unsellable positions)
were verified correct and required no change; the fee/model decisions
are recorded in EXECUTION_AUDIT.md §3.

### C-41 — Partial-exit PnL recorded wrong (F-07)
- **File:** `execution/paper_executor.py` (per EXECUTION_AUDIT.md §2;
  the audit names the mechanism and the test file — the exact module
  is recorded there as the executor's `PositionState`).
- **Original problem:** at final close the trade's `net_pnl_sol` was
  written as final-leg proceeds − remaining basis share, omitting
  every earlier partial leg (the ledger was credited correctly; the
  trade record was not).
- **Exact fix:** `PositionState` now accumulates realized proceeds
  and realized basis across all sell legs; at close,
  `net_pnl = total proceeds − total original basis`.
- **Tests:** `test_partial_exit_pnl_includes_all_legs` in
  `tests/test_phase7_executor.py`. Live impact: none yet — the live
  record contains zero partial exits; the bug was latent and is fixed
  before its first live occurrence.

### C-42 — `sold_half_at_2x` set before execution (F-08)
- **Files:** `risk/exit_manager.py` (`evaluate()`,
  `confirm_partial_exit`); runner exit path wiring (file not further
  specified in the phase report).
- **Original problem:** `ExitManager.evaluate()` mutated the flag
  while deciding; a failed 50% sale was never retried and the
  trailing stop armed as if it had happened.
- **Exact fix:** `evaluate()` no longer sets the flag; a confirm step
  (`confirm_partial_exit`, executor-persisted) runs only after a
  FILLED/PARTIAL exit result, wired into the runner's exit path.
- **Tests:** `test_sold_half_flag_only_after_confirmed_fill`,
  `test_partial_exit_confirm_persists_flag`. One pre-existing test
  had encoded the buggy semantics and was updated to the confirm-step
  contract (test name not recorded in the phase report).

### C-43 — Bankroll ledger never rebuilt on restart (F-10)
- **File:** `execution/paper_executor.py` (`rebuild_ledger()`).
- **Original problem:** `balance()` derived only from the in-memory
  ledger, so every restart reset each strategy to 10 SOL, inflated
  sizing capital, and reset the account-loss halt input.
- **Exact fix:** `rebuild_ledger()` replays fills joined to orders at
  startup (buy: −(price×qty + network); sell: price×qty − network).
  The reconstruction is exact because the network cost is the
  deterministic constant 0.001505 SOL; stated tolerance 1e-6 (float
  summation only). Named gap: failed-attempt network charges have no
  fill row — none exist live (failure rate 0).
- **Tests:** `test_ledger_rebuilt_on_restart_reconciles`.

### C-44 — Restart reset exit bookkeeping (F-35)
- **Files:** additive nullable columns `peak_price` /
  `sold_half_at_2x` / `cost_basis_sol` on `paper_positions`
  (idempotent migration; migration file not recorded in the phase
  report); executor/runner persistence at buy / sell / peak-move /
  confirm (module split not further specified in the phase report).
- **Original problem:** restored positions got peak = entry,
  `sold_half_at_2x = False`, and a cost basis that dropped entry
  network costs.
- **Exact fix:** exit bookkeeping is persisted in the new columns and
  restored at startup. Pre-existing rows carry NULLs; the restore
  rule for NULL is the old behaviour — a documented approximation,
  nothing backfilled or invented. This approximation is exactly the
  source of the 15 reconciliation deltas in C-49.
- **Tests:** `test_exit_bookkeeping_survives_restart`.

### C-45 — Exit triggers fired on mark, not exit value (F-33)
- **File:** runner exit path (`runner/paper_trader.py`, per
  EXECUTION_AUDIT.md §2 "the runner never called it for exit
  decisions").
- **Original problem:** the runner passed spot price to the exit
  manager; TP/SL/trailing therefore ignored own-size impact and exit
  fees (Phase 1 observed a −25% stop realising −70.4%).
  `PaperExecutor.valuation()` computed the full-position estimated
  exit value all along but was never called for exit decisions.
- **Exact fix:** exit evaluation now uses `valuation()`'s estimated
  exit price per token; the mark price is still recorded in journal
  notes. The F-33 regression test also exposed a latent bug —
  closed-position removal was nested under the `db_trade_id` check;
  it is now unconditional.
- **Tests:** `test_exit_triggers_use_estimated_exit_price` (spot at
  2.1× but exit value ~1.41× → no TP; spot −20% but exit value ~−46%
  → SL fires).

### C-46 — No staleness gate; exit-sweep coverage hole (F-34)
- **File:** runner exit sweep (`runner/paper_trader.py`, per
  EXECUTION_AUDIT.md §2).
- **Original problem:** the sweep only re-evaluated positions aged
  ≥3h, and missing state was skipped with only a log line — a young
  position whose mint stopped being observed received no exit checks
  at all, silently.
- **Exact fix:** the sweep evaluates **all** open positions
  regardless of age; staleness (>120 s or missing state) is persisted
  on the position row (`exit_stale`, `exit_stale_at`,
  `exit_stale_age_seconds`) and mirrored in the status snapshot; the
  time exit still fires on stale data with the staleness recorded in
  the journal. Open positions continue to receive priority
  observations (the round-3 `HistoricalCollector.priority_mints`,
  verified intact and unaffected by the F-63 keying, C-48).
- **Tests:** `test_exit_sweep_covers_young_position_and_flags_stale`.

### C-47 — Exit parameters in `risk_limits.yaml` were decorative (F-15)
- **Files:** `config/risk_limits.yaml` (now read), runner
  construction of `ExitManager` via `exit_params_from_limits()`
  (module not further specified in the phase report).
- **Original problem:** the runner constructed `ExitManager()` with
  no arguments; code constants governed.
- **Exact fix:** the YAML is wired in via
  `exit_params_from_limits()` (including the +25 → −25.0 stop-loss
  sign conversion).
- **Tests:** `test_exit_params_from_limits_yaml`.

### C-48 — Sniper variants shared one portfolio (F-63)
- **Files:** executor / sizing / portfolio-limits / runner keying —
  portfolios keyed `(strategy, variant)` end to end; `Order.variant`
  threaded from the strategy decision through sizing, portfolio
  limits, and the executor (per-file split not recorded in the phase
  report beyond this description).
- **Original problem:** the three sniper variants (balanced / strict
  / dev_buy_zero) shared one `strategy_id`, one bankroll ledger, and
  one 5-position cap keyed `(strategy, mint)` — 54,569 BUY decisions
  collapsed into ~104 fills, and the "identical bankroll per strategy
  for fair comparison" design did not hold within the sniper.
- **Exact fix:** each `(strategy, variant)` portfolio has its own
  10 SOL paper bankroll, ledger, position keys, position cap, and
  daily-loss accounting. A startup migration attributes each
  existing trade/position by, in order: (1) a recorded variant
  column, (2) `trade_journal.entry_context.variant`, (3) lot timing
  / single-variant match, (4) the documented legacy key
  `launch_sniper:legacy`, whose ledger is seeded from its own
  recorded fills. Attribution only partitions the same fills, so
  portfolio balances sum exactly to the pre-migration executor
  balance.
- **Tests:** `test_variant_portfolios_are_independent`,
  `test_legacy_migration_reconciles` (in
  `tests/test_phase7_executor.py`, 12 new executor tests for the
  phase).
- **Live outcome:** at the 2026-11-26 ~19:46 UTC restart, 104/104
  trades and 104/104 positions attributed to **balanced** (0 strict,
  0 dev_buy_zero, 0 legacy); the 5 pre-existing open positions
  restored open and exitable under `launch_sniper:balanced`; the
  balanced balance after rebuild was 9.29204060054276 SOL, matching
  an independent fill replay to the last digit. Within the restart's
  backlog reprocessing, **dev_buy_zero opened its first 5 positions
  ever** (ids 105–109) under its own cap and bankroll. Strict remains
  at 0 fills (its reputation gate is unreachable at decision time —
  an entry-logic matter, not an execution one).

### C-49 — Net PnL reconciliation (verification item 14; no code change)
- **Result:** on all 203 fills, implied venue fee + the constant
  0.001505 network reproduces every stored `fee_sol` (max error
  4.3e-19). Of 99 closed trades: **84 reconcile exactly** (≤1e-9);
  **15 have deltas, every one exactly −0.001505 SOL**. Σ recorded
  `net_pnl_sol` = −0.441655 SOL; Σ fills-derived = −0.464230 SOL;
  recorded PnL overstates by exactly 15 × 0.001505 = 0.022575 SOL.
  **Zero unexplained deltas.** Mechanism: the 15 are restart-restored
  trades whose cost basis was rebuilt by the old restore path as
  entry_price × quantity, dropping the entry network cost — the
  F-10/F-35 family, **not** F-07 (closed trades with more than one
  sell fill: 0). The 15 historical rows were **not rewritten**; the
  gap is documented and cannot recur after C-43/C-44.

### C-50 — Migration fee never deducted (F-37)
- **File:** `runner/market_state.py` (`seed_graduated`).
- **Original problem:** `MIGRATION_FEE_SOL = 0.015` was defined but
  used nowhere. On-chain it is deducted from the curve before SOL
  moves to the PumpSwap pool.
- **Exact fix:** `seed_graduated` now seeds the pool with
  `net_sol_bought − 0.015`. Effect is immaterial at the system's
  sizes (pool depth was overstated by 0.0176%) but the seeding is
  now correct.
- **Tests:** a dedicated test for this fix is not recorded in the
  phase report; the phase added 37 math/fees tests in total (file
  names for that set are not recorded in the phase report beyond
  `tests/test_phase7_executor.py` for the 12 executor tests).

### C-51 — Silent model states made reported, not changed (F-09 disposition; items 9–10)
- **Files:** snapshot `runner_status` publication (runner; exact
  module not further specified in the phase report).
- **Original problems:** (a) signal exits were dead — the runner
  passed `signals={}` unconditionally (F-09); (b) simulated landing
  repricing implied a 900 ms landing cost that is inert live;
  (c) the probabilistic landing-failure model existed with rate 0,
  unreported.
- **Disposition (documented, per spec):** all three signal sources
  were checked against the live DB — dev-selling and insider-selling
  need sell/trade events (zero exist), `insider_sell_pressure` is
  NULL everywhere, and liquidity snapshots hold no per-mint
  trajectory — so **all three signals are DATA UNAVAILABLE, none
  wired, none fabricated**. Landing repricing is machinery-correct
  but a live **NO-OP** (no intervening-trades source); the failure
  model **stays OFF** (no defensible rate can be derived from
  available data). All three states are now published in every
  snapshot (`runner_status.execution.landing_repricing`,
  `runner_status.execution.failure_model`,
  `runner_status.exit_signals`), verified live in the post-restart
  snapshot (2026-11-26T19:50:42Z).

## Phase 8 — Backtesting & research (2026-11-26; sources: EXPERIMENT_RESULTS.md, backtesting/PHASE8_AUDIT_NOTES.md)

### C-52 — Chronological splits silently dropped final-timestamp events (B-1)
- **File:** `backtesting/state_replay.py` (`chronological_splits`).
- **Original problem:** the split end bound was set to the last
  event's timestamp while `Split.contains` is end-exclusive, so
  every event at the final timestamp partitioned into "outside" and
  was silently excluded from all three splits.
- **Exact fix:** the end bound is now last timestamp + 1 microsecond,
  with a comment recording why.
- **Tests added:** 2 in `tests/test_phase8_audit_regressions.py` (no
  event lands in "outside" and the final event is in test; splits
  stay chronological and disjoint). Targeted run: state_replay +
  backtesting + round-2 tests 40/40 before the full run. Phase suite:
  302 → 312 passed (the +10 is +8 Phase 8 experiment tests and +2
  audit regression tests).
- **Documented, not fixed** (see X-06): B-2, B-3, B-4, B-5, B-6, B-8.
  B-7 was fixed in Phase 9 (C-58).

## Phase 9 — Dashboard & operational reporting (2026-11-26; source: DASHBOARD_AUDIT.md)

Suite: 312 → **331 passed, 0 failed** (12 new in
`tests/test_phase9_snapshot.py`, 7 new in
`tests/test_phase9_frontend.py`; the round-4 cache-bust pin updated
r4→r5 with the reason recorded in the test). Frontend cache-bust is
now `app.js?v=r5-20261126` / `styles.css?v=r5-20261126`; the deployed
app.js was verified byte-identical to source.

### C-53 — Five new snapshot sections (data layer)
- **Files:** `dashboard/sync.py` (`build_snapshot()`,
  `_variant_breakdown()`), reusing `strategies/status.py`,
  `ingestion/data_quality.py`, `monitoring/alerts.py`; file for the
  `experiment_results` JSON parsing is `dashboard/sync.py` per the
  audit's chain description.
- **Exact change:** the snapshot gained five sections —
  `strategy_statuses` (availability + real decision counts from
  C-32, plus a per-variant breakdown from
  `paper_positions.variant` / `paper_trades.variant`);
  `execution_assumptions` (labelled `"availability": "NOT PERSISTED —
  runner-memory only"`, values verified from the code the live runner
  runs); `experiment_results` (parsed from
  `backtesting/PHASE8_RESULTS.json` at build time, fallback to
  EXPERIMENT_RESULTS.md numbers with source citation);
  `data_quality` (`ingestion_quality()` read-only + provider
  semantics, with Helius appended as DISABLED with its reason —
  never shown healthy); and `runner_status` (pre-existing,
  runner-injected at push time, now rendered preferentially — see
  C-54). `alerts` is built from `monitoring/alerts.py::check_alerts()`
  (side-effect-free; `emit_alerts` never called); count 0 renders the
  explicit state NO ACTIVE ALERTS.
- **Live-verified values (2026-11-26 21:53–21:57 UTC):**
  launch_sniper EVALUATING (219,019 decisions / 79,078 buy
  decisions); the other three non-hybrid strategies
  DATA_SOURCE_UNAVAILABLE with missing inputs named; variants —
  balanced: 5 open / 104 closed / 0 wins / −0.4666 SOL;
  dev_buy_zero: 5 open / 1 closed / 0 wins / −0.018117 SOL; strict:
  0 / 0 / 0 / 0.0 SOL (zeros rendered as zeros). Experiment results:
  five configs, all `gates_passed` false. Data quality: CONFIRMED 45,
  OBSERVED 1,633, RECONSTRUCTED 0, INFERRED 0, UNKNOWN 0,
  UNCLASSIFIED_PRE_PHASE3 1,369; token slot coverage 5.71% computed
  live.

### C-54 — Frontend: live `runner_status` preferred over the DB-built section
- **File:** `dashboard/frontend/app.js`.
- **Exact change:** the Execution Assumptions view renders
  preferentially from the runner-injected `runner_status` (live
  executor/exit-manager state injected at push time by
  `runner/paper_trader.py::_push_snapshot`), falling back to the
  DB-built `execution_assumptions` section. This fallback path was
  exercised in production once during the phase (a coordinator manual
  push at 21:53 UTC lacked `runner_status`; the runner's own 21:57
  UTC push restored it).

### C-55 — Heartbeat age is now computed at view time
- **Files:** snapshot top-level `heartbeat_at` alias (from
  `command_center().last_heartbeat` — verified already the raw ISO
  timestamp, not a stored age); `dashboard/frontend/app.js`.
- **Original problem:** a stored age string could be displayed as if
  current.
- **Exact fix:** the frontend computes heartbeat age in the browser
  from the timestamp (`heartbeat_at` preferred), re-rendered every
  1 s. No timestamp → "NO HEARTBEAT RECORDED". Age ≥ 15 min →
  OFFLINE presentation.

### C-56 — STALE banner discipline
- **File:** `dashboard/frontend/app.js`.
- **Exact fix:** every view carries an as-of line (snapshot
  `generated_at` + live snapshot age). A snapshot older than 10 min
  (2× the push interval) → prominent STALE banner, panels
  dimmed/outlined and chipped STALE; an unparseable `generated_at`
  is treated as stale (cannot be proven fresh). Fetch failure → the
  round-4 LIVE DATA UNREACHABLE state (unchanged, re-verified by
  grep + test; the round-4 removal of the static fallback was
  re-verified — no `snapshot.json` reference exists anywhere in the
  frontend).

### C-57 — Zero counts rendered as missing; state taxonomy absent
- **File:** `dashboard/frontend/app.js`.
- **Original problem:** truthiness-swallowing formatters (`|| "—"`,
  `?? 0` fabrications) rendered real zeros as blanks/dashes across
  Command Center, Scanner, Deployers, Graph, Strategies,
  Backtesting and Timing views.
- **Exact fix:** formatters audited; `count()` renders 0 as "0"
  everywhere. Missing data renders as an explicit word (UNAVAILABLE /
  NOT MEASURED / "n/a (free data)") — never a blank cell, never a
  bare dash for a count. A state taxonomy with one distinct chip
  class each: NO OPPORTUNITIES / INSUFFICIENT DATA / STRATEGY
  DISABLED / RISK BLOCKED / EXECUTION REJECTED / PROVIDER
  UNAVAILABLE / DATA SOURCE UNAVAILABLE / SYSTEM ERROR, mapped from
  strategy status + counts (`strategyState()`): DSU statuses → DATA
  SOURCE UNAVAILABLE with `missing_data` reasons verbatim; 0
  decisions → INSUFFICIENT DATA; evaluating with 0 buy decisions →
  NO OPPORTUNITIES. A strategy with 0 trades shows "0" + its reason.
  Error isolation: each view renders inside try/catch; a malformed
  section renders a SYSTEM ERROR panel for that view only; a missing
  section renders "UNAVAILABLE — section not present in snapshot
  (generated <time>)".
- **Tests:** `tests/test_phase9_frontend.py` (7 new).

### C-58 — Win rate counted OPEN trades as losses (Phase 8 finding B-7)
- **File:** `backtesting/performance_metrics.py` (shared helper);
  display changes in the daily report, strategy comparison and
  weekly review (`analytics/` — exact files per DASHBOARD_AUDIT.md:
  daily report and strategy comparison show open trades as their own
  count/columns; weekly review states the convention).
- **Original problem:** daily/weekly reports counted OPEN trades
  (net_pnl NULL → 0) as losing trades, deflating reported win rates.
- **Exact fix:** win rate is computed over **closed trades only**
  (UNSELLABLE counts as closed/terminal), n = closed count;
  `Metrics` gains `closed_trades`/`open_trades`. Before: 1 closed win
  + 1 open → 50.00% (n=2). After: **100.00% (n=1)**, open count 1.
- **Tests:** regression-tested (test name not recorded in the phase
  report); phase suite 312 → 331 passed.
- **Phase 9 incidents (recorded, not hidden):** a VM reboot at
  21:01 UTC wiped the systemd units again (see KNOWN_ISSUES.md);
  the runner was down ~36 min, units were reinstalled from
  `scripts/systemd/`, and 10 open positions were intact afterwards.
  One coordinated runner restart (21:52 UTC) loaded the new snapshot
  builder; verified after: heartbeat 2.7 s, 10 open positions,
  105 closed trades.

---

# Section 2 — Experimental improvements / research

Nothing in this section changed the live path, was adopted as a live
rule, or is presented as a validated improvement.

### X-01 — Phase 3: trade-log counting prototype (DATA_PROVIDER_AUDIT.md §2)
- Solana `logsSubscribe` on the pump.fun program delivers every trade
  as a log notification for free, but a notification names no mint
  and no trader. Phase 3 added counting of these notifications in the
  fallback (`trade_logs_seen` stat) as standing evidence of the
  stream's existence and volume; it stores nothing per-trade and
  cannot feed per-mint buyer features. File: not recorded in the
  phase report beyond the fallback listener.

### X-02 — Phase 5: first-block experiment harness (FIRST_BLOCK_RESEARCH.md)
- **File created:** `backtesting/first_block_experiment.py`
  (research-only; reads a database path, writes nothing, not imported
  by the runner) + `tests/test_first_block_experiment.py` (8 tests;
  suite 230 → 238).
- **What it proved:** chain-relative sub-second decisions
  (200–3000 ms) are not observable from this environment (median
  receipt latency ~11 s where measurable; no chain time on the
  primary feed). Judged as a filter at first sight over 1,496
  recorded launches, every configuration lost after costs on the full
  population and the untouched test split; none cleared the Part 22
  gates (best profit factor anywhere 0.45 vs 1.20 required). The
  deployer gate subtracted value (A −11.43% vs ALL −9.34%; C worse
  than B). The externally documented dev-buy = 0 exception did **not**
  replicate: the measured-zero cohort lost least (−4.44% per trade)
  but did not profit (win rate 0.9%, PF 0.036, 0 of 230 reaching 2×).
  The live `dev_buy_zero` admission rule (zero *or unknown*) performed
  materially worse (−7.26%) than the measured-zero cohort it is named
  for. No live-path change was made; the strict-variant emptiness and
  the dev_buy_zero admission semantics were documented as design
  decisions for later phases, not silently edited.

### X-03 — Phase 4: threshold proposals examined and NOT adopted (STRATEGY_AUDIT.md)
- Strict variant reputation ≥ 60 and hybrid branch (i)
  `STRONG_REPUTATION = 70` were both proven **reachable by
  construction** (shrinkage caps: n=2 → 64.29, n=4 → 72.22) but
  empirically unpopulated (live max 63.11 at Phase 4). Disposition:
  NOT changed — recalibration is an experimental-design / owner
  decision, not a bug fix. Suggestions recorded for the owner
  (e.g. strict minimum toward 55) were not implemented.

### X-04 — Phase 6: scoring proposals NOT adopted (DEPLOYER_INTELLIGENCE_AUDIT.md §9)
- Four proposals, none implemented: (1) judge reputation on labelled
  outcomes only, not raw launch counts; (2) feed the as-of outcome
  features to Experiment A before recalibrating anything (taken up
  by Phase 8 — see X-05; the verdict did not change); (3) reclassify
  `developer_dump_probability` as UNKNOWN-class until sell data
  exists; (4) strict/hybrid reputation-bar recalibration only as an
  Experiment Lab variant judged out-of-sample. No live scoring
  formula, weight, or strategy threshold was changed in Phase 6.

### X-05 — Phase 8: experiment harness, pre-registration, and results (EXPERIMENT_RESULTS.md)
- **Files created:** `backtesting/phase8_experiments.py` (extends the
  Phase 5 harness), `backtesting/PHASE8_PREREGISTRATION.md`
  (definitions recorded 2026-11-26 20:01 UTC, before any experiment
  ran), results in `backtesting/PHASE8_RESULTS.json`. Tests: +8
  experiment tests (suite 302 → 312 with C-52's +2).
- **Results:** Experiment 1 (five launch_sniper filter ablations,
  test split, Phase 7 costs) — **every configuration FAILs** the
  Part 22 gates on exactly the same two gates (expectancy > 0,
  PF ≥ 1.20) and passes the other three. FULL ≡ NO-BUNDLE exactly
  (`creator_initial_allocation` non-null in 0 of 1,998 earliest
  snapshots). Experiment 2 (headline rerun): with Phase 6's corrected
  as-of features and a passed leak-proof self-test (25 sampled
  launches, 0 diffs after inserting future events), the deployer
  filter is still worse than no filter on the full population
  (−9.45% / PF 0.188 vs −7.97% / 0.342) and a wash on the test split —
  **Phase 5's conclusion stands; the Phase 5 result was not a
  leakage artefact.** Experiment 3 (walk-forward) degenerated to
  2 windows over the ~46.7 h recorded span; every
  window/configuration FAILs identically. Per-strategy status:
  balanced **VALIDATED AS FAILING**; graduation_dip,
  momentum_confirmation, wallet_following, hybrid_adaptive, strict
  and dev_buy_zero **UNVALIDATED** (no testable sample exists).
  F-13 verified: neither harness imports
  `scoring.probability_model`; the placeholder creates, sizes and
  vetoes nothing (also pinned by a unit test).

### X-06 — Phase 8: backtesting findings documented, NOT fixed (PHASE8_AUDIT_NOTES.md)
- B-2 "before-costs" PnL in `performance_metrics.py` still deducts
  entry costs (conservative direction; fix needs a schema change).
  B-3 `historical_runner` records a non-closing PARTIAL exit as
  UNSELLABLE at 0 proceeds. B-4 `historical_runner.load_events_from_db`
  feeds USD mark prices as SOL prices and kinds MIGRATION as "trade"
  (no production caller). B-5 classifier sample-gate label mismatch
  (counts all trades, labelled "closed"). B-6
  `first_block_experiment` win-rate/PF definitions differ from
  `performance_metrics` — **never compare metrics across the two
  modules**. B-8 weekly calibration counts BUY decisions, not trades
  (up to ~21× per trade, the F-63 inflation pattern). (B-1 fixed as
  C-52; B-7 fixed as C-58.)

### X-07 — Phase 7: exit-model research, NOT adopted (EXIT_RESEARCH.md; EXECUTION_AUDIT.md §6)
- Six exit models (31 configurations) were replayed counterfactually
  on a read-only DB copy at recorded-observation resolution (median
  first post-entry state 297 s; median gap 301 s). On the untouched
  test split **every configuration is negative** (−14.7% to −20.1%),
  including the validation-selected combined model and the owner's
  quick-exit configuration (TP +10% / 30-min horizon — best on test
  at −14.67%, PF 0.210, after looking genuinely good on validation at
  +8.66%, PF 1.585 — a selection artefact the test split refutes).
  Model E (creator/insider selling warning) is DATA UNAVAILABLE (zero
  sell/trade events exist). **Proposal P2 (adopted as a decision):
  no live exit-model replacement** — the live creator_baseline stack
  stays until denser observation data exists. **Proposal P1 (owner
  decision, NOT implemented):** charge the 0.001505 SOL simulated
  network cost on priced-FAILED / below-min-fill / unsellable-exit
  failure paths, as the RNG landing-failure path already does.
  Research artefacts: `research/phase7/exit_research.py`,
  `research/phase7/exit_research_results.json` (paths per
  EXIT_RESEARCH.md).

### X-08 — Phase 9: persistence of executor status proposed, NOT done (DASHBOARD_AUDIT.md)
- `execution_assumptions` cannot be made truthful as live values from
  the DB: the executor's status exists only in runner memory. The
  DB-built section is labelled NOT PERSISTED and carries code-verified
  constants; live values reach the dashboard only via the
  runner-injected `runner_status` (C-54). Persisting executor status
  to a table is the clean fix — proposed, not done (would touch
  runner code mid-flight).

---

# Pre-program history (original build, 2026-11-24 – 2026-11-25)

*Kept from the pre-program CHANGELOG, clearly separated. These were
build phases under the original Document 1 Part 21 build order — not
the same "Phase N" numbering as the 2026-11-26 audit/fix programme
above. The pre-program suite ended at 174 passed (the Phase 2
programme baseline).*

## Original build — Phase 0 / 1 / 2B (2026-11-24)
- Phase 0: Part 24 environment inspection (OS/tools/disk, Cloudflare
  access, genuine free-vs-paid status of every data provider) —
  ENVIRONMENT.md.
- Phase 1 — Foundation: project structure, YAML config
  (settings/providers/strategies/risk), SQLite schema for all 27
  Part 18 tables, FastAPI backend skeleton, paper-only enforcement
  in the config loader.
- Phase 2B — GitHub research: 28 repositories evaluated and
  registered (3 essential / 4 useful / 8 experimental / 11
  unnecessary / 2 rejected, including one confirmed wallet-stealer) —
  `github_integrations/GITHUB_TECHNOLOGY_REPORT.md`,
  `github_integrations/SECURITY_AUDIT.md`.

## Original build — Phase 2 — Data collection (2026-11-24)
- PumpPortal websocket listener (keyless, single-connection
  enforced), Solana websocket fallback (decoded real creates),
  transaction parser, provider manager with proxy tunnelling and
  health/outage recording, DexScreener market observations.
  Live-verified against real launches.

## Original build — Phase 3 — Intelligence (2026-11-24)
- Deployer database and point-in-time deployer metrics, wallet
  relationship graph, funding analysis, bundle detection (observed
  facts kept separate from inferred relationships), insider
  detection, and the eight-layer token safety auditor (missing data
  = UNKNOWN, never PASS).

## Original build — Phase 4 / 5 — Strategies + Execution (2026-11-24)
- Five independent strategies: launch sniper (feature-whitelist
  enforced by test), graduation dip, momentum confirmation, hybrid
  adaptive, wallet following (risk-adjusted evidence bar).
- Bonding-curve and PumpSwap simulators with verified constants, fee
  calculations (fee-on-input convention), slippage/price-impact
  model, fill engine that re-prices at landing-time state,
  failed/partial fills, exit manager, and the paper executor with
  per-strategy bankrolls tracked from fills only.

## Original build — Phase 6 — Research (2026-11-24)
- Event-replay backtester with point-in-time FeatureStore and no
  survivorship filtering (dead/unsellable mints stay in results),
  walk-forward splits with a structurally untouchable test set,
  Part 14 metrics before AND after costs, versioned experiment
  configs, four baselines, the Part 22 status classifier, trade
  journal with queryable missed opportunities, and SIMULATED-labelled
  daily/weekly reports.

## Original build — Phase 7 — Paper trading runner (2026-11-24)
- `runner/paper_trader.py`: one async process running ingestion,
  watchlist audit/score, all five strategies, risk/sizing, paper
  executor, exit manager, journal, heartbeat, alerts, daily report
  and 5-minute dashboard sync. Honest state reconstruction in
  `runner/market_state.py` (create events, own fills, DexScreener
  ratios; no fabricated state). `monitoring/` and `scripts/`. Live
  smoke run: real tokens processed, paper BUYs filled, clean
  shutdown.

## Original build — Phase 8 — Dashboard (2026-11-24)
- Twelve dashboard pages (FastAPI read API + static frontend),
  deployed to Cloudflare Pages at https://pfterm.pages.dev with a
  Worker API and D1 snapshot store; authenticated local→Worker→D1
  sync chain proven live (401 without token, 200 with). See
  DEPLOYMENT.md.

## Original build — Phase 9 — Reliability (2026-11-24)
- `tests/test_acceptance.py` (Part 20 acceptance items mapped to
  automated tests) and `tests/test_recovery.py` (SQLite online-backup
  + restore, auditor behaviour on corrupt/missing snapshots, runner
  restart semantics). Final documentation: TEST_RESULTS.md,
  KNOWN_ISSUES.md, CHANGELOG.md, RESEARCH_NOTES.md; README.md
  corrected to the final state.

## Post-build repair rounds 1–4 (2026-11-24 – 2026-11-25)
- Round 1 — provider-health + dashboard completeness fixes (suite
  140 → 148): solana_public_rpc permanent-outage display fixed;
  dashboard OFFLINE threshold widened 180 s → 15 min; Live Paper
  Trades pricing fixed at the source (new `market_state_snapshots`
  table); Phase 3 outputs wired to the dashboard (deployer metrics
  flush, enrichment collector, launch-score/dev-buy scanner gaps).
  Detail: KNOWN_ISSUES.md #12–#16.
- Round 2 — verified-still-broken list repaired (suite → 161 passed
  + 1 known rotating empty-state dashboard flake): cache-busted
  assets, provider status single-source, enrichment rebuilt as a
  staged banked pipeline with a shared rate limiter + 429 lockouts,
  supply-units fix, SOL-native state-replay backtesting engine with
  6 genuine SIMULATED runs published. Detail: KNOWN_ISSUES.md
  #17–#21.
- Round 3 — position-observation starvation + scheduled time exit
  (suite → 168): `HistoricalCollector.priority_mints()` (every OPEN
  position's mint polled first every cycle); `PaperTrader._sweep_time_exits()`
  every 30 s; restart re-anchoring fix in `_restore_positions()`.
  Detail: KNOWN_ISSUES.md #22–#24. Addendum (2026-11-25): Shyft free
  RPC wired as enrichment primary (key in `.env` only, never printed)
  with per-call public fallback — KNOWN_ISSUES.md #25.
- Round 4 — dashboard live-data fetch failure made honest (suite →
  174): silent static `snapshot.json` fallback **removed**; `load()`
  fetches the Worker API only with a 15 s timeout + one retry;
  failure renders an explicit LIVE DATA UNREACHABLE state; Worker
  sends `Cache-Control: no-store` + `Vary: Origin`. Detail:
  KNOWN_ISSUES.md #26.
