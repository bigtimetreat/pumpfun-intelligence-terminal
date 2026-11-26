# RELIABILITY REPORT — Pump.fun AI Trading Intelligence Terminal

Phase 2 (Reliability), executed 2026-11-26. Paper-only throughout: no wallet,
key, signing, or live-trading code exists or was added. Finding numbers (F-nn)
refer to `COMPREHENSIVE_AUDIT.md` §9. Every result below is an actual observed
result from this session, not a projection.

## 0. Headline outcomes

1. **The ~39-hour total provider outage is over, and its root cause is proven.**
   All three providers (PumpPortal, Solana public RPC, DexScreener) recorded
   zero successes from 2026-11-25 02:58 UTC until the fix. Root cause: the
   systemd service's environment lacked the egress-proxy variables the code
   reads (`env_proxy_url()` in `ingestion/provider_manager.py`); the unit's
   only environment source, the project `.env`, did not contain them. Proven
   by a two-environment probe using the project's own helpers (§1). Fixed by
   adding the proxy variables to `.env`; at the coordinated restart
   (18:02:46 UTC) all three providers were `ok` within 45 seconds and live
   market data resumed (newest observation had been frozen at
   2026-11-25 02:58:16; tokens tracked rose 1,128 → 1,212 in the first hour).
2. **The watchdog that restarted the runner every ~5 minutes (F-01) is
   rebuilt** on the real heartbeat (`system_health.last_heartbeat` for
   component `paper_trader`), fails safe (never restarts when it cannot
   measure), was dry-run-tested against live data, and its timer is
   **ENABLED** (§3).
3. **Supervision is now layered and tested**: systemd `Restart=always`
   (SIGKILL recovery measured at 15 s), in-process supervised tasks with
   restart-on-death (F-29), a single-instance lock (F-30, verified live),
   daily verified backups (F-44), and daily log rotation.
4. **Test suite: 174 passed before → 200 passed after** (26 new Phase 2
   tests; one pre-existing assertion updated because it asserted the buggy
   design being removed — §6).

## 1. Root cause of the provider outage (F-52) — evidence

The code is explicitly proxy-aware: `env_proxy_url()` reads
`HTTPS_PROXY`/`https_proxy`/`ALL_PROXY`/`HTTP_PROXY` from `os.environ`;
httpx clients are built `trust_env=False` with the proxy passed explicitly,
and websockets are tunnelled through the proxy with an HTTP CONNECT
(`ingestion/provider_manager.py:67-170`). Under systemd, the process
environment comes only from `EnvironmentFile=.env`, which contained exactly
three variables (dashboard + Shyft) and **no proxy variables** — so every
provider call attempted direct egress, which this VM blocks, producing the
`SSL: WRONG_VERSION_NUMBER` failures recorded in `provider_health`.

Probe (project's own helpers, 2026-11-26 ~17:45 UTC):

| Attempt | A: shell env (proxy vars present) | B: systemd-like env (`env -i` + `.env`) |
|---|---|---|
| Solana `getHealth` (httpx) | 200 `ok` | FAIL `ConnectError [SSL: WRONG_VERSION_NUMBER]` |
| DexScreener GET | 200 | FAIL `ConnectError [SSL: WRONG_VERSION_NUMBER]` |
| PumpPortal WS connect + subscribe | CONNECTED, data received | FAIL `SSLError [SSL: WRONG_VERSION_NUMBER]` |

Environment B's errors are byte-identical to the live outage rows. The
5-minute watchdog churn was a contributing factor only in that no run lived
long enough to matter; even the uninterrupted 17:42 run recorded zero
provider successes before the env fix. The Helius/CLI path was not involved.

**Fix:** the proxy variable names (values never printed or logged) were
copied programmatically from the operator shell environment into the
project `.env`: `http_proxy`, `https_proxy`, `HTTP_PROXY`, `HTTPS_PROXY`,
`no_proxy`, `NO_PROXY`, `ALL_PROXY`, `all_proxy`, `SSL_CERT_FILE`.
`.env.example` now documents these names and why they are required.
Additionally, the runner now logs a loud startup WARNING when no proxy is
configured (worker B, §2.4), so this failure mode can never again be silent.

## 2. Code changes — confirmed fixes

### 2.1 `ingestion/provider_manager.py` (Worker A)
- **F-38 — no jitter in backoff.** Problem: `backoff_delay()` returned exact
  exponential delays; reconnecting components retry in lockstep. Fix: equal
  jitter — `raw/2 + random.uniform(0, raw/2)` where
  `raw = min(base * 2**attempt, cap)`; signature unchanged. Tests: bounds and
  variation over repeated calls, custom base/cap (2 tests).
- **DB write-failure visibility.** Problem: `heartbeat()` and
  `record_health()` swallowed exceptions and returned `None`; a failing DB
  was indistinguishable from a failing component. Fix: both return `True` on
  commit, `False` on exception (rollback/close behaviour unchanged).
  Tests: True against a tmp DB, False against a broken session factory (2).
- **F-22 — SQLite contention (factory side).** Problem:
  `build_session_factory()` created its engine with no WAL or busy timeout.
  Fix: a `connect` event listener runs `PRAGMA journal_mode=WAL`,
  `PRAGMA busy_timeout=30000`, `PRAGMA synchronous=NORMAL` per connection,
  guarded by try/except. Test: pragmas verified on a live connection (1);
  live contention behaviour verified by the coordinator (§5.4).

### 2.2 `ingestion/pumpfun_listener.py` (Worker A)
- **F-03 — data-dead PumpPortal socket never detected.** Problem:
  `_run_pumpportal_once` treated a 5 s `recv()` timeout as `continue`
  forever; a ping-alive, data-dead connection never fell back. Fix: the loop
  tracks last-message monotonic time (any raw message resets it); the recv
  wait is capped at the remaining idle budget and expiry raises
  `ConnectionError("PumpPortal idle: no data for Xs")` into the existing
  fallback path. New kwarg `idle_timeout_seconds=60.0`. Stats:
  `messages_received`, `last_message_monotonic`. Test: fake websocket, 0.3 s
  timeout, raises and updates stats (1).
- **F-25 — one bad payload could tear down the primary feed.** Problem:
  `handle_pumpportal_payload` was called unwrapped in the receive loop; the
  fallback's parse/persist block was likewise unwrapped. Fix: both wrapped
  in try/except → error-level log, `stats["payload_errors"] += 1`, loop
  continues. Tests: raising handler/parser → loop continues, error counted,
  feed stays active (2).
- **F-02 — a healthy fallback permanently blocked PumpPortal retry.**
  Problem: `run()` awaited `_run_fallback_safely(stop_event)`, which runs
  until stop; PumpPortal was never re-probed. Fix: new
  `_run_fallback_with_reprobe()` — the fallback runs as a task; every
  `reprobe_interval_seconds` (kwarg, default 120 s) a PumpPortal attempt
  runs as a task; if it is still running after
  `reprobe_probation_seconds` (kwarg, default 20 s) **and**
  `stats["pumpportal_connected"]` is true, the fallback is cancelled and
  the attempt adopted as primary (a later failure is recorded with the same
  outage wording as a primary failure). Failed/still-unconnected attempts
  are discarded and reaped; a fallback failure is recorded exactly as
  before and falls through to the existing backoff-then-retry flow. Stats:
  `reprobe_attempts`, `reprobe_successes`. All tasks are cancelled/awaited
  in `finally` blocks (no orphans — asserted in tests); `CancelledError`
  propagates; the manager's single-connection guard is untouched. Tests:
  adoption on success, attempts counted on failure, prompt clean exit on
  stop, fallback-failure fall-through (4).

### 2.3 `ingestion/enrichment_collector.py` (Worker A)
- **F-05/F-23 — limiter isolation leaks.** Problem: one shared
  `RpcRateLimiter` meant a public-endpoint lockout blocked Shyft before any
  Shyft traffic (and `_rpc` then suspended Shyft for the public endpoint's
  sins), while a Shyft success called the shared `reward()` and cleared a
  public lockout. Fix: two limiters — `limiter_public`
  (2.0 s / 30 s profile) and `limiter_shyft` (0.15 s / 2.0 s); a
  constructor-injected custom limiter is still used for both (test
  compatibility); `self.limiter` remains as an alias of `limiter_public`.
  `_rpc_via` selects the limiter by endpoint and applies
  acquire/penalize/reward only to it. Tests: public lockout does not block
  Shyft; Shyft success does not clear a public lockout; public success does
  not clear a Shyft lockout (3).
- **F-24 — transport errors penalised as rate limits.** Problem: any
  transport exception (e.g. a proxy hiccup) called `penalize()`, creating
  45–900 s lockouts and making in-place retries die on the lockout check.
  Fix: transport exceptions retry in place with **no** penalize and raise
  the last exception after attempts are exhausted;
  `resp.raise_for_status()` failures (`httpx.HTTPStatusError`, e.g. HTTP
  500) are treated identically. Genuine rate-limit signals (HTTP 429, RPC
  codes 429/-32429, "too many requests") still penalize that endpoint's
  limiter and raise `RateLimitedError`. Tests: transport error and HTTP 500
  retry without penalizing; HTTP 429 penalizes only its own endpoint (3).
- **F-21 — a Stage A non-429 error aborted the whole enrichment cycle.**
  Problem: Stage A's `_fetch_mint_facts` call was unwrapped. Fix:
  `RateLimitedError` still ends the cycle quietly; any other exception logs
  a warning, counts the batch in `stats["failed"]`, and the cycle continues
  to Stage B. Test: Stage A failure → cycle completes, Stage D still runs
  (1).
- **F-04 — Stage D unreachable when Stages A–C had no work.** Problem:
  `_cycle()` returned early before bundle candidates were computed. Fix:
  candidates are computed before the early return, included in the empty
  check, and Stage D iterates the precomputed list. Test: Stage D reached
  with A–C queues verifiably empty (1).

### 2.4 `runner/paper_trader.py` (Worker B)
- **F-29 — async task deaths were invisible.** Problem: `run()` awaited only
  the stop event; a dead heartbeat/ingestion task produced no log, no alert,
  no restart. Fix: new `_spawn_supervised(name, factory)` — the wrapper
  re-runs the component's coroutine factory on unexpected return or
  exception (CancelledError propagates), increments
  `stats["task_restarts"]`, and waits `backoff_delay(attempt, cap=30)`
  interruptibly before restarting. Applied to the heartbeat, supervise and
  sync loops and to every real ingestion component (listener,
  reconnect-wrapped fallback, probe loop, pumpswap poller, DexScreener
  collector, enrichment collector, ingestion heartbeat). Custom
  `ingestion_factory` tasks (tests) are not wrapped; they get a
  done-callback that logs any non-cancellation exception at error level.
  Shutdown semantics unchanged (cancel + 15 s gather). Tests: raise-once
  task is restarted and counted with prompt shutdown; immediate-return task
  is not hot-looped (2).
- **Heartbeat robustness / DB write-failure detection.** The heartbeat call
  in `_heartbeat_loop` is wrapped: an exception or an explicit `False`
  return increments `stats["db_write_failures"]` and logs an error; the
  loop cannot die from a heartbeat failure. Detection chain: failures are
  logged in-process, counted in stats, and — because a failing DB means a
  stale `system_health` heartbeat — the external watchdog (§3) restarts the
  service. The heartbeat detail string gained `task_restarts=`,
  `db_write_failures=` and `sniper_pending=` (queue depth) additively.
  Test: heartbeat double that raises, then returns False, then succeeds —
  loop survives, failures counted, detail carries the counters (1).
- **F-30 — duplicate-runner protection was incidental.** Problem: only
  `scripts/start.sh` had a pid guard; the systemd path had none and the
  process had no instance lock. Fix: `acquire_instance_lock()` takes an
  `fcntl.flock(LOCK_EX | LOCK_NB)` on `logs/runner.lock`; wired only into
  `main()` (the `python -m runner.paper_trader` entrypoint), before the
  trader is constructed: on failure it logs an error and exits with code 2.
  Tests: unit (second acquire returns None; re-acquire after release
  succeeds) (1) and live (§5.5).
- **Startup proxy diagnostic.** `run()` logs a WARNING at startup when
  `env_proxy_url()` is `None`, stating that this VM's direct egress is
  blocked and provider connections will fail until the proxy variables
  reach the process environment (§1).

### 2.5 `backend/database/session.py` (Worker B)
- **F-22 — contention (backend side).** `make_engine()` now registers the
  same connect listener as §2.1 (WAL, `busy_timeout=30000`,
  `synchronous=NORMAL`), guarded by try/except.

### 2.6 `monitoring/health.py` (Worker B)
- **F-48 — health aggregation masked stalls and scanned whole tables.**
  Problem: every call loaded the full `system_health` (1,580+ rows) and
  `provider_health` (3,365+ rows) tables. Fix: latest-per-group subqueries
  (`MAX(id)` per component/provider; `MAX(last_success_at)` per provider).
  The summary dict shape and every existing `format_summary()` line are
  unchanged (test-verified).
- **Phase 2 monitoring metrics.** New `summary["metrics"]`:
  `runner_uptime_seconds` (walks `paper_trader` heartbeats newest→oldest,
  ≤20,000 rows, stopping at a >300 s gap or a `Stopped` row),
  `last_event_at` / `last_event_age_seconds` (newest `token_events` row),
  `provider_ok_events_24h` / `provider_outage_events_24h`,
  `db_query_latency_ms` (wall time of the summary's own DB work). One
  `metrics:` line appended to `format_summary()`. Together with the
  existing fields this covers the spec's monitoring list: runner uptime,
  last successful event, provider connection status, last provider success,
  queue depth (heartbeat detail `sniper_pending=`), processing latency
  (supervise stats + `db_query_latency_ms`), reconnect count (provider
  outage/ok event counts; listener `reprobe_attempts`/`reprobe_successes`
  stats), error count (runner stats + outage events), DB write latency
  (indirect: `db_write_failures` counter + health latency), heartbeat age.
  Tests: seeded tmp DB (uptime walk stops at an 800 s gap; counts exclude a
  48 h-old row; existing keys unchanged) and empty DB (metrics degrade to
  None/0 honestly) (2). Live output in §7.

### 2.7 `scripts/watchdog.sh` — rebuilt (Coordinator; F-01)
- Problem: queried `MAX(created_at) FROM component_heartbeats` — a table
  that does not exist — so every tick read age 999999 and restarted the
  runner (log evidence: restarts at 17:03, 17:08, 17:13, 17:19, 17:24,
  17:29, 17:35 UTC on 2026-11-26).
- Fix: reads `MAX(last_heartbeat) FROM system_health WHERE component =
  'paper_trader'` (the real heartbeat, the same source
  `monitoring/health.py` uses), DB opened read-only; staleness threshold
  900 s (matches the dashboard; `WATCHDOG_STALE_SECONDS` override);
  **measurement failure (missing DB/table/rows, parse error) logs an ERROR
  and exits 0 without restarting**; every check is logged to
  `logs/watchdog.log`; `--dry-run` mode reports the decision without
  acting.
- Tests: repeated dry-runs against the live DB returned correct decisions
  (ages 40 s, then 7–11 s as the runner settled); first real tick logged
  `ok heartbeat age 4s (dry-run=0)` during the kill test and correctly did
  not restart (§5.2). Timer re-enabled only after these passes (§3).

### 2.8 `scripts/backup.sh` + `scripts/backup_and_verify.sh` (Coordinator; F-44)
- Problem: backups were manual, unscheduled, unrotated, undrilled — and, as
  the Phase 2 drill proved, the mechanism itself failed against the live
  DB: the sqlite3 CLI's `.backup` returned "database is locked" at 0 s,
  30 s and 60 s busy timeouts (the runner's write load). The Python
  online-backup API, given time, completed against the same database
  (512.8 s pre-WAL, integrity ok) — it is the same SQLite backup API
  without the CLI's give-up behaviour.
- Fix: `backup.sh` now performs the online backup via the project Python
  (`sqlite3.Connection.backup`, source timeout 120 s) and removes a partial
  destination on failure so a truncated file is never mistaken for a
  backup; its interface (paths, env, output) is unchanged. New
  `scripts/backup_and_verify.sh` runs the backup, verifies the newest file
  (`PRAGMA integrity_check` = ok + core table counts readable), prunes
  backups older than 14 days, and logs to `logs/backup.log`. Scheduled
  daily by `pumpfun-backup.timer` (§3). Drills in §5.6.

### 2.9 `scripts/rotate_logs.sh` (Coordinator; spec req. 14)
- Problem: `logs/runner.log` grows unboundedly (9.1 MB accumulated in ~2
  days, including the restart-churn period); this VM has **no logrotate
  binary**. Fix: `scripts/rotate_logs.sh` implements the policy in
  `scripts/logrotate/pumpfun-terminal` (kept for environments that have
  logrotate): daily, keep 7 compressed generations, copytruncate semantics
  (the runner's systemd-append fd keeps working — verified live, §5.7).
  Scheduled daily by `pumpfun-logs.timer`.

### 2.10 systemd units (Coordinator)
- `pumpfun-terminal.service`: added `StartLimitIntervalSec=600` /
  `StartLimitBurst=20` (runaway guard; generous so the watchdog churn
  pattern can never recur silently) and `TimeoutStopSec=90` (observed
  graceful stops complete well inside this; the 18:02 stop wrote its final
  heartbeat and stats before exit). `Restart=always`, `RestartSec=15`,
  `EnvironmentFile`, and the ExecStart are unchanged. Installed unit and
  `scripts/systemd/` copy are identical; `systemd-analyze verify` passes;
  the service is `enabled` (`WantedBy=multi-user.target`) — boot start
  verified by enablement, not by rebooting the VM (§5.8).
- New: `pumpfun-watchdog.{service,timer}` (pre-existing units, timer had
  been disabled by the owner; re-enabled after the rebuild passed),
  `pumpfun-backup.{service,timer}`, `pumpfun-logs.{service,timer}` — all
  enabled, copies in `scripts/systemd/`.

### 2.11 `.env` / `.env.example` (Coordinator)
- `.env`: proxy variables added (§1) — variable names only are recorded
  here; values were copied programmatically and never printed or logged.
- `.env.example`: documents the dashboard/Shyft names and the required
  proxy variable names with the reason.

### 2.12 `tests/test_round2_fixes.py` — one assertion updated (Coordinator)
- `test_shyft_primary_used_when_healthy` asserted
  `collector.limiter.min_interval <= 0.15` — i.e. it asserted the single
  shared Shyft-paced limiter, which is exactly the F-05/F-23 design this
  phase removes. Updated to assert the isolated design
  (`limiter_shyft.min_interval <= 0.15`, `limiter is limiter_public`,
  public `min_interval == 2.0`). No other existing test was modified; all
  other round-2 Shyft tests pass unchanged.

## 3. Watchdog final state

**Timer ENABLED** (`pumpfun-watchdog.timer`, every 5 min, enabled +
active). Justification: the rebuilt watchdog reads the real heartbeat,
was dry-run-tested repeatedly against live data with correct decisions,
logged a correct no-op on its first real tick, and is fail-safe — a
measurement failure can never cause a restart (the exact inversion of the
F-01 bug). systemd `Restart=always` remains the first line of defence; the
watchdog now only covers the case systemd cannot see: a live process with
a dead heartbeat (e.g. a wedged event loop or a failing DB).

## 4. Experimental improvements

None of the changes above are experimental: each maps to a Phase 1 finding
or a Phase 2 spec requirement and is covered by tests or live drills. The
one judgement call to note: the PumpPortal re-probe probation heuristic
(20 s + `pumpportal_connected`) is a new mechanism; its parameters are
constructor kwargs with conservative defaults, and its behaviour is pinned
by unit tests. It will be observable in production via the
`reprobe_attempts`/`reprobe_successes` stats.

## 5. Recovery tests — actual results

### 5.1 Network interruption (provider-layer, live)
The system had already undergone an involuntary ~39 h total network
failure (2026-11-25 02:58 → 2026-11-26 18:02 UTC): throughout, it recorded
outages honestly (239 outage rows on 2026-11-26, 0 fabricated successes),
kept retrying, and — once the environment defect was fixed and the service
restarted at 18:02:46 UTC — **all three providers were `ok` within 45 s**
with no manual provider intervention; live observations and token events
resumed immediately (tokens 1,128 → 1,212 within the hour). A controlled
severing of the VM's egress was not performed (it would endanger the
operator's own access path); the unit suite additionally covers
disconnect/reconnect behaviour with fakes (§2.2 tests).

### 5.2 Process termination (live)
`kill -9` on the runner (pid 18927) at 2026-11-26 18:07:24 UTC: systemd
logged `Main process exited, code=killed, status=9/KILL` and restarted the
service at 18:07:39 — **15 s**, exactly `RestartSec` — as pid 19900.
Heartbeat resumed within seconds (age 15 s at +90 s) and all providers
were `ok` again by 18:08:53. The watchdog's real tick at 18:07:25 read
heartbeat age 4 s and correctly took no action. Cost note: each restart
re-runs the non-resumable startup reprocessing (F-18, deferred — §6), so
restarts were deliberately limited to two live ones this phase (the
coordinated deploy restart and this test).

### 5.3 Provider disconnection (unit + live evidence)
Covered by the re-probe/idle/payload test set (§2.2) with fake sockets,
and by §5.1's live evidence: PumpPortal, the Solana fallback and
DexScreener each failed and recovered through their own paths after the
restart (latest-status rows flipped outage → ok independently).

### 5.4 Database contention (on a copy)
Against a copy of the DB using the Phase 2 session factory: with one
connection holding `BEGIN EXCLUSIVE`, a second writer **waited** and
committed 3.0 s later when the lock was released (previously this failed
instantly with "database is locked" — cf. F-22's log tracebacks and the
backup failures in §2.8). The copy's journal mode is WAL via the new
pragmas. Separately, 20 s of `BEGIN IMMEDIATE` probes against the live DB
succeeded 43/44 times, confirming the lock is held only in short bursts.

### 5.5 Duplicate instance (live)
With the runner live (pid 19900, holding `logs/runner.lock`), a second
`python -m runner.paper_trader` invocation logged
"another paper_trader instance is already running (logs/runner.lock is
held); exiting" and exited with **code 2** in under 2 s, before
constructing the trader or touching the DB/PumpPortal. The running
instance was unaffected.

### 5.6 Backup and recovery verification (live drills)
- Pre-fix drills: CLI `.backup` failed at 0 s/30 s/60 s timeouts
  ("database is locked"); Python online backup completed in 512.8 s
  (pre-WAL, mid-backlog), `integrity_check` ok, 1,128 tokens.
- Post-fix drill via the scheduled unit (`systemctl start
  pumpfun-backup.service`): **Result=success in 4m24 s** — still slow
  because the runner was in peak startup reprocessing after the §5.2 kill
  test, but fully unattended; verification passed
  (`integrity=ok`, tokens 1,207, paper_trades 104, system_health 1,722,
  provider_health 3,874) and the result was logged to `logs/backup.log`.
- Restore drill: the pre-existing 2026-11-24 backup was copied to a
  scratch path and read by `monitoring.health --db-path`: database OK,
  all 28 tables present, `integrity_check` ok — the restore path works
  with the project's own tooling.

### 5.7 Log rotation (live drill)
`systemctl start pumpfun-logs.service` → Result=success: `runner.log`
(9,135,032 bytes) → `runner.log.20261126.gz` (661,149 bytes), truncated in
place; the runner kept logging into the fresh file immediately (159 bytes
within the same minute) — copytruncate semantics verified against the
live systemd-append fd. `watchdog.log` and `backup.log` rotated likewise.

### 5.8 Machine reboot (simulated — actual reboot not permitted)
This VM may not be rebooted for a test. Boot recovery is therefore
verified by configuration, not by a reboot: `pumpfun-terminal.service`,
`pumpfun-watchdog.timer`, `pumpfun-backup.timer` and `pumpfun-logs.timer`
all report `enabled` with correct `WantedBy` targets
(`multi-user.target` / `timers.target`), and `systemd-analyze verify`
passes on all units. The kill test (§5.2) covers the process-level half of
the reboot scenario (supervisor revival from a dead process).

### 5.9 Graceful shutdown (live evidence)
The coordinated restart at 18:02:45 UTC shows the old instance writing
"paper trader stopped; stats={...}" (final heartbeat `Stopped`, stats
flushed) before the new instance started at 18:02:46 — SIGTERM handling
via the existing signal handlers completes cleanly inside
`TimeoutStopSec=90`.

## 6. Test suite

| | Before Phase 2 | After Phase 2 |
|---|---|---|
| Full suite (`pytest tests/ -q`) | **174 passed** | **200 passed** |
| New tests | — | 26 (20 ingestion + 6 runner/monitoring) |
| Existing tests modified | — | 1 assertion (§2.12, asserted the removed buggy design) |
| Round 1–4 regression tests | passing | passing (unchanged) |

Targeted runs during development: Worker A set 58 passed / 1 failed (the
§2.12 assertion, before the coordinator's update); Worker B set 18 passed.
Final full-suite run after integration: **200 passed, 0 failed** (65 s).

## 7. Final live state (2026-11-26 18:13:50 UTC)

```
process: ALIVE (pid 19900)
runner (paper_trader): ALIVE (heartbeat age: 12.0s)
tokens tracked: 1212, open paper positions: 5
providers:
  - dexscreener: ok (last success 18:12:55)
  - pumpportal: ok (last success 18:07:53 — connect/subscribe of this instance)
  - solana_public_rpc: ok (last success 18:13:08)
metrics: runner_uptime=648.5s last_event_age=5.6s
         provider_ok_24h=118 provider_outage_24h=571 db_query_latency=588.68ms
watchdog timer: enabled, ticking every 5 min, last decision "ok"
backup timer: enabled (daily); logs timer: enabled (daily)
```

The runner is live and healthy **by the strict standard** — not merely
"the process exists": heartbeat fresh (12 s against a 900 s threshold),
all providers succeeding, new market events arriving seconds ago. The
runner is in its post-restart startup-reprocessing window (F-18), so
supervise-cycle-dependent work (dashboard syncs, backlog decisions) is
still catching up; ingestion, heartbeats and provider health are current.

## 8. Deferred items (with reasons)

- **F-18 — startup reprocessing is unbounded and non-resumable** (≥33 min
  of degraded operation per restart). Deferred: fixing it means persisting
  the processed-token/sniper sets and changing the runner's core
  processing loop — a behavioural change to trading-adjacent code that
  belongs with the strategy/runner work in later phases, not in a
  reliability pass whose constraint was "preserve working code". Phase 2
  mitigates its impact instead: restarts are now rare (watchdog fixed),
  supervised, and never triggered by measurement error. This remains the
  single largest reliability debt.
- **F-10 / F-35 — executor bankroll ledger and exit bookkeeping are not
  restored on restart.** Deferred to the execution work (Phase 7 scope):
  they are accounting-correctness issues inside `execution/` and `risk/`,
  which this phase was instructed not to touch beyond reliability
  necessities.
- **F-45 — alerting cannot outlive the monitored process.** Partially
  mitigated: supervision now lives outside the process (systemd +
  watchdog timer + scheduled backup/log units), so a dead runner is
  revived and a wedged one is restarted without any in-process alert
  firing. A true external notification channel (email/webhook) is not
  configured anywhere in this environment and was not invented.
- **F-59 — PumpPortal health "ok" is recorded at connect/subscribe, not
  per delivered message.** Mitigated in-process (the listener now tracks
  `messages_received`/`last_message_monotonic` and the idle watchdog acts
  on silence), but the `provider_health` row semantics are unchanged;
  redefining provider-health provenance belongs to Phase 3 (data
  ingestion).
- **F-48 (dashboard side)** — `backend/api/dashboard.py:_heartbeat()`
  still takes the max heartbeat across components. Dashboard work is
  Phase 9; the monitoring-side aggregation (this phase's scope) is fixed.
- **F-49 — config loads are unvalidated and `lru_cache`d.** Not touched:
  no reliability incident traces to it, and config validation semantics
  belong with the phases that own those configs.
- **F-40/F-51/F-53/F-54/F-55/F-56 — data-source limitations** (shared-egress
  rate limits, free-tier data shape, reconstruction approximations):
  environment/data constraints, explicitly Phase 3 territory. Phase 2's
  limiter isolation (§2.3) reduces self-inflicted contention within them.
- **F-44 residual**: backup duration under peak load (4m24 s) is long; it
  is a nightly, off-peak-scheduled job with a 14-day rotation and passes
  verification. Revisit if the DB grows materially.

## 9. What was NOT done

- No GitHub push (per phase instructions; committing happens in Phase 10).
- No strategy logic, thresholds, auditor rules, or execution math changed.
- No actual VM reboot (not permitted); boot recovery verified by
  enablement + `systemd-analyze verify` (§5.8).
- No external alert channel created (none exists in this environment).
