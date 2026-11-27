# STRATEGY SEARCH — PRE-REGISTRATION (written BEFORE any search experiment is run)

**Timestamp (UTC):** 2026-11-26 23:26 UTC (pre-registration written after the
DB copy was taken and inspected for row counts / feature census ONLY; no
entry filter, exit rule, or outcome simulation for this search had been run
at the time of writing).
**Worker:** Coordinator, Exhaustive Strategy Search. PAPER-ONLY research.
**Owner's order:** backtest unlimited strategies with the data we have until
a way to make money is found. **Coordinator's constraint (stated to the
owner in advance):** an unbounded search over one dataset manufactures fake
winners by chance (Phase 7: quick-exit +8.66% / PF 1.585 on validation,
negative on the untouched test split). This protocol is therefore the
largest search the data supports *with* a holdout the search never sees
during selection. A green number that has not survived the holdout is not
reported as a finding.

## 1. Data source and snapshot

- Source: read-only online backup (Python `sqlite3` backup API) of the live
  `data/pumpfun.db`, taken **2026-11-26 23:22 UTC**.
- Copy path: `~/workspace/pumpfun-phases/search-work/search_copy.db`
  (workspace disk, NOT /tmp — /tmp is a 512 MB tmpfs and the DB is 548 MB).
- The live DB / live runner are NEVER written to by this search. No
  restarts, no live config changes. The runner stays live and untouched.
- Recorded period: CREATE events **2026-11-24 21:17:50 UTC →
  2026-11-26 23:22:11 UTC** (~50.1 hours).

## 2. Data inventory (census, counts only — measured at pre-registration)

| Source | Content | Coverage |
|---|---|---|
| Population | tokens with CREATE event AND earliest feature snapshot (`first_block_experiment.load_launches` definition) | **3,677 launches** |
| `market_state_snapshots` | price paths (venue curve 19,692 rows / pumpswap 107) | median 4 snapshots/mint, p90 8; Phase 7 measured median observation gap ~301 s, median first post-entry state ~297 s on its population — **all snapshot-resolution families inherit this cadence** |
| Earliest feature snapshots | slot-0 facts | dev_buy_pct measured 86.8% (65.7% positive, ~21% measured zero); creator_classification / stored reputation / sample / risk / dump_probability 100%; authorities 1.3%; `unique_buyers` non-zero in **0**; bundle fields (`creator_initial_allocation`, `bundle_concentration`, …), `holder_count`, `top10_concentration_pct`, `fresh_wallet_percentage`, `buy_sell_imbalance`, `liquidity_locked_pct`, `liquidity_burned_pct`, `market_cap`, `price_change` are **NULL in 100% of earliest snapshots** — not decision-time features in this data |
| Corrected as-of creator features | recomputed per launch via Phase 6 `metrics_as_of(as_of = t0 + 200 ms)` | reputation, risk, sample_size, classification, graduation_rate, survival_rate, failed_fraction, launches_24h, launches_7d, avg/median performance, dump_probability, suspicious_launches — available for every launch whose token has a creator wallet |
| `token_events` | CREATE 3,733 / MIGRATION 276 — **zero buy/sell events exist** | per-trade families remain DATA UNAVAILABLE (Phase 7 model E disposition stands) |
| MIGRATION / graduation | 275 mints with MIGRATION event; 260 with ≥2 states after migration time; 29 with ≥1 pumpswap-venue state | graduation-entry family is testable at snapshot resolution (see Family B) |
| `curve_state_updates` | second-level curve states, pipeline cutover **2026-11-26 22:57:49 UTC → 23:22:01 UTC (~24 min)**, 1,597 rows / 185 mints; ≥10 updates: 40 mints; ≥30: 2 mints | Family E only — exploratory, biased registration population (open positions / registered mints), **no holdout possible** |
| Mayhem flag | the string `mayhem` appears in **0** feature_snapshots; no tokens-table column | mayhem-conditioned backtest family: **DATA UNAVAILABLE** for the recorded population |
| Paper record | 110 CLOSED / 10 OPEN live paper trades | context only; not a backtest input |

## 3. Splits and the holdout protocol

Chronological by launch receipt time t0 over the 3,677-launch population:

- **SCREEN** = first 40% (≈1,470 launches)
- **VALIDATE** = next 30% (≈1,103 launches)
- **HOLDOUT** = last 30% (≈1,104 launches) — **touched exactly once**, at
  the end, to evaluate only the frozen shortlist. Nothing that has seen
  the holdout is retuned or re-presented.

**Shortlist rule (frozen here):** a configuration is shortlisted iff, at
the standard 0.0472 SOL ticket, it has n_closed ≥ 30 on BOTH screen and
validate, expectancy > 0 on BOTH, and clears all Part 22 gates on
VALIDATE. Shortlist is ranked by validate expectancy and capped at 10.
If fewer than 3 configurations qualify, near-misses are added — positive
expectancy on both segments with n_closed ≥ 30 on both, ranked by
validate expectancy — up to a total shortlist of 5, each labelled
NEAR-MISS. Family C's entry selection uses the analogous rule within
families (§6). Family D (sizing) runs on screen+validate only and can
never create a finding.

**Verdict gates (Part 22, unchanged), evaluated ON THE HOLDOUT for any
claimed finding:** n_closed ≥ 30 · expectancy > 0 after costs · profit
factor ≥ 1.20 · max drawdown ≤ 35% of deployed · unsellable rate ≤ 10%.
A configuration clearing every gate on the holdout is a **FINDING**
(reported as a PROPOSAL — never deployed by this search). Anything else
is not a finding, regardless of screen/validate numbers. Configurations
with n_closed < 30 on the segment being reported are **UNVALIDATED** on
that segment. The unsellable rate for gate purposes = (unmeasured trades
+ closed trades with any dust-valued exit leg) / entries; the Phase-8
unmeasured-only share is also reported.

## 4. Execution and cost model (Phase 7, unchanged)

- Entry/exit priced with the project's own simulators
  (`execution/bonding_curve_simulator`, `execution/pumpswap_simulator`):
  curve fee **1.25% per side** inside the math; exits valued by selling
  into the recorded state — never at a displayed mark.
- Network cost **0.001505 SOL** per entry attempt and per exit fill leg
  (`execution/transaction_costs.network_costs()`).
- Standard ticket **0.0472 SOL** (except Family D sizing study).
- UNMEASURED (no post-entry state in the exit window) = **−100%** of
  stake in headline metrics, reported as its own rate. A sell leg
  simulating to ≤ 1e-6 SOL is unsellable: valued at 0.
- Exit window: **3 h from entry** for every family (baseline convention).
- Exits evaluated **only at recorded observation times; no
  interpolation.** Every family's stated resolution is the resolution
  of its data source (§2).

## 5. Leakage rules

- Decision-time features ONLY: stored slot-0 create-payload facts from
  the earliest feature snapshot, and creator-history features ONLY from
  the corrected as-of recomputation (`metrics_as_of`, Phase 6 machinery
  — the same path Phase 8 leak-self-tested; the self-test is re-run on
  this copy before results are trusted).
- Stored snapshot creator-history values (reputation, graduation rate,
  survival rate, launches) are used ONLY in the explicitly-labelled
  "stored (leaky-era) reference" ladder of §6 — never mixed into
  corrected-feature configurations.
- Path-based entry rules decide at observation i using observations
  ≤ i and enter at observation i's state. No future state enters any
  entry or filter decision. Exit paths are outcome data.
- The F-13 probability placeholder (`scoring/probability_model`) is
  never imported by the search harness (checked by source scan).
- Features proven absent (§2) stay absent. No proxies unless named as
  their own variable: the one named proxy is *snapshot-resolution path
  shape* for Family B (it is the recorded path itself, not a stand-in
  for a trade stream).

## 6. Search space (all configurations enumerated here, before running)

### Family A — entry selection at launch (seed-state entry, baseline exit stack)

Baseline exit stack = Document 1 stack as implemented by
`phase8_experiments.simulate_trade_ext` (SL −25%, sell half at 2×,
40% trailing on remainder, 3 h time exit, Phase 7 costs).

- **Reference:** ALL (no filter); FULL-stored (Phase 8 config 1);
  FULL-corrected (Phase 8 Experiment-2 arm).
- **Dev-buy singles:** measured zero; (0,2]%; (2,5]%; (5,10]%; measured
  positive; >10%; ≤10% live semantics (unmeasured passes); measured-any;
  dev_buy_sol ≥ 1 SOL; dev_buy_sol in (0, 0.5).
- **Creator singles (corrected as-of):** sample ≥ 2 / 3 / 5 / 10;
  sample == 1 (first recorded launch); graduation_rate ≥ 0.10 (sample
  ≥ 3); graduation_rate ≥ 0.25 (sample ≥ 3); graduation_rate > 0
  (sample ≥ 2); survival_rate ≥ 0.9 (sample ≥ 3); survival_rate == 1.0
  (sample ≥ 3); avg_performance > 0 (sample ≥ 2); dump_probability
  ≤ 0.3; dump_probability ≤ 0.5 (sample ≥ 2); risk_score ≤ 40;
  launches_24h ≤ 1; launches_24h ≥ 4; classification !=
  repeatedly-suspicious.
- **Reputation ladder — the owner's specific complaint, tested in
  full:** rungs T ∈ {0, 30, 35, 40, 45, 50, 55, 60, 65, 70}, rung =
  (sample ≥ 1 ∧ classification != repeatedly-suspicious ∧ reputation
  ≥ T), run on **corrected** features and, as a labelled reference, on
  **stored** features. The ladder's verdict comes from screen+validate;
  any rung meeting the shortlist rule enters the shortlist and receives
  the single holdout evaluation that settles it.
- **Seed/launch singles:** seed_source = create-payload reserves;
  seed_source = launch constants; authority known-and-not-flagged
  (expected tiny n); t0 UTC hour blocks [0,6) / [6,12) / [12,18) /
  [18,24).
- **Pairs (fixed list):** dev==0 ∧ rep≥40; dev==0 ∧ sample≥2;
  dev==0 ∧ grad>0; dev∈(0,10] ∧ rep≥40; dev>0 ∧ rep≥50;
  dev>0 ∧ avg_perf>0 (sample≥2); dev>0 ∧ survival≥0.9 (sample≥3);
  rep≥40 ∧ grad≥0.25 (sample≥3); rep≥50 ∧ sample≥5;
  launches_24h≤1 ∧ dev>0; launches_24h≤1 ∧ rep≥40. (rep/grad/survival/
  sample/dump/risk/launches = corrected as-of; dev = stored slot-0.)

### Family B — path-based entries (recorded snapshot paths, baseline exit)

Entry at a recorded state; exit window 3 h from entry; points after
the entry point are the exit path. "No signal / no state" = no trade
(counted and reported, never silently dropped).

- **Delayed entry:** first state at/after t0 + d, d ∈ {30, 60, 120,
  300, 600, 900, 1800} s. (At ~300 s median cadence these are
  resolution-bound; stated, not smoothed.)
- **Dip-buying:** first state within Y min of t0 whose spot ≤ running
  peak spot × (1 − X), peak tracked from the seed spot over states
  ≤ signal state; X ∈ {10, 20, 30, 40, 50}%, Y ∈ {15, 30, 60, 120}.
- **Momentum:** first state i within Y min with spot_i ≥ seed spot ×
  (1 + X) and each of the last Z states (including i) ≥ that level;
  X ∈ {5, 10, 20, 50}%, Z ∈ {1, 2, 3}, Y ∈ {60, 180}.
- **Mean reversion:** first state i within Y min such that drawdown
  from running peak ≥ X% occurred at some state ≤ i and spot_i ≥
  spot_{i−1} (stabilisation); X ∈ {20, 30, 40}%, Y ∈ {60, 120}.
- **Graduation:** (a) first state at/after the mint's MIGRATION event
  time (mints with an event and a later state); (b) first
  pumpswap-venue state. Coverage per §2; if a segment yields
  n_closed < 30 the family is UNVALIDATED there, not skipped.

### Family C — entry × exit crossing

Entries: top-5 Family A configurations and top-5 Family B
configurations by min(screen, validate) expectancy among those with
n_closed ≥ 30 on both segments (ties → higher validate PF), PLUS the
dev-buy-positive cohort (mandatory — Phase 5's only real-upside
cohort) and ALL as reference entries. Exits (14): baseline stack;
A: TP+10% no-SL; TP+25%/SL−40%; TP+50%/SL−25%; TP+100%/SL−25%;
B: trailing 25% armed at 2×; trailing 40% from entry; C: 30-min time
exit; 1-h time exit; D: liquidity −30% from peak; liquidity −50% from
entry; F-combined (Phase 7 validation-selected shape: SL−40% /
TP+25% / trail 25% / 30-min cap); QUICK (TP+10%, else first state
≥ 30 min, else end-of-data); QUICK+SL (same with SL −25%).
(Baseline-exit cells duplicate the Family A/B screening runs and are
counted once in the configuration total.)

### Family D — sizing sensitivity (shortlist only, screen+validate only)

Tickets {0.02, 0.10, 0.25, 0.50} SOL on each shortlisted
configuration, plus the fixed-cost arithmetic (network share of
ticket per round trip). Reported as sensitivity, never as findings.

### Family E — post-cutover second-resolution sub-study (EXPLORATORY)

Population: mints with ≥ 10 `curve_state_updates` (40 mints, ~24 min
span). Reconstruct spot from virtual reserves; entries at first
update; exits: baseline-stack shape and QUICK shape evaluated at
update resolution, end-of-data liquidation. **No holdout exists for
this family; it can produce no FINDING** — results are reported as
exploratory with the population bias stated. If realised n_closed
< 30 (expected), the family is UNVALIDATED.

### Explicitly out of scope (DATA UNAVAILABLE, not faked)

Per-trade-stream families (unique-buyer momentum, wallet following,
creator/insider selling exits — zero trade events recorded);
lock/burn-conditioned entries (fields NULL in 100% of decision-time
snapshots); bundle-conditioned entries (allocation NULL in 100%);
mayhem-conditioned entries (flag absent from the recorded
population); sub-second/first-block timing claims (Phase 5
observability verdict stands).

## 7. Metrics and reporting

Per configuration × segment: entries, closed, win rate, avg win, avg
loss, expectancy (SOL and % of stake), profit factor, net SOL, max
drawdown (% of deployed), unsellable rate (gate definition §3, plus
unmeasured-only share), median holding time, mean MFE/MAE, exit-reason
counts. The report carries the FULL table — every configuration tried,
failures included — and the total configuration count, so the
multiple-comparison scale is explicit.

## 8. Conduct rules

- Nothing is tuned after seeing results: no grid, threshold, window,
  or population change post-run. If a bug is found mid-run, it is
  fixed, documented, and ALL affected runs are redone from scratch
  on the same copy.
- The harness cross-checks its baseline cell (ALL × baseline exit,
  full population) against `phase8_experiments.simulate_trade_ext`
  trade-for-trade before any search output is trusted; a unit test
  pins the equivalence.
- The shortlist is frozen in a file (with timestamp) BEFORE the
  holdout is evaluated. The holdout evaluation runs exactly once.
- Deliverables: `backtesting/strategy_search.py`,
  `backtesting/SEARCH_RESULTS.json`, unit tests in `tests/`,
  `STRATEGY_SEARCH_RESULTS.md` in the project root. No runner
  restart, no GitHub push, no `.env` access.


## 9. AMENDMENT — 2026-11-26 ~23:45 UTC, after screening v1, BEFORE any rerun

**What happened.** Screening v1 completed (127 Family A/B
configurations). Its Family A reference cells were consistent with
Phases 5–8 (ALL −13.8% screen / −13.2% validate), but every dip-entry
configuration showed expectancy of +290% to +1,276% with profit
factors of 8–43, monotonically increasing in dip depth, and
delay_120s showed +15–23%. Numbers of that shape, in a population
where ~94% of paths never trade above entry, are an artefact
signature, not an edge. Per §8 the run was stopped and investigated
before any crossing, shortlist, or holdout evaluation. **The holdout
has NOT been touched. Screening v1 is INVALID and is preserved as
`screening_v1_invalid.json` for transparency; nothing from it is
reported as a result.**

**Root cause (measured, not conjectured).** `market_state_snapshots`
mixes two mutually inconsistent reserve bases inside single mints'
paths. Example (mint x5SM7L…, ids 1836–2003): true states
(virtual_sol 30.10, virtual_tokens 1.0695e9, spot 2.814e-08)
alternate with a state (1.82, 1.7656e10, spot 1.033e-10) whose price
is ~272× lower, after which the series returns to the exact launch
state. This is the F-64 garbage-state family the pipeline phase
found in live curve accounts, present here in the historical
snapshot reconstruction path. Entering at a foreign-basis state and
exiting back into the token's own basis manufactures ~272×
"recoveries" out of thin air. Seed/first-observation entries
(Phases 5/7/8, Family A here) could only be *hurt* by such states on
the exit side; point-entry families are the first to *enter* on
them, which is why the artefact surfaces now.

**The fix (outcome-independent).** Protocol invariant:
`virtual_tokens − real_tokens_remaining` is a per-token constant
fixed at creation. Census over this copy: 15,810 curve path rows,
all testable; the deviation from each token's seed offset is
**bimodal — exactly 0.0 at p50/p90, ~175% of seed virtual_tokens at
p99**; **636 rows (4.0%) across 369 mints violate** a 1%-of-seed-vtok
tolerance, with spot ratios vs seed from 0.0005× to 3,504× (both
directions — momentum entries were poisoned too). Rule: a curve
point violating its token's invariant by > 1% of seed
virtual_tokens is **not an observation of that curve** and is
dropped at load (`strategy_search._basis_consistent`); untestable
points (pumpswap/spot rows) are kept. Family E anchors the same
invariant on each mint's median offset (no create-payload anchor
exists there). The rule is derived from the protocol and the
deviation distribution — not from which configurations won or lost
— and it applies to entries AND exits in every family.

**Consequences.** (i) All stages rerun from scratch on the filtered
loader; the rerun's numbers are the results of record. (ii) Family
A reference cells will shift slightly vs Phase 8 (their exit paths
lose foreign-basis points); the shift and its direction are reported.
Phase 5/7/8's negative verdicts are not disturbed: their entries
were seed/first-observation, the artefact's direction there was
conservative, and the live record (110 closed / 0 wins, reconciled)
corroborates them independently. (iii) A unit test pins the filter
against the documented example mint.


## 10. AMENDMENT 2 — 2026-11-26 ~23:55 UTC, after screening v2, BEFORE the full rerun

**What happened.** Screening v2 (basis filter on) killed the dip
fantasy in the validate segment (every dip configuration negative
there) and flipped delay_120s from +15.3% to −24.0%, confirming it
too was artefact-driven. But the dip family's SCREEN segment still
showed absurd expectancy (+428% to +3,934%). Trade-level audit
traced all of it to ONE trade on ONE mint
(DYfRZ3PNEioppxYkYMWRHYuMuEaTYZq8wLbZr7rYpump, +9.366 SOL): a
post-migration PumpSwap series 2.851e-08 → **2.014e-11** → 2.851e-08
→ 2.851e-08 → 2.851e-08. The middle point is 1,416× below both
neighbours, which agree with each other (and with the token's curve
seed spot) exactly. A real AMM price does not fall 99.93% for one
observation and return to the bit-identical prior value; this is an
isolated bad tick (foreign/wrong-pool observation), the spot-valued
sibling of the §9 basis artefact. It is untestable by the reserve
invariant because PumpSwap/spot rows carry no curve offset.

**The fix (outcome-independent, symmetric).** Isolated-tick rule:
drop a spot-bearing point when both chronological neighbours agree
with each other within 2× yet each disagrees with the point by
> 10× in the same direction. Genuine level shifts survive (the
following point confirms the new level, so neighbours disagree);
genuine one-observation V-bottoms at this sampling resolution are
indistinguishable from bad ticks, and a profitability claim may not
rest on a single unverifiable tick. Census on the basis-filtered
copy: **exactly 1 of 14,603 points qualifies** — the rule is
surgical, not a smoother. Implemented as
`strategy_search._drop_isolated_ticks`, unit-tested against the
documented mint (including a whole-copy assertion that exactly one
point is removed). Family E is exempt: its points are valued by
curve simulation on recorded reserves from the second-resolution
live stream, not by spot, and its median-offset basis filter
already applies.

**Consequences.** Full rerun from scratch again (screen → cross →
freeze → holdout → sizing → familye). Screening v2 is superseded;
its screening.json is overwritten by the rerun (v1 remains preserved
as `screening_v1_invalid.json`). The holdout remains untouched.
