# PHASE 8 — PRE-REGISTRATION (written BEFORE any Phase 8 experiment is run)

**Timestamp (UTC):** 2026-11-26 20:01 UTC (pre-registration written after the
DB copy was taken and inspected for row counts / feature census only; NO
experiment, filter evaluation, or outcome simulation for Phase 8 had been
run at the time of writing).
**Worker:** Worker A (experiments), Phase 8 — Backtesting. PAPER-ONLY.

## 1. Data source and snapshot

- Source: read-only online backup (Python `sqlite3` backup API) of the live
  `data/pumpfun.db`, taken **2026-11-26 19:59:49 UTC**.
- Copy path: `~/workspace/pumpfun-phases/phase8-work/p8_copy.db`
  (workspace disk, NOT /tmp — /tmp is a 512 MB tmpfs and the DB is 352 MB).
- Copy verified openable read-only; row counts at snapshot:
  tokens 2,129; token_events 2,197; feature_snapshots 90,183;
  market_state_snapshots 12,801; paper_trades 109.
- The live DB / live runner are NEVER written to by this phase. All work
  runs against the copy. A separate scratch copy is used for the
  leak-proof self-test (§7) so hypothetical future events never touch
  even the research copy's feature path results.
- Recorded period: CREATE events from **2026-11-24 21:17:50 UTC** to
  **2026-11-26 19:59:32 UTC** (~46.7 hours).

## 2. Population and chronological splits (Phase 5 convention, unchanged)

- Population: launches = tokens with a CREATE event AND an earliest
  feature snapshot, loaded by `backtesting/first_block_experiment.load_launches`
  (unchanged). Expected size: ~2,000 (Phase 5: 1,496 at 1,588 tokens;
  snapshot now holds 2,129 tokens / 2,128 earliest snapshots). The exact
  realised N is reported in results; no launch is excluded for any other
  reason.
- Splits: chronological by launch receipt time t0 (provider receipt of
  CREATE, the Phase 5 definition): **train = first 50%, validation =
  next 25%, test = last 25%** (`first_block_experiment.chronological_split`).
  Expected sizes ≈ 1,000 / 500 / 500. The **test split is reported, never
  used for selection**; nothing is fitted on any split — all thresholds
  are the live variants' own values, untuned.
- Feature availability rule (as-of only): every filter reads ONLY the
  launch's earliest feature snapshot (slot-0 facts: create-payload values
  and creator history as computed at decision time), EXCEPT Experiment 2,
  where the deployer features are recomputed point-in-time with Phase 6's
  corrected machinery (§6). No holder snapshot, transaction, metric, or
  state from after t0 enters any filter. Exit paths use recorded
  post-entry states only (that is outcome data, not features).

## 3. Strategy / filter definitions (from `strategies/launch_sniper.py`, balanced variant)

Live `balanced` variant thresholds: `max_dev_buy_pct = 10.0`,
`min_reputation = 40.0`, `allow_unknown_creator = True`. The live
`evaluate()` decomposes into these components (order in code):

- **MAYHEM** (kept in configs 1–4, dropped only in NO-FILTERS):
  REJECT if `is_mayhem_mode`. (Phase 5 census: the key never appears in
  recorded features; expected inert.)
- **DEPLOYER component D**: REJECT if
  `creator_classification == "repeatedly-suspicious"`; no BUY if
  reputation is missing or `creator_sample_size == 0` (live balanced
  returns WAIT — not a trade — so counterfactually not eligible);
  REJECT if `deployer_reputation_score < 40`.
- **FIRST-BLOCK / launch-transaction component F** (Phase 5 Experiment B
  layer — the slot-0 launch facts): REJECT if mint or freeze authority
  is present and not revoked (when known); REJECT if
  `dev_buy_pct > 10.0`. **Live semantics**: a missing dev-buy reading
  PASSES (the code as written). Definition note: Phase 5's Experiment D
  showed the *additional* first-block **activity** data (other-buyer
  transactions, bundle groupings at the horizon) is empty in this
  environment — that is a statement about extra data, not about these
  two checks, which ARE populated (dev buy measured on ~75% of Phase 5
  launches). F is therefore defined as the authority + dev-buy checks,
  exactly Phase 5's B layer.
- **BUNDLE component B**: REJECT if `creator_initial_allocation > 10.0`
  (the sniper's only bundle-derived check; the allocation is sourced
  from bundle observations — `feature_engine` maps
  `bundle_observations.creator_initial_allocation` into features; the
  sniper whitelist contains no other bundle field). A missing allocation
  PASSES (check skipped when None, as coded). **Pre-registered
  expectation**: Phase 5 found this field null in 1,587/1,587 earliest
  snapshots, and the pre-run census of this snapshot found it non-null
  in **0 / 2,128** earliest snapshots (bundle_observations holds only
  7 rows total). B is therefore expected to be **empirically empty**:
  FULL ≡ NO-BUNDLE is the expected result and, if realised, will be
  reported as equality, not manufactured into a difference.

### The five configurations (Experiment 1)

| # | Config | Definition |
|---|---|---|
| 1 | FULL | MAYHEM ∧ D ∧ F ∧ B (= live balanced, live semantics) |
| 2 | NO-DEPLOYER | MAYHEM ∧ F ∧ B |
| 3 | NO-FIRST-BLOCK | MAYHEM ∧ D ∧ B |
| 4 | NO-BUNDLE | MAYHEM ∧ D ∧ F |
| 5 | NO-FILTERS | buy every launch (ALL baseline) |

Eligibility is a BUY decision under the component conjunction; WAIT and
REJECT are both "not eligible" (no trade), matching Phase 5.

## 4. Execution assumptions (Phase 7 verified cost model)

- Entry: simulated with `execution/bonding_curve_simulator.simulate_buy`
  into the recorded launch (seed) curve state — the Phase 5 seed bracket
  (headline). Size **0.0472 SOL** (median live fill; Phase 5 convention
  kept for comparability).
- Venue fee: **1.25% per side** inside the simulator math (buy fee off
  input, sell fee off output), as Phase 7 verified.
- Network cost (Phase 7 model): **0.001505 SOL per entry attempt and
  0.001505 SOL per exit fill leg**, charged on top of simulator proceeds.
  A trade closed by a partial-2x leg plus a final leg pays the exit
  network cost twice; a single-leg close pays it once. UNMEASURED trades
  (no post-entry state) pay the entry network cost and return 0
  (net = −size − entry network). NOTE: Phase 5's published numbers did
  NOT charge network costs; Experiment 2 therefore ALSO reports both
  arms under the Phase-5-exact (no-network) treatment for a direct
  apples-to-apples comparison with the published verdict (§6).
- Exit: the Document 1 baseline stack exactly as Phase 5 implemented it
  (stop-loss −25%, sell half at 2×, 40% trailing stop on the remainder
  once armed, 3 h time exit at last recorded state), every exit valued
  by selling into the recorded curve state (`simulate_sell`); PumpSwap /
  reserve-less points valued at recorded spot less the fee rate (Phase 5
  documented approximation).
- UNMEASURED convention: a launch with no post-entry state inside the
  3 h window counts at **−100% of stake** (plus entry network cost) in
  headline metrics and is reported as its own rate ("unsellable rate"
  below = UNMEASURED share, per the task's definition).
- Entry delay: chain timing is unobservable in this data (Phase 5 §1).
  Reported quantities: the **nominal** 400 ms simulated landing delay
  (labelled nominal) and the median recorded delay to the first
  post-entry state (an observation-cadence quantity, labelled as such).
  No other delay number will be presented as measured.
- Slippage: modelled entry slippage = entry average price vs seed spot
  price − 1 (includes fee + own price impact, labelled as such), averaged
  over trades with an entry. No other slippage claim.

## 5. Metrics (every configuration × split, and every walk-forward window)

Total opportunities (population launches in scope), eligible (filter
pass count), decisions (= eligible; each eligible launch is one simulated
trade decision), trades (= eligible), closed trades, win rate (over
closed), avg win (SOL, closed winners), avg loss (SOL, closed losers),
expectancy per trade (SOL and % of stake, UNMEASURED at −100% in the
mean), profit factor (gross wins / gross losses incl. UNMEASURED losses,
Phase 5 convention), net SOL PnL, max drawdown (SOL and % of deployed,
Phase 5 gate convention), unsellable rate (UNMEASURED share), avg
slippage (§4), avg entry delay (§4, labelled), median holding time
(entry → resolution, closed trades), mean MFE %, mean MAE %,
mean time-to-peak (first time the path's maximum spot is reached,
closed trades with a path), exit-reason counts.
**Market regime: NO regime label exists in the recorded data** (verified
by code/schema search at pre-registration: no regime field in any table
or module). Regime performance will be reported as NOT AVAILABLE — no
regime will be invented or derived post hoc.

**Part 22 gates per configuration** (on the reported split):
n_closed ≥ 30; expectancy > 0 after costs; profit factor ≥ 1.20;
max drawdown ≤ 35% of deployed; unsellable (UNMEASURED) ≤ 10%.
Pass/fail reported per gate. **UNVALIDATED rule: any configuration /
split / window with n_closed < 30 is marked UNVALIDATED regardless of
other gates.**

## 6. Experiment 2 — headline rerun with corrected as-of deployer features

- Phase 5 published verdict (stored, leaky features): deployer filter
  (Exp A) PF **0.15**, expectancy **−11.43%** vs unfiltered (ALL) PF
  **0.33**, expectancy **−9.34%** (full population, seed bracket,
  no-network treatment) — the filter was WORSE.
- Trust determination (from DEPLOYER_INTELLIGENCE_AUDIT.md §3/§11 and
  the code): stored `feature_snapshots` reputation/classification/sample
  values were produced by `feature_engine.build_features` →
  `metrics_as_of`. Snapshots built BEFORE the Phase 6 fix went live
  (~2026-11-26 19:2x UTC; model_version `phase3-features-v1`, 77,471
  rows in this snapshot) used the leaky code (graduation from current
  status, NULL-time rows included, unfiltered suspicious count).
  Snapshots under `phase6-features-v1` (12,680 rows) postdate the fix
  but a launch's EARLIEST snapshot — the decision-time one — predates
  the fix for essentially the whole recorded population. **Decision:
  stored snapshot reputation values are NOT trusted for Experiment 2.**
- Corrected arm: for each launch, recompute the deployer features at
  decision time with the CURRENT (Phase 6-corrected) code:
  `intelligence.deployer_analyzer.metrics_as_of(session, creator_wallet,
  as_of = t0 + 200 ms)` on the DB copy (200 ms = the earliest snapshot's
  horizon, Phase 5's decision-time convention), yielding corrected
  reputation, sample size, and classification. The corrected deployer
  gate is Phase 5's Experiment A definition applied to the corrected
  values: classification != "repeatedly-suspicious" ∧ sample > 0 ∧
  reputation ≥ 40. The comparison arm is ALL (unfiltered) on identical
  splits — plus, for reference, Phase 5's Exp A definition applied to
  the STORED snapshot values (the leaky arm) recomputed on this larger
  snapshot, so leaky-vs-corrected is visible on the same population.
- Creator wallet per launch: `tokens.creator_wallet` (1,996 / 2,129
  tokens populated). Launches whose token has no creator wallet cannot
  be recomputed: the corrected gate treats them as sample = 0 (not
  eligible), and their count is reported.
- Report: full-population and test-split metrics for ALL, leaky-A, and
  corrected-A, under BOTH cost treatments (Phase-5-exact no-network for
  comparability with the published 0.15 / 0.33; Phase 7 with-network as
  the Phase 8 headline treatment). Verdict stated against the Phase 5
  numbers above.
- **Leak-proof self-test** (pre-registered procedure): take a scratch
  copy of the DB; pick sample launches (first 25 launches of repeat
  creators in the population, deterministic); compute corrected
  decision-time features; then insert hypothetical FUTURE events for
  those creators (a MIGRATION event timestamped after decision time for
  a prior token, and a new token launched after decision time); recompute;
  PASS iff every corrected feature (reputation, sample size,
  classification, graduation rate) is unchanged for every sampled
  launch. Outcome reported verbatim.

## 7. Experiment 3 — walk-forward

- Span ~46.7 h supports only coarse windows. Pre-registered design:
  **expanding-train walk-forward with 2 windows**: window 1 trains on
  the first 50% of launches (by time) and tests on the next 25%;
  window 2 trains on the first 75% and tests on the final 25% (the
  Phase 5 test quarter). No parameters are fitted in any window
  (thresholds are the live values), so "train" is reported for
  completeness and the per-window TEST metrics are the content.
  Configurations: FULL (1) and NO-FILTERS (5) at minimum; all five
  configurations will be reported per window if runtime permits (same
  code path, no extra selection). If realised window sizes differ from
  expectations, they are reported as realised. It is pre-acknowledged
  that 2 windows over <2 days **degenerates** relative to a true
  walk-forward programme; that limitation will be stated, not smoothed
  over.

## 8. Experiment 5 — STRICT variant (reputation ≥ 60, corrected)

- Definition: corrected deployer features (§6) with reputation ≥ 60 ∧
  sample > 0 ∧ classification != "repeatedly-suspicious" ∧ launch side
  strict (authority ok ∧ dev_buy_pct measured and ≤ 5.0) — the live
  strict variant's bar applied to corrected features.
- Phase 5 found 0 / 1,496 eligible under stored features; **n = 0 is
  the expected result** here too. Whatever the count, it is reported
  with the corrected reputation distribution (max / quantiles) as the
  reason; if n_closed < 30 the variant is UNVALIDATED.

## 9. F-13 guard

The probability placeholder (`scoring/probability_model.predict`) must
not create, size, or veto anything in this harness. Pre-registered
check: the new module imports nothing from `scoring.probability_model`,
and a source scan of the decision path (new module +
`first_block_experiment`) for probability imports is reported in
results. (Phase 4 already verified no strategy / runner imports it.)

## 10. Failure conditions and conduct rules

- A configuration FAILS Part 22 if any gate in §5 fails on the test
  split; UNVALIDATED (n_closed < 30) is reported separately from FAIL.
- Nothing may be tuned after seeing results: no threshold, window,
  component definition, or population change post-run. If a bug is
  discovered mid-run, it is fixed, documented in the summary, and ALL
  experiments are rerun from scratch on the same copy.
- Deliverables: `backtesting/phase8_experiments.py`,
  `backtesting/PHASE8_RESULTS.json`, unit tests in `tests/`
  (full suite run before finishing; baseline 302 passed), and a written
  summary to the coordinator. No runner restart, no GitHub push,
  no `.env` access.
