# KNOWN ISSUES — Pump.fun AI Trading Intelligence Terminal

Paper-trading research platform only. This file lists the real, currently
known limitations as of Phase 9 (2026-11-24). Nothing here is hidden from
the performance reporting: unsellable positions, failed fills and missing
data are surfaced, never removed.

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
