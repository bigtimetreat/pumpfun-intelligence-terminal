# KNOWN ISSUES — Pump.fun AI Trading Intelligence Terminal

Paper-trading research platform only. This file lists the real, currently
known limitations. Entries #1–#26 are the pre-programme record
(2026-11-24 – 2026-11-25), preserved with their original numbering
because other documents reference it. The section after them —
"Programme era (2026-11-26)" — carries the current remaining problems
from the Phase 1–9 audit/fix programme, keyed to the audit finding
numbers (F-nn, COMPREHENSIVE_AUDIT.md §9) and Phase 8 audit notes
(B-nn). Issues the programme fixed are marked **RESOLVED** with the
fixing phase, not deleted. Nothing here is hidden from the
performance reporting: unsellable positions, failed fills and missing
data are surfaced, never removed.

**Headline remaining problems (detail in the programme section):**
F-18 startup resumability (~33 min reprocessing per restart); VM
replacements wipe the systemd units (mitigated, proven twice); F-45
no external alerting channel; the free-feed trade-stream ceiling
(blocks dip/momentum/wallet features, 8 deployer profile fields, and
exit model E); and the strategy verdicts — balanced VALIDATED AS
FAILING, everything else UNVALIDATED.

## Data / provider limitations

1. **PumpSwap fee tiers encode only 3 verified anchors.** The canonical
   PumpSwap fee schedule has 25 market-cap tiers; only three anchor rates
   were verifiable from free sources (1.25% at low market cap, 1.20%, and
   0.30% at high market cap). `execution/pumpswap_simulator.py` encodes
   those anchors and interpolates between them — the full 25-tier schedule
   was NOT invented. Tier boundaries between anchors are approximations.

2. **No free sub-second historical data.** Bulk sub-second historical
   trade streams are paywalled (Bitquery / Shyft / Helius). The
   200 ms–3 s entry-timing experiment therefore validates on
   forward-collected live data only; it cannot be backtested against
   purchased history. See ENVIRONMENT.md.

3. **Public Solana RPC rate-limits (HTTP 429) on getTransaction bursts.**
   Under burst load, some create events are stored raw with `mint=None`
   rather than being dropped or fabricated. Those events carry their raw
   payload and can be backfilled later, but until then the affected tokens
   are invisible to strategies (they WAIT/REJECT on missing state — the
   honest failure mode).

4. **DexScreener state reconstruction is an approximation.**
   `runner/market_state.py` reconstructs curve/pool state from
   DexScreener USD price *ratios* between consecutive observations (no
   SOL/USD rate is stored, so absolute conversion is impossible). All
   observed price movement is attributed to trades on the tracked venue,
   other traders' fees are ignored in the rescale, and the first
   observation for a mint only anchors the ratio baseline. There is **no
   intervening-trades stream** in the free data set, so queue-position
   cost is captured at observation granularity, not per-trade. This is
   documented in the module itself.

5. **Helius is unavailable without an API key.** Helius returns 401 with
   no key held; no key has been supplied. The public-RPC fallback covers
   the gap at lower rate limits. Shyft / Bitquery streaming and
   Yellowstone gRPC are likewise unavailable on free tiers.

6. **Wallet-following has no qualifying data source in the free set yet.**
   The free PumpPortal websocket provides creates + migrations only;
   per-trade data is metered. With no per-trade stream there is no
   followed-wallet activity to qualify, so the wallet_following strategy
   honestly WAITs in live operation. Its logic is fully tested against
   synthetic fixtures (tests/test_strategies.py), but it has produced no
   live paper trades and cannot until a qualifying free source exists.

## Platform limitations

7. **VM shared-CPU throttling.** This VM runs on a shared/throttled CPU
   allocation. Sustained heavy parallel workloads are throttled; the
   system is therefore designed as a single async runner process with
   batched DB writes. Test-suite wall-clock times vary noticeably between
   runs for the same reason.

8. **Dashboard sync depends on a persistent token (RESOLVED).** Earlier,
   the local→Worker sync relied on an ephemeral token that could expire,
   silently breaking dashboard updates. This is **resolved**: a persistent
   SYNC_TOKEN is set on the Cloudflare Worker and in the gitignored
   project `.env` (mode 600, value never printed or committed), verified
   live with an authenticated push (HTTP 200) and read-back. See
   DEPLOYMENT.md.

9. **One PumpPortal connection only.** PumpPortal bans multiple
   concurrent connections from one source (1-hour ban). The provider
   manager enforces a single connection; a second process must never open
   another PumpPortal connection against the production config.

10. **Simulated network costs are constants, not measurements.** Priority
    fee / tip / base fee in `execution/transaction_costs.py` are labelled
    simulated parameters. Venue fees (bonding curve 1.25% per side) are
    the verified rates; network costs are modelling assumptions and are
    varied by the Part 22 robustness gates, not treated as fact.

11. **Scores are not probabilities.** Launch scores and deployer
    reputation scores are labelled ranking scores. The probability model
    reports INSUFFICIENT_DATA until enough labelled outcomes exist
    (tests/test_scoring.py::test_probability_model_insufficient_data).

## 2026-11-24 — provider health staleness + dashboard blank-fields pass

12. **solana_public_rpc showed a PERMANENT outage ("last success never").**
    Root cause: the provider's health rows were written only by the Solana
    WS fallback path, which runs only while PumpPortal is down. One
    transient fallback handshake timeout (2026-11-24 21:24:55 UTC, a slow
    proxy moment after a PumpPortal drop) became the latest row forever
    once PumpPortal recovered. Fix: `ProviderManager.probe_solana_health()`
    (HTTP getHealth via the proxy-aware client) runs every 60 s in both
    runners and records success/outage truthfully; the fallback retry
    backoff cap was raised to 60 s. Related display bug: dashboard and
    health-check read `last_success_at` from the LATEST row only, but
    outage rows store NULL there — both now take the max across the
    provider's rows, so a transient outage no longer reads as "never
    succeeded" (Command Center and System Operations now agree on
    last-success timestamps; their status fields can still differ by
    seconds mid-build while providers are actively flapping).
13. **Live Paper Trades showed no current price / liquidation / P&L.**
    Root cause: observations never carry `estimated_exit_price` (by
    design — it is the simulator's job), and the executor's reconstructed
    states lived only in the runner's memory. Fix: the runner publishes
    states to the new `market_state_snapshots` table (dirty mints +
    open positions, every 60 s); the dashboard prices positions with the
    same simulator math as the executor (full-position exit price,
    unsellable valued at 0) and shows a written valuation note when a
    position cannot be priced. Token prices (~1e-8 SOL) also rendered as
    `0.000000` at 6 decimal places; the frontend now uses exponential
    formatting below 1e-4.
14. **Phase 3 outputs never reached the dashboard.** The runner never
    invoked the deployer analyzer (deployer_metrics stayed empty), the
    auditor's snapshot tables (authority/holder) had NO writer anywhere
    in production code (every audit check was permanently UNKNOWN), and
    feature snapshots after the first carried no launch score (scanner
    read only the latest). Fixes: runner flushes deployer metrics for
    seen creators every 60 s; new `ingestion/enrichment_collector.py`
    writes authority/holder snapshots from Solana RPC (getAccountInfo /
    getTokenLargestAccounts / getTokenAccountsByOwner) and re-audits;
    scanner takes the latest snapshot WITH a launch score; token
    processing is newest-first so the dashboard's newest tokens are
    processed (and state-published) first; the snapshot's auditor page
    now leads with mints that have stored audits. The sniper's dev-buy
    features were also never mapped from the create payload — now mapped
    (initialBuy -> dev_buy_pct, solAmount -> dev_buy_sol), ending
    "dev buy None%" in decision reasons. Enrichment is live but the
    public RPC rate-limits it (HTTP 429) under the system's own load;
    it retries on a 10-minute per-mint cooldown and audits converge as
    it lands. Bundle/insider scanner fields and the wallet graph remain
    empty for a structural reason: PumpPortal create payloads carry no
    slot and no launch-window transactions, and no funding events exist
    in the free data set — nothing is fabricated to fill them.
15. **Event-loop starvation stalls ingestion after restarts.** The
    supervise loop's synchronous backlog work (audits/features/thousands
    of sniper-horizon evaluations) starves the asyncio loop so websocket
    handshakes time out; one runner instance also needed SIGKILL after
    SIGTERM (30 s). Cooperative yields between supervise sub-steps were
    added; ingestion recovered and new launches are recording again, but
    under sustained backlog the providers still flap — health rows record
    this truthfully and the probe keeps last-success current.
16. **Backtesting page has no runs.** Deliberately not backfilled: the
    recorded DexScreener observations are USD-denominated while the
    replay engine prices in SOL, so a run over today's data would
    publish mis-scaled P&L. The page states the situation in words; a
    genuine first run awaits SOL-denominated price history.
    **RESOLVED in round 2 — see #20.**

## Round 2 (2026-11-24, later still)

17. **Round-1 price fix never reached Garret's screen: stale cached
    JS.** The deployed app.js already contained the exponential price
    formatter and the live snapshot already carried real position
    marks (entry 2.854e-8, current 2.775e-8, liquidation 0.045894,
    unrealized −0.001315) — but index.html referenced app.js and
    styles.css with no cache-busting, so browsers kept rendering with
    the pre-fix script and showed 0.000000. Fixed at the source:
    assets are now referenced as `app.js?v=r2-20261124` /
    `styles.css?v=r2-20261124` (bump the tag on every future deploy),
    and the scanner's mark column now uses the same `price()`
    formatter as positions/timing. Verified on the DEPLOYED assets:
    the live page's own `price()` renders the live position prices as
    2.775e-8 / 2.848e-8 / 2.758e-8 / 2.757e-8 / 2.822e-8.
18. **Supply-units bug in enrichment parsing.** jsonParsed mint info
    reports `supply` in RAW base units, but holder uiAmounts are in
    UI units; round-1 code divided UI amounts by the raw supply,
    which would have understated every concentration/dev-holding
    percentage by 10^decimals. `parse_mint_info` now also returns
    `supply_ui = supply / 10**decimals` and all percentages use it.
    (Invisible until now only because enrichment had never landed.)
19. **Enrichment vs the public RPC rate limit — staged banking +
    lockouts.** The public RPC rate-limits this VM's SHARED egress IP
    per method: other tenants of the same egress keep the budget near
    zero for minutes, then windows open briefly (measured: one HTTP
    200 followed by 429s even at 30 s spacing; at other times several
    calls in a row succeed). Round-1's all-or-nothing per-token pass
    wasted every window it touched. The collector is now STAGED with
    progress banked per stage: (A) authority snapshots for up to 10
    priority mints from ONE batched getMultipleAccounts call, stored
    immediately; (B) holder data one mint at a time; (C) create-tx
    backfill (slot, block time, measured dev buy); (D) launch-window
    bundle measurement. All calls share one limiter: 1 req / 2 s
    pacing, and on 429 a LOCKOUT (45 s, doubling to a 15-min cap)
    during which calls fail fast instead of hammering a closed
    window; any success clears it. Priority at every stage: open
    paper positions first, then newest tokens; cooldowns are per
    stage so banking one stage never blocks the next. First proof:
    2026-11-24 23:17 UTC one window banked authority snapshots for
    all 5 open-position mints + 5 newest others, and their re-audits
    immediately showed real mint_authority PASS / freeze_authority
    PASS (both revoked on-chain, measured). Overall classifications
    stay INSUFFICIENT_DATA until holder/liquidity/bundle layers land
    — 2 of 8 checks is genuinely insufficient, and the auditor's rule
    is not relaxed to fake a verdict. Convergence is opportunistic:
    it depends on free-RPC windows on a shared IP, so no ETA is
    promised. A paid RPC (Helius/QuickNode) would remove this limit;
    none is held and spend is $0 by instruction.
20. **Backtesting runs now exist — and the recorded market never
    rose.** New `backtesting/state_replay.py` replays the runner's
    SOL-native `market_state_snapshots` (each replay event adopts the
    exact recorded state; point-in-time features computed from the
    snapshot series only; runs execute in a scratch DB and only the
    run/result rows are imported, so production positions are never
    touched). Six genuine runs are published (2 strategies ×
    training/validation/test splits, all labelled SIMULATED):
    baseline_simple_momentum took 0 trades in every split — verified
    in SQL that for 0 of 189 multi-snapshot mints does the maximum
    recorded spot price exceed the first recorded spot price (the
    recorded series are mostly constant republishes of position
    states, and the session was a falling tape for these launches);
    baseline_buy_every_eligible took 175/56/78 trades with win rate
    0.0 and net −5.0656 / −0.8639 / −1.2809 SOL. These are honest
    results about a thin, one-directional recorded sample — NOT a
    strategy verdict (Part 22 gates still apply, and the sample will
    thicken as recording continues).
21. **Provider status is now single-source.** Previously Command
    Center and System Operations each derived status differently and
    disagreed within one snapshot. `provider_statuses()` in the
    dashboard API is the only definition (status = the provider's
    most recent health event, success or failure; a latest success
    older than 900 s also reads as outage; last_success_at = max
    across rows), and the snapshot builder injects the IDENTICAL list
    into both sections. Live-verified: both views render the same
    list. Note the corollary: during the shared-egress proxy hiccups
    (all providers ConnectError simultaneously) both views now agree
    on "outage" together — that is the truthful recording the task
    asked for, not a regression.

## Round 3 (2026-11-24, later still) — open positions starved of observations

22. **Open positions received no market observations after entry
    (FIXED).** Root cause: `HistoricalCollector.tracked_mints()`
    (ingestion/historical_collector.py) selected the newest
    `max_mints_per_cycle` (30) tokens by `Token.id` desc on every
    cycle. With hundreds of tokens tracked and new launches arriving
    constantly, a mint fell out of that window within minutes of its
    creation — so the 5 open launch_sniper positions (opened
    21:17–21:21 UTC) each had only 1–2 observations, all at entry
    time, while 37 observations landed in 30 min for other tokens.
    Consequences: position marks froze at entry-time reconstructions,
    unrealized P&L never moved, price-based exits could never trigger,
    and the stale positions held the strategy's max-concurrent cap so
    thousands of later BUY decisions were blocked. Fix: the collector
    now has a priority set — `priority_mints()` = every mint with an
    OPEN `paper_positions` row (any strategy) — and `tracked_mints()`
    polls all priority mints first each cycle, with the newest-token
    rotation filling the remaining budget. Regression test:
    `test_open_position_mint_always_in_observation_priority`.
23. **The 3h time exit depended on a fresh observation arriving
    (FIXED).** Exit evaluation only ran from
    `PaperTrader._process_observation`, so a position whose mint
    stopped being observed was never evaluated again — the time exit
    included. Fix: the supervise loop now runs
    `PaperTrader._sweep_time_exits()` every `exit_sweep_interval`
    (30 s): every position aged past the exit manager's horizon is
    re-evaluated against the best available reconstructed state (the
    same state the fill engine re-prices at landing), and when the
    exit closes the position the trade journal's outcome notes record
    `exit_trigger=scheduled_time_exit_check`, `mark_stale`,
    `last_observation_at` and `mark_age_seconds`. Regression test:
    `test_time_exit_sweep_closes_aged_position_with_stale_mark`.
24. **Restart re-anchored position marks at post-restart prices
    (FIXED).** The reconstructed state rescales by the RATIO between
    consecutive DexScreener observations, and the USD baseline lived
    only in the provider's memory. After any restart, the first fresh
    observation for a restored position's mint silently became the
    new baseline (ratio 1.0 forever after if the provider's price was
    static), so the entire entry->now move was invisible and marks
    sat at entry level despite observations flowing again. Fix:
    `PaperTrader._restore_positions()` re-anchors the provider's USD
    baseline at each restored mint's latest stored
    `market_observations` row; the next fresh observation then
    rescales the state by the true ratio and price exits evaluate on
    real prices. Regression test:
    `test_restore_positions_reanchors_usd_baseline`.
25. **Enrichment RPC bottleneck on the public endpoint (MITIGATED by
    Shyft).** Item 19's staged banking worked around the public RPC's
    per-IP 429 wall but could not beat it: holder snapshots and
    bundle observations stayed at 0 and slot backfill crawled (25
    tokens) because `getTokenLargestAccounts` and friends were almost
    always rate-limited. A free Shyft account (key in .env only,
    `SHYFT_RPC_URL`) is now the PRIMARY HTTP JSON-RPC for all
    enrichment calls (`EnrichmentCollector._rpc` tries Shyft first,
    paced ~6-7 req/s under the free tier's 10 req/s cap, HTTP only —
    PumpPortal/public websockets unchanged). The public endpoint
    remains the fallback: a Shyft failure suspends Shyft
    collector-side (60 s doubling to 15 min) WITHOUT tripping the
    shared limiter lockout, so the fallback is never blocked by
    Shyft's errors. Item 19's lockout/staging machinery still governs
    the public path. Regression tests:
    `test_shyft_primary_used_when_healthy`,
    `test_shyft_429_falls_back_to_public_without_lockout`,
    `test_shyft_transport_error_falls_back_to_public`.

## Round 4 (2026-11-25) — dashboard rendered build-time data as if live

26. **Silent static fallback masked live-fetch failures (FIXED).**
    Symptom (verified by the boss in fresh browser loads, 00:55–00:58
    UTC): the Pages app rendered the build-time `snapshot.json`
    (generated_at 2026-11-24T21:03:50Z, heartbeat null, system_online
    false, every view empty) under a SYSTEM OFFLINE banner, while the
    Worker API simultaneously served the live snapshot (current
    generated_at, system_online true, 5 active positions, ~623 KB)
    with the correct `Access-Control-Allow-Origin`. Diagnosis: the
    deployed index.html carried the correct `PF_API_BASE`, the
    deployed app.js was byte-identical to source, and the Worker
    answered 5/5 curl probes with 200, the correct constant CORS
    header (with and without an Origin header), strict-JSON-valid
    payload (no NaN/Infinity), TTFB 0.4–1.3 s — no server-side defect
    was found that would fail the fetch, and the browser-side throw
    itself could not be reproduced from this VM (its Chromium is
    policy-locked to the agent harness; no standalone browser load is
    possible here). The structural root cause of the *symptom* is
    certain, though: `load()` tried the API once — no timeout, no
    retry — and on ANY failure silently fell through to the static
    file, rendering build-time data indistinguishable from live data.
    Fix (round 4): the fallback is deleted. `load()` now fetches the
    API only, with a 15 s AbortController timeout and one retry after
    2.5 s; on failure the page renders an explicit LIVE DATA
    UNREACHABLE state (header, banner and view all say the API did
    not respond and that nothing shown is current; auto-retry every
    60 s plus the Refresh button). `dashboard/frontend/snapshot.json`
    is deleted and no longer deployed (a request for it now returns
    the Pages SPA fallback HTML, not data). The Worker additionally
    sends `Cache-Control: no-store` and `Vary: Origin` on every JSON
    response so no intermediary can cache a snapshot or a CORS-less
    copy. Assets bumped to `?v=r4-20261125`. Regression tests:
    tests/test_round4_fixes.py (6). `dashboard/sync.py --write-static`
    remains only as a local debugging copy and is labelled as such —
    the frontend never reads it.


## Programme era (2026-11-26) — Phases 1–9 audit/fix programme

Finding numbers (F-nn) are from COMPREHENSIVE_AUDIT.md §9. Suite
counts: the programme took the test suite from 174 passed
(pre-programme) to 331 passed (Phase 9 close). Per-fix detail is in
CHANGELOG.md (entries C-01…C-58) and the phase report named with
each item.

### Resolved by the programme (marked, not deleted)

- **F-01 — watchdog restarted the runner every ~5 min. RESOLVED,
  Phase 2.** It queried a non-existent table
  (`component_heartbeats`) and read an infinite heartbeat age on
  every tick. Rebuilt on `system_health.last_heartbeat` for
  component `paper_trader`, read-only, 900 s threshold, and
  fail-safe: a measurement failure logs an ERROR and never restarts.
  (RELIABILITY_REPORT.md §2.7.)
- **F-52 — ~39 h total provider outage. RESOLVED, Phase 2.** The
  systemd unit's environment lacked the egress-proxy variables the
  code reads; every provider call attempted blocked direct egress.
  Variables copied to `.env` programmatically (values never printed);
  the runner now logs a startup WARNING when no proxy is configured.
- **F-02 / F-03 / F-25 — feed resilience. RESOLVED, Phase 2.**
  PumpPortal is re-probed every 120 s while the fallback runs (20 s
  probation before adoption); a data-dead socket is torn down by a
  60 s idle-data watchdog; one bad payload can no longer tear down
  the feed.
- **F-38 / F-05 / F-23 / F-24 / F-21 / F-04 — backoff and limiter
  defects. RESOLVED, Phase 2.** Backoff gained equal jitter;
  enrichment rate limiters are per-endpoint (a public lockout no
  longer blocks Shyft, and vice versa); transport errors no longer
  penalise as rate limits; a Stage A error no longer aborts the
  enrichment cycle; Stage D is reachable when Stages A–C are empty.
- **F-29 / F-30 — invisible task deaths; duplicate runners.
  RESOLVED, Phase 2.** Supervised task wrapper restarts dead
  components and counts restarts; a single-instance `flock` on
  `logs/runner.lock` makes a second instance exit with code 2
  (verified live).
- **F-22 — SQLite contention. RESOLVED, Phase 2.** WAL +
  `busy_timeout=30000` + `synchronous=NORMAL` on both session
  factories; a second writer now waits and commits instead of
  failing instantly.
- **F-44 — backups. RESOLVED, Phase 2** (with a residual, below).
  Rebuilt on the Python online-backup API (the sqlite3 CLI failed
  against the live DB at every timeout tried); daily scheduled,
  verified (`integrity_check` + table counts), 14-day pruning,
  restore drill passed.
- **F-48 (monitoring side) — health aggregation. RESOLVED,
  Phase 2.** Latest-per-group subqueries replace full-table scans;
  runner uptime / last event / provider event counts / DB latency
  metrics added.
- **F-41 — event provenance. RESOLVED, Phase 3.** Chain timestamp,
  slot, signature, provider receipt time and local processing time
  are now separate stored fields (`processed_at` is new); within-slot
  ordering is recorded as UNKNOWN because no free provider exposes
  it. New modules `ingestion/data_classification.py` (CONFIRMED /
  OBSERVED / RECONSTRUCTED / INFERRED / UNKNOWN) and
  `ingestion/data_quality.py`; pre-Phase-3 rows are reported as
  UNCLASSIFIED_PRE_PHASE3, never backfilled with guesses.
- **F-59 — PumpPortal health semantics. RESOLVED, Phase 3.** "ok" is
  now delivery-based ("data flowing: N messages delivered…",
  re-asserted on actual receipt, throttled to one row per 60 s),
  not connect-based.
- **F-39 — DexScreener budget. RESOLVED, Phase 3.** Both pollers
  share one process-wide pacing gate (0.25 s minimum interval).
- **F-14 — sniper's suspicious-creator REJECT was dead code.
  RESOLVED, Phase 4.** `strategies/launch_sniper.py` compared
  against `"suspicious"`, a classification string the classifier
  never emits; it now compares against `"repeatedly-suspicious"`.
  Regression-tested both ways.
- **F-17 — strategy status hard-coded. RESOLVED, Phase 4.**
  `/api/strategies/status` serves computed per-strategy status from
  the new `strategies/status.py`; `strategies/availability.py`
  gives each strategy a live DATA SOURCE UNAVAILABLE report naming
  its missing inputs instead of per-token WAIT/REJECT churn.
- **F-11 (buildable third) / F-12 (buildable part). RESOLVED,
  Phase 4.** `largest_bundle_group_size` is wired in the feature
  engine (it was a pure name mismatch); the runner surfaces
  `tx_count_series` / `buy_sell_imbalance_series` from the Phase 3
  DexScreener txn-count columns — aggregate counts, explicitly not
  unique buyers. The remaining features under these findings are
  unbuildable (see the trade-stream ceiling below).
- **F-46 / F-27 / F-28 — deployer as-of leaks. RESOLVED, Phase 6.**
  `metrics_as_of` no longer leaks current status, unfiltered bundle
  rows, or NULL-time rows into historical answers (measured
  materiality: the old graduation rate was wrong at 97 of 904
  repeat-creator decision points, 10.7%, always inflated in the
  sampled examples); stored metrics are always `as_of`-stamped and
  deduplicated (pre-Phase-6 rows remain NULL — they cannot be
  retro-stamped honestly); `insider_analysis` is read-only and
  as-of-correct. New as-of profile layer:
  `intelligence/deployer_profile.py`; new relationship producer:
  `intelligence/relationship_builder.py` (48 rows: 30 STRONG
  INFERENCE, 18 WEAK INFERENCE, 0 CONFIRMED LINK). New decision
  features: `historical_survival_rate`, `deployer_launches_24h`,
  `deployer_launches_7d`.
- **F-07 / F-08 / F-10 / F-35 / F-33 / F-34 / F-15 / F-37 —
  execution and exit accounting. RESOLVED, Phase 7.** Partial-exit
  PnL now accumulates all legs; `sold_half_at_2x` is set only by a
  post-fill confirm step; `rebuild_ledger()` replays fills at
  startup (exact — the network cost is a deterministic constant);
  exit bookkeeping (`peak_price` / `sold_half_at_2x` /
  `cost_basis_sol`) is persisted on `paper_positions`; exit
  triggers use estimated exit value, not the mark; the exit sweep
  covers **all** open positions and persists staleness
  (`exit_stale*`); `config/risk_limits.yaml` is wired into
  ExitManager; the 0.015 SOL migration fee is deducted when seeding
  graduated pools. Net PnL reconciliation: 84/99 closed trades
  exact, 15 deltas of exactly −0.001505 SOL (the old restore path
  dropping one entry network cost each), **zero unexplained**; the
  15 historical rows were not rewritten.
- **F-63 — sniper variants shared one portfolio. RESOLVED,
  Phase 7.** Portfolios are keyed `(strategy, variant)` end to end,
  each with its own 10 SOL bankroll, ledger, position keys, cap and
  daily-loss accounting; the startup migration attributed 104/104
  live trades to balanced, and dev_buy_zero opened its first
  positions ever under its own cap.
- **F-09 — signal exits dead. DISPOSITIONED, Phase 7 (not wired —
  no data).** Dev-selling / insider-selling / liquidity-deterioration
  exits were dead because the runner passed `signals={}`. All three
  sources were checked against the live DB: zero sell/trade events
  exist, `insider_sell_pressure` is NULL everywhere, and liquidity
  snapshots hold no per-mint trajectory. All three are published as
  DATA UNAVAILABLE in every snapshot; nothing was fabricated.
- **B-1 — chronological splits dropped final-timestamp events.
  RESOLVED, Phase 8.** `backtesting/state_replay.py` used the last
  event's timestamp as an end-exclusive bound; it is now last
  timestamp + 1µs, regression-tested.
- **B-7 — win rate counted open trades as losses. RESOLVED,
  Phase 9.** Win rate is now computed over closed trades only
  (UNSELLABLE counts as closed/terminal) in
  `backtesting/performance_metrics.py`; open trades are their own
  count in the daily/weekly reports.
- **Dashboard truthfulness. EXTENDED, Phase 9** (on top of
  pre-programme #12–#26): five new snapshot sections
  (strategy_statuses, execution_assumptions, experiment_results,
  data_quality, runner_status rendering); heartbeat age computed at
  view time; snapshots older than 10 min get a prominent STALE
  banner; real zeros render as "0" everywhere — never a blank or a
  bare dash for a count.

### Still open — reliability and operations

- **F-18 — startup reprocessing is unbounded and non-resumable.**
  Every restart re-runs ~33 minutes of backlog reprocessing in a
  degraded window. Deferred in Phase 2 (the fix changes the runner's
  core processing loop) and observed again at the Phase 7 restart;
  positions and exits are covered by the F-34 sweep once the runner
  is up, and restarts are now rare and supervised — but this remains
  the single largest reliability debt.
- **VM replacements wipe `/etc/systemd/system`.** The installed
  units live outside the persistent home directory. Mitigation: the
  canonical copies live in `scripts/systemd/` in this repo;
  reinstall + re-enable all timers after any VM replacement. Proven
  twice: the original ~38 h outage (2026-11-25 02:58 →
  2026-11-26 17:03 UTC, pre-programme) and the Phase 9 incident
  (2026-11-26 21:01 UTC, runner down ~36 min, units reinstalled,
  10 open positions intact).
- **F-45 — no external alerting channel.** Supervision lives outside
  the process (systemd `Restart=always` + watchdog timer + scheduled
  backup/log units), so a dead runner is revived and a wedged one
  restarted without any in-process alert firing — but nothing can
  *notify* anyone: no email/webhook channel is configured anywhere
  in this environment, and none was invented.
- **F-44 residual — backup duration under peak load.** The
  post-fix drill took 4m24 s while the runner was in peak startup
  reprocessing. It is a nightly, off-peak job with verification and
  14-day rotation; revisit if the DB grows materially.
- **F-49 — config validation.** Config loads are unvalidated and
  `lru_cache`d (the paper-only flag check in the config loader is
  the only validation performed, and the runner itself never checks
  it — the paper-only property rests on the absence of live-trading
  code, which the Phase 1 audit confirmed). No incident traces to
  this; it remains open.

### Still open — the free-data ceiling (structural, not bugs)

- **RESOLVED 2026-11-26 (data-pipeline programme) — the ~90 s
  market-state delay.** Market state for tracked mints is no longer
  driven by the DexScreener poller (60 s cycle + ~14 s sequential
  fetches; measured open-position observation gaps median 74.1 s /
  p90 81.1 s). A standard Solana websocket `accountSubscribe`
  stream over bonding-curve accounts (ingestion/curve_stream.py)
  now installs exact chain state per trade — post-cutover measured
  inter-update gaps median 0.612 s / p90 6.1 s — with the poller
  demoted to fallback/reconciliation and standing down per-mint
  while stream state is fresh (120 s). Full trace, provider
  comparison, and AFTER measurements: DATA_PIPELINE_ROOT_CAUSE.md
  and PROVIDER_COMPARISON.md. Per-trade *attribution* (who traded,
  unique buyers) remains unavailable — see the trade-stream item
  below; curve *state* no longer needs it.
- **F-64 — a minority of never-traded classic bonding-curve
  accounts carry an impossible virtual-SOL value from creation**
  (73,872–144,198 SOL observed on accounts whose token reserves
  sit at pristine launch state, with 2–3 lifetime signatures; the
  identical value appears on unrelated accounts, so the field is
  not curve state for this class — mechanism unresolved). The
  curve stream's plausibility gate rejects these states
  (`rejected_implausible` in the stream stats); affected mints
  stay on poller coverage, which for these dead tokens has no
  usable price either. 5 of the 10 open positions at the
  2026-11-26 cutover were this class. Mayhem-mode curves are a
  separate, legitimate class (virtual SOL can drain toward zero)
  and are gated under their own envelope. Detail:
  DATA_PIPELINE_ROOT_CAUSE.md §6.
- **Trade-stream ingestion is unavailable on free feeds.**
  PumpPortal trade subscriptions are metered (0.01 SOL per 10,000
  trades) + API key + funded wallet — excluded by the $0 /
  paper-only rules. Solana `logsSubscribe` carries every trade but
  names no mint and no trader; attribution would need one
  `getTransaction` per trade against a shared 40 req/10 s-per-method
  budget. Shyft free is HTTP-only (no stream). DexScreener `txns`
  windows are the one scalable free activity signal — buy/sell
  *counts*, never unique buyers. This single gap blocks:
  - graduation_dip's `unique_sell_buy_ratio_5m` and
    `sell_pressure_stabilising` features;
  - momentum_confirmation's gating `unique_buyers_series`
    (`unique_buyers` is 0 in every stored snapshot) and the optional
    `insider_selling_trend`;
  - wallet_following entirely (no followed-wallet activity stream,
    and no wallet-stats producer can exist without trade history —
    assessed again in Phase 6, still not buildable);
  - hybrid_adaptive's confirmation branch (branch (i) is separately
    unpopulated — see owner decisions below);
  - **8 of the 16 deployer profile fields** (early sell rate,
    median time to first/major sell, funding relationships,
    repeated coordinated buying, historical selling behaviour,
    associated fee payers, and the sell-side parts of the profile —
    full per-field table in DEPLOYER_INTELLIGENCE_AUDIT.md §2;
    5 fields are live as-of, 3 partial, 8 not buildable);
  - **exit model E** (creator/insider selling warning) in the
    Phase 7 exit research — DATA UNAVAILABLE, zero sell/trade
    events exist to replay — and the F-09 signal exits above.
  The affected strategies report DATA SOURCE UNAVAILABLE via the
  Phase 4 availability probes, which flip automatically if a real
  trade stream ever exists.
- **Landing repricing is a live NO-OP; the failure model is OFF.**
  The repricing machinery is real and test-proven, but the live
  state provider supplies no intervening trades and ignores
  `at_time`, so decision and landing states are identical. The
  probabilistic landing-failure model's rate is 0 and stays OFF by
  decision — no defensible rate can be derived from available data.
  Both states are now published in every snapshot
  (`runner_status.execution`) instead of silently implied.
- **F-40 residual — starvation windows outside the position path.**
  The graduation poller's newest-30 window and the enrichment
  collector's newest-300 queue still orphan older tokens (the
  open-position path was fixed pre-programme, #22). Orphaning is
  measured by `ingestion_quality()`; retuning it is a scheduling
  policy decision, deferred in Phase 3 and Phase 4.
- **F-55 residual — slot coverage.** PumpPortal create payloads
  carry no slot and no chain timestamp (provider fact); token-level
  slot coverage was 5.71% in the Phase 9 live snapshot and grows
  only via the create-transaction backfill on a contended RPC
  budget.
- **Liquidity lock/burn is never observed** (extends #1/#14):
  `locked_pct` / `burned_pct` are NULL in every liquidity snapshot
  (0/35 at Phase 8) because the collector deliberately does not copy
  values from reconstructed state. Consequence: the auditor's
  liquidity check can never PASS on live data, no token can reach
  SAFE_FOR_RESEARCH from live free data, and graduation_dip's first
  gate is unverifiable — an honest ceiling, handled by DSU
  reporting, not by filling in numbers.
- **Pre-programme items #1–#6 stand as written**, with these
  programme-era updates: #1 (PumpSwap anchors) — Phase 7 verified
  the 3 anchors and the conservative handling of the unverified
  range (see fee item below); #2 (no free sub-second history) —
  Phase 5 measured it: median receipt latency ~11 s where
  measurable, so sub-second claims are untestable here in either
  direction; #4 (DexScreener reconstruction) — Phase 3 labelled
  every reconstructed state RECONSTRUCTED and added staleness
  helpers; #6 (wallet-following data) — now formalised as the
  trade-stream ceiling above.

### Still open — model and measurement limitations

- **F-13 — probability placeholder hazard (documented, unwired).**
  `scoring/probability_model.py::predict` emits the historical
  graduation base rate once ≥30 labelled outcomes exist, and the
  labelled set was all-positive (token failure statuses are never
  recorded), so it would emit 1.0. Verified in Phase 4 and again in
  Phase 8: **no strategy and not the runner imports it** — its only
  caller is a test; neither research harness imports it either.
  Phase 6's outcome labels (RUG/COLLAPSED from recorded
  trajectories) supply an honest negative side, but the model was
  deliberately **not** wired to them; anyone wiring it must report
  the label censoring rate alongside any base rate, or F-13 repeats
  with better-looking inputs.
- **`feature_engine._latest` NULL-time inclusion (leak class,
  Phase 6).** Snapshot lookups still admit NULL-timestamp rows into
  as-of feature builds — the same leak class Phase 6 closed in
  `metrics_as_of`, but in shared Phase 3 code outside Phase 6's
  deployer scope. Flagged in DEPLOYER_INTELLIGENCE_AUDIT.md §11;
  not yet fixed.
- **Phase 8 documented backtesting flaws (not fixed):** B-2
  "before-costs" PnL still deducts entry costs (conservative
  direction; fix needs a schema change); B-3 `historical_runner`
  records a non-closing PARTIAL exit as UNSELLABLE at 0 proceeds;
  B-4 `historical_runner.load_events_from_db` feeds USD mark prices
  as SOL prices and kinds MIGRATION as "trade" (no production
  caller); B-5 classifier sample-gate label mismatch (counts all
  trades, labelled "closed"); B-6 `first_block_experiment` and
  `performance_metrics` define win rate / PF differently — never
  compare metrics across the two modules; B-8 weekly calibration
  counts BUY decisions, not trades (up to ~21× per trade).
- **Reconstructed-state pricing bounds the record's meaning**
  (extends #4): Phase 7's reconciliation found only 39 distinct
  entry prices across the 99 closed trades (the launch-constant
  entry appears in 26/99) — recorded fills are priced from
  launch-constant reconstructed states, so the recorded PnL bounds
  how executable the results can be read as, in both directions.
  Exit evaluation is likewise bounded by observation cadence
  (median first post-entry state ~150 s in Phase 5's sample, 297 s
  on the Phase 7 research copy).
- **PumpSwap fee schedule beyond the 3 verified anchors is
  unknown** (extends #1). The tiers encode exactly the verified
  anchors (1.25% at low market cap, 1.20%, 0.30% at high market
  cap); the unverified 1,470–98,240 SOL range holds the last
  verified 1.20% — an upper bound that overstates rather than
  understates fees (Phase 7). The full 25-tier schedule was not in
  any free source and was not invented.
- **Simulated network costs are constants** (#10 stands): priority
  fee / tip / base fee total 0.001505 SOL per attempt, labelled
  SIMULATED everywhere; real priority fees are auction-priced and
  cannot be known to a paper engine.

### Still open — dashboard / reporting persistence

- **`execution_assumptions` is not persisted (Phase 9).** The
  executor's status exists only in runner memory. The DB-built
  snapshot section is labelled "NOT PERSISTED — runner-memory only"
  and carries code-verified constants; the live values reach the
  dashboard only via the runner-injected `runner_status` (which the
  frontend prefers). Persisting executor status to a table is the
  clean fix — proposed in DASHBOARD_AUDIT.md, not done.
- **Provider reconnect counts / ingestion latency are not persisted
  (Phase 9).** Provider health rows record status + last-success,
  but no reconnect counter or latency percentiles are persisted per
  provider in a form the snapshot can truthfully publish; the Data
  Quality view shows what `ingestion_quality()` actually measures.
  (In-process counters exist — listener `reprobe_attempts` /
  `reprobe_successes`, health `db_query_latency_ms` — but they are
  not a persisted per-provider series.) Not fabricated.
- **`price(null)` renders "—" (owner decision, Phase 9).** Pinned by
  a round-2 regression test; a price is not a count, so the Phase 9
  zero-count rendering fix deliberately did not change it. Left
  as-is, flagged for an owner decision.
- **No single data-completeness scalar exists (Phase 9).** The
  panel shows `provenance_completeness` (event_time / slot /
  processed_at %) rather than an invented combined number.

### Owner decisions outstanding

- **Reputation recalibration (Phase 6 §9 proposals).** No live
  scoring formula, weight, or threshold was changed by the
  programme. Proposals awaiting the owner: judge reputation on
  labelled outcomes only, not raw launch counts; reclassify
  `developer_dump_probability` as UNKNOWN-class until sell data
  exists (its live basis is a failure-fraction fallback, and
  failures are ~never recorded). The as-of rerun the proposals
  asked for was done in Phase 8 — the corrected deployer filter
  still does not help (see verdicts below).
- **Strict / hybrid threshold questions.** Strict's reputation ≥ 60
  and hybrid branch (i)'s ≥ 70 are both **reachable by
  construction** (shrinkage caps: n=2 → 64.29, n=4 → 72.22) but
  empirically unpopulated: at decision time, corrected as-of
  reputation over 1,997 launches maxes at 58.89 with **zero**
  launches ≥ 60, so strict has zero decision-time-eligible launches
  by construction-in-practice; hybrid's observed max was 63.11
  (Phase 4) with 0 rows ≥ 70. Lowering either bar is an
  experimental-design choice for the owner (Phase 4 suggested, e.g.,
  strict toward 55, without recommending it as a "fix"); neither
  value was changed.
- **Phase 7 proposal P1 — network cost on priced-failed paths.**
  Among failure paths, only the RNG landing-failure path charges
  the 0.001505 SOL simulated network cost; priced-FAILED,
  below-min-fill, and unsellable-exit failures charge 0. Charging it
  symmetrically is proposed, not made — it alters live PnL
  behaviour, so it is the owner's call.
- **Phase 7 proposal P2 — decided: no live exit-model
  replacement.** Six exit models (31 configurations) were tested
  counterfactually; every configuration is negative on the
  untouched test split, including the validation-selected combined
  model and the owner's quick-exit configuration (TP +10% / 30-min
  horizon: +8.66% on validation, −14.67% on test — a selection
  artefact). The live creator_baseline stack stays until denser
  observation data exists.

### Strategy verdicts (Phase 8, EXPERIMENT_RESULTS.md)

- **launch_sniper — balanced: VALIDATED AS FAILING.** The only
  strategy with a testable record. It fails the Part 22 gates in
  every configuration tested (Phases 5, 7, 8), always on the same
  two gates — expectancy > 0 and profit factor ≥ 1.20 — while
  passing sample size, drawdown and unsellable-rate gates. Live
  record at Phase 9 close: 105 closed / 0 wins / −0.484718 SOL
  (all variants combined; the record is live and changes).
- **launch_sniper — strict: UNVALIDATED.** Zero decision-time-eligible
  launches (see owner decisions above); 0 fills.
- **launch_sniper — dev_buy_zero: UNVALIDATED.** 5 positions opened
  after the F-63 fix; 1 closed by Phase 9 — no testable sample.
  Note the Phase 5 finding: the live variant admits unmeasured dev
  buy as zero, and that admission rule performed materially worse
  (−7.26%) than the measured-zero cohort it is named for (−4.44%);
  any future use of the signal must require a *measured* zero.
- **graduation_dip, momentum_confirmation, wallet_following:
  UNVALIDATED — DATA SOURCE UNAVAILABLE** (trade-stream ceiling
  above). Their logic is fixture-tested; that is not validation.
- **hybrid_adaptive: UNVALIDATED** (EVALUATING, degraded: branch (i)
  unpopulated, branch (ii) data-blocked).
- **No configuration, filter subset, or exit stack tested in
  Phases 5–8 has ever cleared the Part 22 gates.** The binding
  constraint across all evidence is the recorded price paths
  themselves (median MFE negative; ~94% of paths never trade above
  entry at observation cadence), compounded by observation cadence
  — not filter choice, exit choice, or accounting error.
