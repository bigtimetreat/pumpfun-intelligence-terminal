# Review Brief — for an external reviewer (refreshed 2026-11-26, post-programme)

This repository is a **paper-trading only** Pump.fun intelligence terminal built
2026-11-24 from a written spec (see `README.md`, `BUILD_STATUS.md`,
`KNOWN_ISSUES.md`). It contains **no wallet, no private keys, and no signing
code** — that is enforced in the config loader and by tests, and the Phase 1
audit confirmed the paper-only property by grep across the tree. All P&L is
simulated. The owner (Garret) asked for this code to be published so an
external reviewer can audit the work and identify where it went wrong.

**There are no profitability claims in this brief, because there is no
profitability to claim.** Every strategy configuration ever tested on this
system's own recordings — under honest fills, full costs, and untouched
out-of-sample splits — lost money. The honest summary of the programme below
is that it fixed the system's reliability and accounting, and proved its
strategies do not work on the data available to it.

## What the owner was unhappy about (his words, 2026-11-26)

> "the system sucks it's always down and it has not made a good trade and it
> has only made one type of trade so far it's not working"

That complaint triggered a 10-phase audit/fix programme on 2026-11-26
(Phases 1–9 complete; Phase 10 is this documentation consolidation and the
commit). This brief is the post-programme state.

## What the 10-phase programme did and proved

- **Phase 1 — Full audit (no modifications).** Six parallel read-only audit
  passes plus live-DB evidence: 22 confirmed bugs, 9 likely bugs, 19 design
  limitations, 9 data-source limitations, 5 strategy hypotheses
  (`COMPREHENSIVE_AUDIT.md` §9, findings F-01…F-63; `ROOT_CAUSE_REPORT.md`).
- **Phase 2 — Reliability.** The ~39-hour total provider outage was root-caused
  and proven: the systemd service's environment lacked the egress-proxy
  variables the code reads, so every provider call attempted blocked direct
  egress. Fixed (variables copied to `.env` programmatically — values never
  printed — plus a loud startup WARNING when no proxy is configured). The
  watchdog that was restarting the runner every ~5 minutes (it queried a
  table that does not exist) was rebuilt on the real heartbeat and made
  fail-safe: a measurement failure can never cause a restart. Also: PumpPortal
  re-probe every 120 s, 60 s idle-data watchdog, backoff with jitter,
  per-endpoint rate limiters, single-instance flock, SQLite WAL +
  busy_timeout, backups rebuilt on the Python online-backup API (the sqlite3
  CLI failed against the live DB at every timeout tried), and daily
  log-rotation timers. Recovery was drill-tested (kill -9 → systemd revival
  in 15 s; duplicate instance exits code 2; backup/restore verified).
- **Phase 3 — Data ingestion.** Event provenance is now stamped field by
  field (chain time, slot, signature, provider receipt time, local
  processing time kept separate), every stored row carries a Phase 3 data
  class (CONFIRMED / OBSERVED / RECONSTRUCTED / INFERRED / UNKNOWN), the
  PumpPortal feed runs behind a bounded priority queue with true
  backpressure, and provider health is delivery-based (F-59). Definitive
  verdict, checked against each provider's own documentation: **no free
  provider, from this environment, can supply per-trade / buyer data at
  firehose scale** — PumpPortal trades are metered and need a funded wallet;
  Solana log notifications name no mint and no trader; Shyft free is
  HTTP-only; DexScreener gives buy/sell *counts*, never unique buyers.
- **Phase 4 — Strategies.** One confirmed live-path bug fixed: the sniper's
  suspicious-creator REJECT compared against a classification string the
  classifier never emits — dead safety code since the build (F-14). The
  three data-starved strategies now report DATA SOURCE UNAVAILABLE naming
  their missing inputs, instead of thousands of misleading per-token
  WAIT/REJECT decisions. Per-strategy status is computed and served for
  real (F-17). **No threshold was changed and no strategy was made to
  trade.**
- **Phase 5 — First-block research.** The sub-second sniper hypothesis is
  **not testable in this environment**: median launch-receipt latency is
  ~11 s where measurable at all, and the primary feed carries no chain
  timestamp. Judged purely as a filter over 1,496 recorded launches, every
  configuration lost after costs, in- and out-of-sample. The one externally
  documented exception (dev-buy = 0) did **not** replicate: that cohort
  loses least (−4.4% per trade) but does not profit (win rate 0.9%,
  profit factor 0.036, 0 of 230 reaching 2×).
- **Phase 6 — Deployer intelligence.** The deployer metrics consumed at
  decision time leaked future information four ways (F-46/F-27/F-28) —
  measured materiality: the graduation rate was wrong at 10.7% of
  repeat-creator decision points, always inflated in the sampled examples.
  All leaks closed and leak-proven by tests. A new as-of profile layer
  answers all 16 spec fields with a data class and evidence string each:
  **5 buildable, 3 partial, 8 not buildable** from stored data — all 8
  trace to the missing trade stream. Wallet relationships went from an
  empty schema to 48 evidence-stamped rows (30 STRONG INFERENCE, 18 WEAK
  INFERENCE, 0 CONFIRMED LINK).
- **Phase 7 — Execution & exits.** Eight accounting/execution bugs fixed
  with regression tests (partial-exit PnL, `sold_half_at_2x` set before
  execution, ledger never rebuilt on restart, exit bookkeeping reset on
  restart, exits triggered on mark instead of exit value, exit-sweep
  coverage hole, decorative `risk_limits.yaml`, undeducted migration
  fee), plus the F-63 restructure: sniper variants now have independent
  `(strategy, variant)` portfolios. Net PnL reconciles: 84/99 closed
  trades exact, 15 deltas of exactly one network-cost constant each,
  zero unexplained. Exit research over 31 configurations: **nothing is
  profitable out-of-sample**, including the owner's quick-exit hypothesis
  (positive on validation, −14.67% on the untouched test split) — no live
  exit model was changed on the strength of a refuted validation period.
- **Phase 8 — Backtesting.** Pre-registered experiments (definitions
  written before anything ran). All five sniper filter configurations
  FAIL the Part 22 gates on the same two gates (expectancy > 0, profit
  factor ≥ 1.20). The headline rerun — the deployer filter with Phase 6's
  corrected as-of features, with a passed leak-proof self-test — **upheld
  Phase 5**: the corrected filter is still worse than no filter on the
  full population and a wash on the test split. The Phase 5 result was
  not a leakage artefact.
- **Phase 9 — Dashboard.** Every displayed field was traced through the
  chain DB → snapshot → Worker → D1 → page. Five new snapshot sections
  (strategy statuses with per-variant breakdowns, execution assumptions,
  experiment results, data quality, runner status); heartbeat age computed
  at view time; snapshots older than 10 min get a prominent STALE banner;
  real zeros render as "0" everywhere; and the Phase 8 flaw B-7 (win
  rates counting open trades as losses) was fixed in the shared metrics
  helper. Deployed and live-verified.

Test suite across the programme: **174 → 331 passed**, zero regressions at
every phase boundary. Full per-change detail: `CHANGELOG.md`.

## The strategy verdicts (the part that matters)

- **launch_sniper — balanced: VALIDATED AS FAILING.** The only strategy
  with a testable record. It fails the Part 22 gates in every
  configuration tested, always on expectancy and profit factor.
- **launch_sniper — strict: UNVALIDATED.** Its reputation ≥ 60 gate is
  reachable by construction but met by **zero** of 1,997 launches at
  decision time (corrected as-of reputation maxes at 58.89) — it has
  never been eligible to trade.
- **launch_sniper — dev_buy_zero: UNVALIDATED.** It opened its first
  positions only after the Phase 7 portfolio fix; 1 closed trade by
  Phase 9 — no testable sample. Its live admission rule (dev buy zero
  *or unmeasured*) also selects a materially worse cohort than the
  measured-zero cohort it is named for.
- **graduation_dip, momentum_confirmation, wallet_following:
  UNVALIDATED — DATA SOURCE UNAVAILABLE.** Their gating inputs
  (liquidity lock/burn observation, a per-trade unique-buyer series, a
  followed-wallet trade stream + wallet stats) do not exist on any free
  feed available here. Their logic is fixture-tested; that is not
  validation.
- **hybrid_adaptive: UNVALIDATED** (evaluating, degraded: its ≥ 70
  reputation branch is unpopulated — observed max 63.11 — and its
  confirmation branch needs the same missing trade data).

**No configuration ever cleared the Part 22 gates.** Across Phases 5–8 the
binding constraint is consistent: the recorded price paths themselves
(median maximum favourable excursion is negative; ~94% of paths never
trade above entry at observation cadence), compounded by a ~2–5 minute
observation cadence — not filter choice, exit choice, or accounting error.

## Current live record

At Phase 9 close (2026-11-26 ~21:57 UTC), from the live DB via the
dashboard snapshot: **105 closed paper trades, 0 wins, net −0.484718 SOL;
10 open positions.** The record is live and changes as the runner trades —
quote it as a dated snapshot, not a current figure. Every closed trade is
a `launch_sniper` fill (balanced, plus dev_buy_zero since Phase 7). The
other four strategies have still taken zero trades — now for documented,
named reasons (above), reported honestly by the system itself.

## Verified state of the system at the time of writing

- **Uptime:** the runner runs under systemd (`Restart=always`, enabled on
  boot) with the rebuilt 5-minute watchdog timer, a daily verified-backup
  timer, and a daily log-rotation timer (units in `scripts/systemd/`).
  Known hazard: VM replacements wipe `/etc/systemd/system` — this has
  happened twice (the original ~38 h outage, 2026-11-25 → 2026-11-26, and
  a ~36 min outage during Phase 9); recovery is reinstalling from
  `scripts/systemd/`, and the dashboard showed the Phase 9 outage
  truthfully while it happened.
- **Data pipeline:** PumpPortal (creates/migrations), Solana public RPC
  (fallback + probe + enrichment fallback), Shyft free HTTP (enrichment
  primary, ~6.7 req/s paced, key in `.env` only), DexScreener (polled
  observations, now including buy/sell txn counts). Enrichment coverage
  remains the auditor's ceiling: authority snapshots are broad, holder /
  liquidity / bundle coverage is thin and RPC-budget-bound, and liquidity
  lock/burn has never been observed (0 rows, ever) — so no token can
  reach SAFE_FOR_RESEARCH from live free data.
- **Dashboard:** https://pfterm.pages.dev, Worker API
  https://pf-term-api.bigtimetreat.workers.dev. The silent static-snapshot
  fallback was removed pre-programme (round 4); a fetch failure renders
  an explicit LIVE DATA UNREACHABLE state, and Phase 9 added STALE
  discipline and view-time heartbeat age.

## Remaining problems (summary; full list in KNOWN_ISSUES.md)

1. **F-18 — startup reprocessing is not resumable** (~33 min degraded
   window after every restart). The largest remaining reliability debt.
2. **VM replacements wipe the systemd units** (mitigation:
   `scripts/systemd/` copies; proven twice, still manual).
3. **F-45 — no external alerting channel** exists in this environment;
   supervision revives the runner but cannot notify anyone.
4. **The free-feed trade-stream ceiling** blocks dip/momentum/wallet
   features, 8 of 16 deployer profile fields, the signal exits (F-09),
   and exit model E. It is a data-availability fact, not a bug.
5. **F-13 — probability placeholder hazard** (documented, unwired): its
   labelled set is all-positive, so it would emit 1.0 if ever wired in;
   nothing consumes it today.
6. **F-49 — config validation** is essentially absent.
7. **`feature_engine._latest` NULL-time inclusion** — the same as-of
   leak class Phase 6 closed in deployer metrics, still present in
   shared feature code.
8. **Reporting persistence gaps (Phase 9):** execution assumptions live
   only in runner memory (the DB-built section is labelled NOT
   PERSISTED); provider reconnect counts and ingestion latency are not
   persisted per provider; `price(null)` renders "—" (owner decision
   pending).
9. **Owner decisions outstanding:** reputation recalibration proposals
   (Phase 6 §9); the strict/hybrid threshold questions (reachable by
   construction, unpopulated in practice — lowering them is an
   experimental-design choice, not a fix); Phase 7 proposal P1 (charge
   the simulated network cost on priced-failed paths).
10. **Model limits that stand:** landing repricing is a live NO-OP and
    the failure model is OFF (both now reported as such in every
    snapshot); the PumpSwap fee schedule beyond 3 verified anchors is
    unknown and was not invented; recorded fills are priced from
    launch-constant reconstructed states (39 distinct entry prices
    across 99 closed trades), which bounds how executable the recorded
    PnL can be read as.

## Not in this repository

- `.env` (contains the Shyft RPC URL with its API key, the dashboard sync
  token, and the egress-proxy variables) — excluded on purpose;
  `.env.example` shows the shape. No secret values appear in any phase
  report or in these documents.
- `data/pumpfun.db` (live SQLite database) and `logs/` — runtime data,
  excluded by `.gitignore`. The numbers quoted above come from that
  database via the phase reports and the Phase 9 dashboard snapshot.
- `.venv/` — Python virtual environment.

## Where a reviewer should start

1. `KNOWN_ISSUES.md` — every defect found so far: pre-programme #1–#26,
   then the programme-era section with resolutions marked by phase.
2. `CHANGELOG.md` — every Phase 2–9 change with its problem, fix,
   reason, and test results (Section 1: confirmed fixes; Section 2:
   research and proposals *not* adopted).
3. `COMPREHENSIVE_AUDIT.md` + `ROOT_CAUSE_REPORT.md` — the Phase 1
   evidence base (architecture, findings F-01…F-63, root causes).
4. The phase reports: `RELIABILITY_REPORT.md` (Phase 2),
   `DATA_PROVIDER_AUDIT.md` + `DATA_QUALITY_REPORT.md` (Phase 3),
   `STRATEGY_AUDIT.md` (Phase 4), `FIRST_BLOCK_RESEARCH.md` (Phase 5),
   `DEPLOYER_INTELLIGENCE_AUDIT.md` (Phase 6), `EXECUTION_AUDIT.md` +
   `EXIT_RESEARCH.md` (Phase 7), `EXPERIMENT_RESULTS.md` (Phase 8),
   `DASHBOARD_AUDIT.md` (Phase 9).
5. `strategies/availability.py` + `strategies/status.py` — how the
   system now reports its own missing data.
6. `backtesting/PHASE8_PREREGISTRATION.md` — the experiment definitions
   as recorded *before* the Phase 8 runs.

## Questions for the reviewer

The owner's original questions — why does only one strategy trade, why do
the sniper's entries never see a profit, what would you change first —
now have documented answers (data ceiling; recorded paths that almost
never rise; reliability first, which was done). The updated questions:

1. Given the proven free-data ceiling, is there *any* honest strategy
   design for this environment — or is a paid trade stream (or a
   different market) a hard prerequisite? What would you measure first
   to decide?
2. The deployer filter subtracts value even with leakage corrected and
   reputation compressed to ≈49 for nearly every creator. Is
   point-in-time deployer profiling salvageable on create-payload facts
   alone, or is the signal simply not in the launch data?
3. F-18 (non-resumable startup reprocessing) was deferred by every phase
   that touched the runner. Is the proposed fix — persisting the
   processed-token/sniper sets — the right shape, and what would you
   check before trusting it?
4. The exit research shows validation-period winners reliably dying
   out-of-sample on ~2 days of recorded data. What minimum dataset
   (span, cadence, trade count) would you require before *any* exit or
   filter claim is taken seriously here?
5. Are the Part 22 gates (≥30 closed, expectancy > 0, PF ≥ 1.20,
   DD ≤ 35%, unsellable ≤ 10%) the right bar for a paper system at this
   scale — too strict, too lax, or measuring the wrong thing?
6. What would you change first?
