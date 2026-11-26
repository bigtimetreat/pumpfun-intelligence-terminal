# FIRST-BLOCK SNIPER RESEARCH — Phase 5

**Question (Document 1 Part 10, Phase 5 spec):** can the
`launch_sniper` hypothesis — decide ~0.9 s after launch from
slot-0-knowable facts — be evaluated scientifically on this system's
own recordings, and does any configuration of it survive honest
fills, full costs, and an untouched out-of-sample split?

**Short answer:** the sub-second part cannot be evaluated here at
all — this environment never sees a launch that fast, and the
report proves that with measured latencies rather than asserting
it. The filter part *can* be evaluated, over 1,496 recorded
launches, and every configuration loses money after costs, on the
full population and on the untouched test split. No configuration
clears the Part 22 gates. The one external result this phase was
asked to test — the dev-buy = 0 exception — does **not** replicate:
dev-buy-zero launches lose the *least* (−4.4% per trade) but they do
not profit (win rate 0.9%, profit factor 0.036, zero of 230 reaching
2× inside the exit window at recorded resolution).

Paper only. The live runner was not restarted, reconfigured, or
otherwise touched by this phase; all work ran against a copy of
`data/pumpfun.db` snapshotted 2026-11-26 18:54 UTC (1,588 tokens,
168,089 strategy decisions, 73,463 feature snapshots, 10,026 market
state snapshots). Harness: `backtesting/first_block_experiment.py`
(new, research-only; tests `tests/test_first_block_experiment.py`,
8 tests). Suite: 230 passed before → **238 passed after**, zero
regressions.

---

## 1. Launch time — the one definition, and what the clock really looks like

**Definition used everywhere in this phase:** launch time `t0` =
the provider receipt time of the token's CREATE event
(`token_events.observed_at`). `tokens.detected_at` is the same
instant (median difference 0.0 s, max 1.0 s, n = 1,497), so the
choice between them changes nothing. Decision time = `t0 +
horizon`. Simulated execution arrival = decision time + 400 ms
(one slot, nominal). Chain creation time, provider receipt time,
decision time, and execution arrival are kept separate throughout —
and the first finding is that they cannot be collapsed:

### 1.1 Measured information latency (chain creation → our receipt)

| Path | n | p50 | p90 / p95 | max | Notes |
|---|---|---|---|---|---|
| Tokens with backfilled `block_time` | 105 | **10.6 s** | p90 28.0 s | 81.3 s | `block_time` has **1-second granularity**; 8 of 105 lags are negative — granularity artefacts, i.e. sub-second chain timing is unverifiable even on this subset |
| Solana fallback events (only events carrying chain time) | 85 | **11.9 s** | p95 33.0 s | 81.3 s | log-notification + `getTransaction` path |
| PumpPortal events (93% of launches) | 1,205+ | **not measurable** | — | — | the create payload carries **no chain timestamp and no slot** (provider fact, Phase 3) — reported as unmeasurable, never estimated |

Only 17 of the 105 measurable tokens reached us in under 1 s, and
that count includes the negative-granularity artefacts. Nothing in
our recordings shows a launch arriving sub-second as a matter of
routine.

### 1.2 Measured decision latency (receipt → evaluation actually computed)

`strategy_decisions.decided_at` is stamped with the *nominal*
decision time (`t0 + horizon`), not the wall-clock time the
evaluation ran — the median recorded lag is −0.00 s at every
horizon, which is a labelling fact, not a speed measurement. The
wall-clock truth is in the feature snapshots' build timestamps
(earliest snapshot per mint, built for the first horizon):

* build delay after receipt: **p50 0.5 s, p90 1.6 s, max 261 s**.
* share of evaluations actually computed within each horizon of
  receipt: 200 ms → **27.1%**, 400 ms → 41.1%, 600 ms → 53.7%,
  900 ms → 70.1%, 1200 ms → 83.6%, 2000 ms → 92.2%, 3000 ms →
  95.6%.

### 1.3 Observability verdict, per horizon

| Horizon | vs chain creation | vs our receipt |
|---|---|---|
| 200 ms | **NOT OBSERVABLE** — median receipt lag alone is ~53× the horizon | met for 27% of evaluations |
| 400 ms | **NOT OBSERVABLE** (~27×) | met for 41% |
| 600 ms | **NOT OBSERVABLE** (~18×) | met for 54% |
| 900 ms | **NOT OBSERVABLE** (~12×) | met for 70% |
| 1200 ms | **NOT OBSERVABLE** (~9×) | met for 84% |
| 2000 ms | **NOT OBSERVABLE** (~5×) | met for 92% |
| 3000 ms | **NOT OBSERVABLE** (~3.5×) | met for 96% |

So the live system's horizon labels are, at best, *receipt-relative
and usually retrospective*: a "900 ms decision" in our records is a
decision *labelled* 900 ms whose inputs were typically computed
~0.5 s after we first saw the launch, which itself was typically
~11 s after the launch existed on-chain (where that is measurable
at all). Any claim of the Rikitan form — entry 0.9 s after chain
launch — is **not testable, positively or negatively, on data from
this environment**. What *is* testable is the filter question:
given the facts knowable at first sight of a launch, does selecting
on them beat not selecting? Sections 3–5 answer that.

A second observability limit governs everything downstream: the
first recorded post-entry market state arrives a **median ~150 s**
after entry (per-experiment medians 137–160 s), and per-mint state
cadence is ~5 snapshots in the window. Maximum favourable/adverse
excursions in this report are therefore measured at ~2.5-minute
resolution. Intra-interval spikes — including any that a genuinely
fast exit might have caught — are invisible to this dataset, in
both directions: they can neither rescue nor condemn a strategy
here.

---

## 2. Method

**Population.** 1,496 launches = tokens with a CREATE event **and**
an earliest feature snapshot (the runner's first sniper build,
constructed `as_of = t0 + 200 ms` from slot-0 facts). Funnel:
1,588 tokens tracked → 1,497 with CREATE events → 1,496 with a
snapshot. Chronological splits by `t0`: train 748 / validation 374
/ test 374. **No parameter was fitted on any split** — all
thresholds are the live variants' own — so results are reported
for the full population and for the untouched test quarter as the
out-of-sample check; the validation quarter has no consumer and is
not separately tabulated.

**Features.** Each launch is judged on its earliest feature
snapshot only: create-payload facts (dev buy, authorities when
present) and precomputed creator history as of the decision time.
No holder snapshot, transaction, or metric from after `t0` enters
any filter. (Deployer metrics are Phase 6's deepening target; this
phase uses what exists.)

**Entry.** Simulated with the project's own verified curve math
(`execution/bonding_curve_simulator.simulate_buy`): 1.25% fee off
the SOL input, constant product on the recorded launch (seed)
curve state, own price impact included, size **0.0472 SOL** (the
median live fill). Two landing brackets:

* **seed** — buy into the launch state (what the live executor
  effectively does; landing repricing is inert live because no
  intervening-trades feed exists — Phase 1);
* **first_observed** — buy into the first recorded post-entry state
  (median ~150 s later), charging everything the recorded market
  did in between against the entry. This is the pessimistic bound
  on landing slippage available in this data.

The nominal 400 ms execution delay does not differentiate the
brackets: no recorded state exists between `t0` and the first
post-entry snapshot, so any sub-interval landing price is
unobservable — stated, not modelled away.

**Exit.** The Document 1 baseline stack, evaluated at recorded
state points inside 3 h of entry: stop-loss at −25% of entry;
sell half at 2×; 40% trailing stop on the remainder once armed;
3 h time exit at the last recorded state. Every exit is valued by
**selling into the recorded curve state** (`simulate_sell`, fee off
the output) — never by treating a displayed mark as executable.
PumpSwap-venue and reserve-less points (77 + a handful of rows)
are valued at recorded spot less the fee rate (documented
approximation; venue-exact exit math is Phase 7's). A launch with
no post-entry state in the window is **UNMEASURED**: counted at
−100% of stake in headline metrics (the project's unsold = 0
convention) and also reported as its own rate. A DexScreener-mark
cross-check ("Lens 2") was attempted and **invalidated**: the
recorded `market_observations` prices are USD-denominated with no
SOL/USD rate stored alongside (the same unit mismatch
`backtesting/state_replay.py` was written to avoid), producing a
median implied return of +6,572% — a unit artefact, not alpha.
The state-snapshot lens is the only SOL-native one in this data.

**Costs.** 1.25% per side on the curve (buy fee off input, sell
fee off output) + own price impact on both sides. Reference point:
a round trip into a curve that never moves loses ≈ 2.8–3.0% —
that is the hurdle every number below had to clear before any
market movement at all.

---

## 3. The fifteen spec factors — what is actually knowable at the horizon

Measured on the earliest feature snapshot (n = 1,587 snapshot
mints; population 1,496 differs only by the CREATE-event join):

| # | Factor | Knowable at t0 + ≤3 s? | Evidence |
|---|---|---|---|
| 1 | Creator historical performance | **Yes, partially** | reputation / risk / graduation-rate / dump-probability present for 1,496 (94%); survival rate exists in `deployer_metrics` but is not surfaced into the decision features |
| 2 | Creator launch frequency | **Stored, not surfaced** | `deployer_metrics.launches_24h/7d` exist; absent from feature snapshots, so the sniper cannot use them |
| 3 | Creator early-selling history | **Proxy only** | `developer_dump_probability` (a model output); raw first-sell timing needs a trade stream — none exists (Phase 4: unbuildable) |
| 4 | Known creator-associated wallets | **No** | `wallet_relationships`: **0 rows** |
| 5 | Funding relationships | **No** | `funding_events`: **0 rows** |
| 6 | Initial creator buy | **Yes, when parsed** | measured for 1,136 / 1,496 population launches (75.9%): **zero 233, positive 903** (p50 1.74% of supply, p90 12.5%, max 100%); unmeasured for 360 |
| 7 | Initial bonding-curve reserves | **Yes** | seed state recorded for 1,478 / 1,496 (86% from create-payload reserves, 13% launch constants) |
| 8 | Initial transaction activity | **Create tx only** | no other first-block transaction is recorded by any feed we have |
| 9 | Outside buyer activity | **No** | `unique_buyers` is a constant 0 in every snapshot — a fabricated-looking zero (Phase 3 measured absence), treated here as no data |
| 10 | Mint authority | **Almost never at the horizon** | non-null in 22 / 1,587 snapshots (1.4%); `authority_snapshots` cover 1,345 mints but were taken later — using them at t0 would be look-ahead |
| 11 | Freeze authority | **Almost never** | same 22 / 1,587 |
| 12 | Token program risks | **No** | `is_mayhem_mode` / `quote_mint` never appear in recorded features — the live mayhem gate reads a key the pipeline does not write |
| 13 | Metadata fingerprints | **Raw only** | name / symbol / URI stored on `tokens`; no fingerprint feature is built |
| 14 | Initial liquidity & price impact | **Yes, computable** | from the seed state (this phase computes it: 0.0472 SOL into the launch curve moves the average price ≈ +0.16% over spot before fees) |
| 15 | Data completeness | **Yes — this table** | per-launch null census is exactly what the rows above are |

Two structural facts fall out of the census. First, the reputation
score the deployer gate relies on is **nearly constant at decision
time**: p50 49.0, p90 49.2, max **58.9** across 1,496 launches —
Bayesian shrinkage toward 50 means a 1-launch creator scores ~49
and even the best-recorded creator at their next launch's first
snapshot scores under 59. Second, **zero of 1,496 launches** met
the strict variant's reputation ≥ 60 at decision time (Phase 4
found 8 metric rows ≥ 60 in `deployer_metrics` overall, but none
coincide with a launch's earliest snapshot) — strict is not merely
rare in this population, it is empty, which the live record
confirms independently: **all 104 live fills are the balanced
variant; strict and dev_buy_zero filled nothing** (BUY decisions
they recorded never won the shared 5-slot executor cap).

---

## 4. Experiments A–D — design

The live `balanced` variant decomposes exactly into a deployer
side and a launch side, which gives the spec's experiments without
inventing new thresholds:

* **A — deployer profile only:** creator not classified
  repeatedly-suspicious ∧ sample > 0 ∧ reputation ≥ 40.
* **B — launch transaction only:** authorities not flagged (when
  known) ∧ dev buy ≤ 10% of supply. Run twice: *strict*, where an
  unmeasured dev buy fails (research reading), and *live
  semantics*, where it passes (the code as written).
  `creator_initial_allocation` — the other launch-side field — is
  null in 1,587 / 1,587 snapshots, so that condition is unevaluable
  in this data and is reported, not simulated.
* **C — A ∧ B** (= the balanced variant, both readings).
* **D — C + available first-block activity:** the only extra data
  that exists at the horizon for any launch is an authority reading
  (1.4% of launches) — bundle observations total 5 rows in the
  whole database and no other-buyer transaction is recorded at
  all. D therefore collapses to C with the authority gate applied
  where known; its distinct content is the *measurement* that the
  first-block-activity layer is empty in this environment
  (factors 8–9 above). Reporting D as a separate performance row
  would be reporting C twice, so D's result is stated here rather
  than tabulated: **D ≡ C on 983 launches; the additional layer
  changed zero decisions.**

Reference cohorts: **ALL** (buy every launch), the live **STRICT**
variant, and the three dev-buy cohorts of §6.

## 5. Results

Seed entry bracket, full population (test split in the last two
columns). Expectancy is per trade at 0.0472 SOL; PF = profit
factor with UNMEASURED counted at −100%; win rate is over closed
(exit-evaluable) trades.

| Experiment | n | closed | unmeas. | win % | expectancy | PF | total SOL | rug % | MFE % | MAE % | test n | test exp. | test PF |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| ALL (no filter) | 1,496 | 1,438 | 3.9% | 3.1 | **−9.34%** | 0.33 | −6.60 | 3.6 | +4.2 | −9.9 | 374 | −13.91% | 0.04 |
| A deployer only | 1,453 | 1,397 | 3.9% | 3.1 | **−11.43%** | 0.15 | −7.84 | 3.2 | +1.3 | −9.5 | 355 | −12.81% | 0.04 |
| B launch only (strict) | 1,019 | 994 | 2.5% | 3.3 | **−8.56%** | 0.43 | −4.12 | 4.9 | +5.7 | −12.4 | 320 | −12.06% | 0.05 |
| B launch only (live sem.) | 1,379 | 1,334 | 3.3% | 2.7 | **−8.70%** | 0.36 | −5.66 | 3.8 | +4.1 | −9.9 | 320 | −12.06% | 0.05 |
| C combined (strict) | 983 | 960 | 2.3% | 3.3 | **−11.58%** | 0.19 | −5.37 | 4.4 | +1.6 | −11.8 | 301 | −10.64% | 0.06 |
| C combined (live sem.) | 1,337 | 1,294 | 3.2% | 2.7 | **−10.94%** | 0.16 | −6.91 | 3.4 | +1.1 | −9.5 | 301 | −10.64% | 0.06 |
| STRICT variant | **0** | 0 | — | — | — | — | 0 | — | — | — | 0 | — | — |

First-observed (pessimistic landing) bracket, full population:
ALL −8.94% / PF 0.34; A −11.02% / 0.16; B strict −7.94% / 0.45;
C strict −10.93% / 0.20; DBZ −4.42% / 0.04 (§6). Charging the
entire first-interval market move against the entry changes no
conclusion — because for ~68% of tokens the recorded state never
moves from launch at all, the two brackets usually price the same
curve. That identity is a property of our recordings, not evidence
that real landings are free.

**Per-horizon results.** The grid was run at all seven horizons;
the rows are numerically identical at every horizon, and the
report does not pretend otherwise. The features are slot-0 facts
(identical at 200 ms and 3,000 ms by construction), the entry
state is the same seed curve, and no recorded market state exists
inside the first seconds to differentiate an exit. The horizon
dimension's real content is §1: observability and labelling, not
performance. Any future dataset with genuine intra-second states
can re-run the same harness per horizon — the code takes the
horizon as a parameter of the *decision record*, and this phase's
finding is that nothing else in our data varies with it.

**Exit composition (ALL, seed):** of 1,438 closed trades — 3 h
time exit 1,273 (88.5%), stop-loss 153 (10.6%), reached 2× and
partially exited 8, trailing stop 4. The take-profit leg of the
baseline stack fired on **0.8%** of trades. MFE bands across 1,438
path tokens: recorded spot ever reached 1.05× entry for **4.3%**,
1.5× for 1.7%, 2× for 0.8%. At our observation resolution, the
upside the exit stack is designed to harvest is mostly absent —
whether it is absent in the market or only in our recordings is
one of the things §8 separates.

**Part 22 gates.** Every experiment with n ≥ 30 fails the same
two gates on the full population *and* on the test split —
**expectancy > 0** and **profit factor ≥ 1.20** — while passing
the sample-size, drawdown (9–12% of deployed), and unmeasured
(≤ 3.9%) gates. **No configuration is VALIDATED; none is close.**
The best profit factor anywhere in the grid is 0.45 (B,
first-observed bracket) against a 1.20 requirement.

**Reading of A vs B vs C.** The deployer side is the problem in
this data: A alone is *worse* than buying everything (−11.4% vs
−9.3%), and adding it to B (→ C) makes B worse (−8.6% → −11.6%).
The mechanism is visible in the MFE column: the deployer gate
keeps tokens whose recorded paths barely rise (mean MFE +1.3%
vs +4.2% unfiltered). With reputation compressed to ≈49 for
almost every creator (§3), the "profile" carries almost no
information, and what little selection it does performs negatively
here. That is a statement about *this* deployer data — shallow,
shrunk, missing its frequency/survival fields at decision time —
which is exactly Phase 6's remit. It is not evidence that deployer
profiling cannot work with real features.

## 6. The dev-buy = 0 cohort — the external exception, tested

The DexSnipe study's one profitable early-buyer cohort was
launches where the creator buys nothing (knowable at slot 0).
Our recordings can test it cleanly, because dev buy is a
create-payload fact:

| Cohort | n | closed | win % | expectancy | PF | rug % | MFE % | MAE % | test exp. |
|---|---|---|---|---|---|---|---|---|---|
| **Dev buy = 0 (measured)** | 233 | 230 | 0.9 | **−4.44%** | 0.036 | 0.0 | −1.2 | −2.1 | −7.17% (n 78) |
| Dev buy = 0 ∧ deployer gate | 233 | 230 | 0.9 | −4.44% | 0.036 | 0.0 | −1.2 | −2.1 | −7.17% |
| Dev buy > 0 (measured) | 903 | 868 | 4.6 | **−10.71%** | 0.41 | 5.8 | +7.4 | −14.8 | −15.69% |
| Dev buy unknown | 360 | 340 | 0.9 | **−9.08%** | 0.029 | 0.6 | −0.5 | −2.7 | n = 0 in test |
| Live `dev_buy_zero` admission (= 0 or unknown) | 593 | 570 | 0.9 | **−7.26%** | 0.031 | 0.3 | −0.8 | −2.5 | −7.17% |

Findings:

1. **The exception does not replicate as a profit result.** The
   measured-zero cohort is the *least bad* group in the study —
   it loses roughly the round-trip cost and little more — but its
   win rate is 0.9% (2 of 230), its profit factor is 0.036, and
   **none of its 230 closed trades ever reached 2×** inside the
   window at recorded resolution (227 time exits, 3 stop-losses).
   Mean MFE is *negative* (−1.2%): the typical dev-buy-zero
   token's recorded state never trades above the entry price at
   all. In our recordings these are inert launches, not
   mispriced ones.
2. **The live variant does not trade the studied cohort.** The
   live `dev_buy_zero` variant admits unmeasured dev buy as zero;
   that admission rule (n = 593) performs materially worse
   (−7.26%) than the measured-zero cohort it is named for
   (−4.44%), because the unknown group it absorbs loses −9.08%.
   Any future use of this signal must require a *measured* zero.
   (Separately, the variant filled zero live positions anyway —
   §3.)
3. **Dev-buy-positive is the volatility cohort, in both
   directions:** the only group with real upside (MFE +7.4%,
   win 4.6%, PF 0.41 — still deeply unprofitable) and the worst
   collapses (MAE −14.8%, rug 5.8%). A creator buying in is, in
   this data, a variance marker, not a quality marker.
4. The unknown cohort is an early-period artefact (all 360 fall
   in the train/validation window; the test quarter has none) —
   dev-buy parsing coverage improved over the recording period,
   so cohort comparisons across time must not read it as a
   market segment.

Why might the external result differ? The DexSnipe cohort was
measured with per-transaction data at slot resolution and exits
inside 30 minutes; ours is measured at ~150-second state
resolution over a 3 h baseline exit, on a different (later,
smaller) launch population, through a proxied free feed. The
honest statement is the one in §8: in *this* system's recordings,
under *this* exit discipline, the exception is not present. A
faster, finer dataset could revisit it; this one cannot confirm
it, and what it does show points the other way.

## 7. The live record, reconciled

The counterfactual results are consistent with what the live
system actually did — which is the strongest available check that
the harness is measuring the same reality:

* Live: **104 fills, all balanced variant; 99 closed, 0 wins,
  net −0.4417 SOL** (mean ≈ −9.5% of the ~0.047 SOL stake per
  closed trade — the ad-hoc per-trade sizes vary, so read this as
  approximate). Counterfactual balanced (C, live semantics):
  expectancy −10.94%, win 2.7%. Same picture, independent method.
* Live entry prices take only **42 distinct values across 104
  trades** — the launch-constant repetition Phase 1 flagged. The
  counterfactual entries show why: at first sight, the curve is
  the launch curve for nearly every token.
* The Astragen bar (every T+60 s confirmation cohort lost at
  *zero* costs) is met and passed in the wrong direction: our
  slot-0 cohorts lose at *full* costs, at every horizon label,
  in- and out-of-sample.

## 8. Proven / suggested / cannot be measured here

**Proven on this system's recorded data**

1. No slot-0 filter configuration — deployer, launch, combined,
   strict, dev-buy-zero — has positive expectancy after costs,
   in the full population or the untouched test split. None
   clears Part 22; all fail on expectancy and profit factor.
2. Chain-relative sub-second decisions (200–3000 ms) are not
   observable from this environment: median receipt latency
   ~11 s where measurable, no chain time at all on the primary
   feed, 1-second block-time granularity where it exists.
3. The deployer gate as currently featurised subtracts value
   (A < ALL, C < B), and its core input (reputation) is
   near-constant ≈49 at decision time.
4. The strict variant is empty on this population (0 / 1,496 at
   decision time) and filled nothing live; the live dev_buy_zero
   variant's admission rule does not select the cohort it is
   named for.
5. Dev-buy-zero launches lose least but do not profit under the
   baseline exit stack at recorded resolution (0 / 230 reaching
   2×, win 0.9%).

**Suggested, not proven**

1. Launch-transaction facts are the least-bad filter family
   (B > ALL > C), consistent with dev-buy size carrying the
   only real per-launch signal we record — but B is still
   −8.6%, so this is a direction for data work, not an edge.
2. True intra-interval upside is bounded below by our MFE
   measurements, not equal to them: with a ~150 s median first
   post-entry state, fast spikes and fast rugs inside the
   intervals are both undercounted. Finer data could move
   §5–§6 numbers; nothing in the current data says it would
   flip their sign, and the live record (0 / 99 wins) argues
   it would not.
3. Deployer profiling might behave differently with the
   features Phase 6 is charged with building (frequency,
   survival, wallet/funding links — all currently absent at
   decision time). Experiment A condemns the current inputs,
   not the idea.

**Cannot be measured in this environment**

1. Anything genuinely sub-second relative to the chain —
   including the Rikitan claim itself, in either direction.
2. First-block activity by other buyers, launch bundles
   (5 observations total), and dev first-sell timing — no
   trade stream exists on the free feeds (Phase 3 ceiling).
3. Wallet-cluster and funding-relationship effects (0 rows).
4. Exit values from DexScreener marks in SOL terms (USD unit
   mismatch, no recorded SOL/USD series) — Lens 2 invalidated,
   §2.
5. The effect of execution delay inside the first interval —
   the seed vs first-observed brackets bound it, and the bound
   is wide only where the recorded state moved, which for ~68%
   of tokens it never did.

## 9. What this phase changed, and what it deliberately did not

* **Added (research-only):** `backtesting/first_block_experiment.py`
  + `tests/test_first_block_experiment.py` (8 tests). The harness
  reads a database path and writes nothing; it is not imported by
  the runner and cannot affect live behaviour.
* **Not changed:** the live sniper, its variants, thresholds, the
  executor, and every other production module. No confirmed bug
  in the live path was found by this phase that would justify
  touching it under the phase rules — the strict-variant emptiness
  and the dev_buy_zero admission semantics are *documented
  findings* (§3, §6) whose fixes are design decisions for
  Phases 6–8, not silent edits.
* **Environment note:** the first baseline suite run in this
  phase failed 18 + 92 with "database or disk is full" — caused
  by this phase's own research copy filling the 512 MB `/tmp`
  tmpfs (pytest's tmp dirs live there). The copy was moved to
  workspace disk and the suite re-ran clean: **230 passed
  baseline, 238 passed final**. No code was implicated.
* Full machine-readable results:
  `~/workspace/pumpfun-phases/phase5-work/results.json`
  (harness run over the 2026-11-26 18:54 UTC snapshot copy).

**Bottom line for the owner:** the 0.9-second sniper, as a claim
about *this* machine and *these* feeds, fails on observability
before it can fail on strategy — we typically learn of a launch
~11 seconds after it exists and can first re-price it ~150
seconds after that. Judged purely as a *filter* at first sight,
with honest fills and full costs, every variant loses, the
deployer layer currently makes it worse, and the one externally
documented exception (dev buy = 0) loses least without profiting.
The strategy question worth Phase 6–8's time is not how to decide
faster inside the first second; it is whether richer
point-in-time data — real deployer histories, a real trade
stream — changes the sign of the least-bad cohort (B). On today's
data, nothing here is within reach of the Part 22 bar.
