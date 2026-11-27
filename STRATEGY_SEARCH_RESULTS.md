# Strategy Search Results — Exhaustive Backtest of the Recorded Data

**Verdict: NO FINDING. There is no way to make money in this data.**

283 configurations were evaluated under a pre-registered protocol
(`backtesting/SEARCH_PREREGISTRATION.md`, including two documented
amendments). **Zero** configurations met the shortlist rule (positive
expectancy on both the screen and validate segments with ≥ 30 closed
trades on each, and all Part 22 gates passing on validate). **Zero**
met even the relaxed near-miss rule (positive expectancy on both
segments, ≥ 30 closed trades each). The shortlist froze **empty** at
2026-11-26T23:37:28Z, so the final holdout segment was never spent —
there was nothing eligible to spend it on. This is not a tuning
failure. It is the same answer the live record gives (110 closed
paper trades, 0 wins, −0.516 SOL, reconciled to the fill), reached
independently from the recorded population, across every entry
feature, entry timing, path strategy, and exit model the data
supports.

The single closest genuine configuration — a creator-history cohort
crossed with early take-profit exits — still loses **−3.70% per
trade on validation with a profit factor of 0.612**, against gates
requiring expectancy > 0 and PF ≥ 1.20. The only configuration in
all 283 that was positive on both segments did so on **4 validation
trades**.

Full machine-readable results: `backtesting/SEARCH_RESULTS.json`.
Dashboard: https://pfterm.pages.dev

---

## 1. What was searched

- **Population:** 3,677 launches (CREATE event + earliest feature
  snapshot) recorded 2026-11-24 21:17:50 → 2026-11-26 23:22:11 UTC
  (~50.1 h), from an online-backup copy of the live DB taken
  2026-11-26 23:22 UTC. The live runner was never touched: no
  restarts, no config changes, no strategy changes.
- **Splits (chronological):** screen 1,470 launches (→ 2026-11-26
  18:52:06), validate 1,103 (→ 20:58:46), holdout 1,104 (→ 23:22:11).
  Selection used screen + validate only.
- **Costs (Phase 7 model, every configuration):** curve fee
  1.25%/side, network 0.001505 SOL per entry attempt and per exit
  leg, fills at estimated exit value, unmeasured = −100% headline,
  standard ticket 0.0472 SOL. Exit window 3 h; exits only at
  recorded observations.
- **Gates (Part 22):** ≥ 30 closed trades, expectancy > 0 after
  costs, PF ≥ 1.20, max drawdown ≤ 35% of deployed, unsellable
  ≤ 10%.
- **Leakage discipline:** decision-time features only, via Phase 6's
  as-of machinery (leak self-test on this copy: PASS, 25/25 sampled
  repeat-creator launches unchanged after inserting hypothetical
  future events). The F-13 probability placeholder was never used.
- **Observation resolution:** snapshot paths at the recorded cadence
  (median ~74 s in the pre-cutover period — stated honestly: this is
  the resolution Families A–D were tested at); Family E used the
  post-cutover curve stream (~0.6 s median inter-update gap).

**Configuration count:** Family A 68 + Family B 59 (screening, 127)
+ Family C 156 (entry × exit crossings) = **283**, plus Family E's
2 exit variants on 40 mints. Family D (sizing) ran 0 configurations
by rule — there was no shortlist to size.

## 2. The search's most important discovery: two data artefacts

The first screening run produced dip-buying expectancy of +290% to
+1,276% (PF up to 43). Numbers of that shape, in a population where
~94% of paths never trade above entry, are an artefact signature,
and the run was stopped and investigated before any shortlist or
holdout step (conduct rule, pre-registration §8). Two artefacts were
found, characterized, and removed with outcome-independent rules;
everything was then rerun from scratch. Both are documented in the
pre-registration (Amendments 1–2) and pinned by unit tests.

1. **Foreign-basis curve states (636 of 15,810 path rows, 369
   mints).** `market_state_snapshots` mixes two mutually
   inconsistent reserve bases inside single tokens' paths (the F-64
   garbage-state family). Example: true states (virtual_sol 30.10,
   virtual_tokens 1.0695e9, spot 2.814e-08) alternate with a state
   (1.82, 1.7656e10, spot 1.033e-10) priced ~272× lower, after which
   the series returns to the exact launch state. Entering on a
   foreign-basis state and exiting back into the token's own basis
   manufactures ~272× "recoveries" from nothing. Detection uses a
   protocol invariant — `virtual_tokens − real_tokens_remaining` is
   a per-token constant fixed at creation; the deviation
   distribution is bimodal (exactly 0.0 at p50/p90, ~175% of seed
   virtual_tokens at p99), and rows violating it by > 1% of seed
   virtual_tokens are not observations of that curve and are dropped
   (both directions were contaminated: violating rows' spot ratios
   vs seed run 0.0005× to 3,504×).
2. **One isolated bad tick.** After the basis fix, the entire
   residual dip-family inflation traced to a single trade on a
   single mint: a post-migration PumpSwap series 2.851e-08 →
   2.014e-11 → 2.851e-08 (×3). A symmetric isolated-tick rule
   (neighbours agree within 2×, each > 10× from the point) removes
   **exactly 1 of 14,603 points** in the whole copy.

Effect on the headline artefact claims: dip_50pct_15m went from
+542% (v1) to **−44.06% screen / −8.25% validate**; delay_120s from
+15.31% to **−23.88% / −31.77%**. Implications for Phases 5/7/8:
their entries were seed/first-observation, so foreign-basis states
could only hurt them on the exit side (the basis filter *improved*
the all-launches reference from −13.8% to −10.0% expectancy) —
their negative verdicts stand, and the reconciled live record
corroborates them independently.

## 3. Results by family

### Family A — entry selection (68 configs, baseline exit)

Reference cells (all launches, no filter):

| Config | Screen exp | Screen PF | n | Validate exp | Validate PF | n |
|---|---|---|---|---|---|---|
| ALL | −10.00% | 0.152 | 1,432 | −9.45% | 0.155 | 1,079 |
| FULL_stored (live gate inputs) | −10.04% | 0.155 | 1,286 | −9.21% | 0.160 | 884 |
| FULL_corrected (as-of gate) | −10.04% | 0.155 | 1,282 | −9.27% | 0.156 | 878 |
| seed_payload only | −8.22% | 0.185 | 1,351 | −8.65% | 0.177 | 1,015 |

Every feature family was tested alone and in combination: dev-buy
(zero / positive / size bands / SOL bands), creator sample size,
as-of graduation rate, as-of survival rate, average prior
performance, dump-risk, launches-in-24h, suspicious flag, seed
source, time of day, and 22 combined filters. The least-bad real
cohort is **grad_pos_s2** (creator has ≥ 2 prior launches and a
positive as-of graduation rate): −6.61% screen / −6.16% validate
(PF 0.294, n 70/43). Dev-buy-positive — the cohort Phase 5 flagged
for its +7.4% MFE — loses −8.49% / −9.23% at baseline exits.
Time-of-day: the 06–12 and 12–18 UTC cells contain **zero** launches
in both segments (the recorded population clusters in the
collector's active windows); the two populated cells lose ~−10%
and ~−9.5%. No Family A configuration was positive on validate with
n ≥ 30.

### The reputation ladder — the owner's specific question

Corrected (leak-free, decision-time) reputation, baseline exit:

| Rung | Screen exp | PF | n | Validate exp | PF | n |
|---|---|---|---|---|---|---|
| 0 (no gate) | −10.00% | 0.152 | 1,428 | −9.42% | 0.153 | 1,072 |
| 30 | −10.00% | 0.152 | 1,428 | −9.42% | 0.153 | 1,072 |
| 35 | −10.00% | 0.152 | 1,428 | −9.42% | 0.153 | 1,072 |
| 40 | −10.02% | 0.155 | 1,387 | −9.55% | 0.148 | 1,041 |
| 45 | −10.70% | 0.117 | 1,281 | −9.28% | 0.159 | 982 |
| 50 | **+11.60%** | 1.973 | 47 | −7.50% | 0.143 | 23 |
| 55 | **+18.91%** | 2.386 | 30 | +0.34% | 1.050 | **4** |
| 60 | — | — | **0** | — | — | **0** |
| 65 | — | — | **0** | — | — | **0** |
| 70 | — | — | **0** | — | — | **0** |

**Verdict on "the gate of 60 is too high":** the complaint is
understandable — at decision time, corrected reputation maxes at
58.89, so a gate of 60 admits literally **zero** launches — but
lowering the gate does not unlock anything. Rungs 0–45 are
indistinguishable from no gate at all (−9.3% to −10.7%). The two
rungs that flash green on the screen segment (50, 55) sit on 47 and
30 trades, and on validate they collapse (−7.50% on 23 trades;
+0.34% on **4 trades**, PF 1.050 vs the 1.20 gate). The stored
(leaky-era) ladder tells the same story (rung 60: 0 screen / 2
validate trades). There is no rung at which reputation gating
validates. The gate is not the problem; the underlying trades are.

### Family B — path-based entries (59 configs, baseline exit)

- **Entry delay** (30 s → 30 min): monotonically *worse* with delay,
  on both segments. delay_30s −22.07% / −25.96%; delay_1800s
  −50.29% / −58.16%. Waiting never helps; the recorded price only
  decays from the launch state.
- **Dip-buying** (20 configs, X ∈ {10…50}% × Y ∈ {15…120} min):
  negative on both segments for **all 20** (−8% to −60%). The v1
  "profits" were the §2 artefacts.
- **Momentum** (24 configs): the highest-n cells lose ~−50%
  (mom_5pct_z1: −55.22% / −55.48%, n 33/28); stricter cells fire
  1–3 times per segment (UNVALIDATED). Recorded paths rarely sustain
  a rise — the typical series re-states the launch constants with
  one deviating observation, so "momentum" entries buy the
  deviation and exit at the constant.
- **Mean reversion** (8 configs): 1–3 closed trades per segment,
  all deeply negative — UNVALIDATED and hopeless.
- **Graduation** (2 configs): see §5 — UNVALIDATED (19 closed
  trades across both segments), deeply negative (−43.85% /
  −63.19% for grad_event).

### Family C — entry × exit crossings (156 configs)

Top-5 Family A entries + top-5 Family B entries (by worst-segment
expectancy, n ≥ 30 both) + the dev-buy-positive cohort + ALL,
crossed with 13 non-baseline exits (TP ladders, trailing, time
exits, liquidity-deterioration, the Phase 7 combined stack, and the
quick-exit pair).

- **Best in the entire search:** grad_pos_s2 × {A_TP10,
  A_TP25_SL40, F_comb_p7, QUICK, QUICK_SL} — identical outcomes
  (−2.34% screen / −3.70% validate, PF 0.797 / 0.612, n 70/43),
  because this cohort's paths so rarely reach any trigger that the
  exits degenerate to the same behaviour. Still clearly negative.
- **Dev-buy-positive cohort × all 13 exits:** validate expectancy
  −7.42% to −10.87% across every exit model. No exit rescues it;
  the Phase 5 MFE advantage does not survive contact with any exit
  rule at recorded resolution.
- No Family C configuration was positive on both segments.

### Family D — sizing

Not run, by the pre-registered rule (shortlist only; the shortlist
is empty). The arithmetic, for the record: the fixed network cost
is 0.001505 SOL per leg = 3.19% of the 0.0472 SOL ticket. A 0.50
SOL ticket cuts that to 0.30% — a saving of ~2.9 points per leg
against measured losses of 2.3 to 10+ points *per trade after all
costs* on the least-bad configurations, and ~10 points on the
population. Sizing cannot flip a negative expectancy; it only
scales it.

### Family E — second-resolution sub-study (EXPLORATORY)

curve_state_updates, 40 mints with ≥ 10 updates, span 2026-11-26
22:57:49 → 23:22:01 UTC (**24 minutes** — stated plainly: this is
all the second-resolution data that exists). Seed entry at first
update:

| Exit | Expectancy | PF | Win rate | n | Gates |
|---|---|---|---|---|---|
| baseline | −15.39% | 0.062 | 2.5% | 40 | FAIL |
| QUICK (+10%/30 min) | −8.16% | 0.237 | 12.5% | 40 | FAIL |

Mean MFE at this resolution is +3.34%. This closes the "the 74 s
polling hid the edge" hypothesis for launch entries: at ~0.6 s
median resolution, on real streamed curve data, entering at launch
still loses. (Exploratory only — 24 minutes of data can support no
finding either way; it is reported because it was pre-registered.)

## 4. Near-misses — and exactly how near they were

| Configuration | Screen | Validate | Why it is not a finding |
|---|---|---|---|
| ladder_corr_55 | +18.91%, PF 2.386, n 30 | +0.34%, PF 1.050, **n 4** | Only both-positive config in 283. Validate n is 26 trades short of the 30 minimum; PF 1.050 < 1.20. A 34-trade mirage at the ladder's thin top. |
| ladder_corr_50 | +11.60%, PF 1.973, n 47 | −7.50%, n 23 | Validation flip; also n < 30 on validate. |
| risk_le40 | +7.38%, PF 1.739, n 59 | −8.79%, PF 0.032, n 101 | Full flip on adequate n — the Phase 7 quick-exit pattern exactly. |
| avgperf_pos_s2 | +4.34%, n 86 | −10.08%, n 159 | Flip on adequate n. |
| grad_ge25_s3 | +29.01%, n 3 | −9.16%, n 4 | Small-n mirage. |
| grad_pos_s2 × early-TP exits | −2.34%, n 70 | −3.70%, PF 0.612, n 43 | The genuine closest: needs +3.70 points of expectancy and a doubled PF (0.612 → 1.20) on validate. Not near. |

## 5. DATA UNAVAILABLE families (measured coverage)

- **Mayhem mode:** the flag appears in **0** of 129,123 feature
  snapshots. Family not testable.
- **Bundle / holder / lock-burn features:** NULL in **100%** of
  earliest snapshots. Dependent filters not testable (consistent
  with Phase 4's DATA SOURCE UNAVAILABLE record).
- **Unique buyers / per-trade stream (pre-cutover):** token_events
  contain CREATE 3,733 and MIGRATION 276 — **zero** buy/sell events.
  Wallet-following and trade-flow families not testable for this
  period.
- **Graduation plays:** partially recorded — 275 mints have a
  MIGRATION event, 260 have ≥ 2 post-migration states — but
  migration entries produced only 13 + 6 = 19 closed trades across
  screen + validate (most launches never graduate). UNVALIDATED by
  n, and the 19 that exist average −44% to −67%.

## 6. Method integrity

- Pre-registration written before any run; two amendments written
  when the artefacts were found — after the affected screening runs,
  **before** any rerun, shortlist, or holdout step, with the invalid
  runs preserved (`screening_v1_invalid.json`) and labelled invalid.
- The holdout was touched zero times: the frozen shortlist
  (`shortlist.json`, 2026-11-26T23:37:28Z) is empty, and the holdout
  stage evaluated 0 configurations.
- Engine correctness is pinned by a unit test reproducing Phase 8's
  `simulate_trade_ext` trade-for-trade (exact net + exit reason) on
  200 real launches. Full test suite after the search: **385
  passed** (374 baseline + 11 new), 0 failures.
- Research code: `backtesting/strategy_search.py`,
  `tests/test_strategy_search.py`; staged runner and stage outputs
  in `~/workspace/pumpfun-phases/search-work/`.
- **The live runner was never touched.** All work ran on a backup
  copy of the DB. No restarts, no live config changes, nothing
  deployed. There is no PROPOSAL section because no candidate
  cleared the gates — proposing one anyway would be exactly the
  stopped-clock result this protocol exists to prevent.

## 7. What this means

Three independent measurement systems now agree: the live paper
record (110 closed / 0 wins), Phases 5–8's experiments, and this
283-configuration search over the full recorded population. Buying
pump.fun launches at or after launch, at any recorded delay, on any
recorded dip, behind any recorded creator filter, and exiting by
any of 14 exit models, loses money after realistic costs — in most
cells, roughly the full fee-and-decay load of ~10% per trade. The
recorded paths explain why: most tokens never trade above their
launch price at any recorded observation (mean MFE +3.3% even at
second resolution), so there is no excursion for an exit rule to
harvest. If an edge exists in this market, it lives in data this
system does not record (per-trade flow, wallet behaviour, sub-second
pre-launch information) — not in a configuration of the data it has.

---

## Appendix — full configuration results (screening + crossing)

Expectancy % / PF / closed n per segment, baseline gates applied on
validate per the protocol. UNVALIDATED = fewer than 30 closed trades
on a segment. The complete per-configuration record (drawdowns,
unsellable rates, exit reasons, gate checks) is in
`backtesting/SEARCH_RESULTS.json`.

### Screening — Families A and B (127 configurations, baseline exit)

| Config | Screen exp% | PF | n | Validate exp% | PF | n | Validate gates |
|---|---|---|---|---|---|---|---|
| A:ALL|baseline | -10.00 | 0.152 | 1432 | -9.45 | 0.155 | 1079 | FAIL |
| A:FULL_stored|baseline | -10.04 | 0.155 | 1286 | -9.21 | 0.160 | 884 | FAIL |
| A:FULL_corrected|baseline | -10.04 | 0.155 | 1282 | -9.27 | 0.156 | 878 | FAIL |
| A:dev_zero|baseline | -9.41 | 0.012 | 229 | -9.94 | 0.017 | 209 | FAIL |
| A:dev_0_2|baseline | -7.24 | 0.331 | 474 | -8.67 | 0.249 | 461 | FAIL |
| A:dev_2_5|baseline | -9.57 | 0.121 | 156 | -10.11 | 0.023 | 93 | FAIL |
| A:dev_5_10|baseline | -10.66 | 0.214 | 127 | -8.13 | 0.234 | 107 | FAIL |
| A:dev_pos|baseline | -8.49 | 0.252 | 863 | -9.23 | 0.194 | 825 | FAIL |
| A:dev_gt10|baseline | -9.82 | 0.158 | 106 | -11.03 | 0.109 | 164 | FAIL |
| A:dev_le10_live|baseline | -10.02 | 0.151 | 1326 | -9.17 | 0.165 | 915 | FAIL |
| A:dev_measured|baseline | -8.68 | 0.209 | 1092 | -9.38 | 0.162 | 1034 | FAIL |
| A:devsol_ge1|baseline | -10.07 | 0.182 | 265 | -10.21 | 0.140 | 292 | FAIL |
| A:devsol_0_0p5|baseline | -7.36 | 0.321 | 474 | -8.44 | 0.260 | 446 | FAIL |
| A:sample_ge2|baseline | -8.78 | 0.233 | 774 | -9.57 | 0.141 | 578 | FAIL |
| A:sample_ge3|baseline | -8.58 | 0.262 | 618 | -9.73 | 0.131 | 480 | FAIL |
| A:sample_ge5|baseline | -7.71 | 0.324 | 471 | -10.06 | 0.049 | 382 | FAIL |
| A:sample_ge10|baseline | -6.40 | 0.455 | 300 | -10.14 | 0.038 | 268 | FAIL |
| A:sample_eq1|baseline | -11.43 | 0.063 | 654 | -9.24 | 0.169 | 494 | FAIL |
| A:grad_ge10_s3|baseline | -6.89 | 0.627 | 8 | -9.16 | 0.000 | 6 | UNVALIDATED |
| A:grad_ge25_s3|baseline | +29.01 | 6.039 | 3 | -9.16 | 0.000 | 4 | UNVALIDATED |
| A:grad_pos_s2|baseline | -6.61 | 0.495 | 70 | -6.16 | 0.294 | 43 | FAIL |
| A:surv_ge09_s3|baseline | -8.58 | 0.262 | 618 | -9.73 | 0.131 | 480 | FAIL |
| A:surv_eq1_s3|baseline | -8.58 | 0.262 | 618 | -9.73 | 0.131 | 480 | FAIL |
| A:avgperf_pos_s2|baseline | +4.34 | 1.446 | 86 | -10.08 | 0.017 | 159 | FAIL |
| A:dump_le03|baseline | -8.40 | 0.284 | 530 | -9.97 | 0.045 | 422 | FAIL |
| A:dump_le05_s2|baseline | -8.78 | 0.233 | 774 | -9.57 | 0.141 | 578 | FAIL |
| A:risk_le40|baseline | +7.38 | 1.739 | 59 | -8.79 | 0.032 | 101 | FAIL |
| A:l24_le1|baseline | -11.41 | 0.062 | 665 | -9.20 | 0.170 | 515 | FAIL |
| A:l24_ge4|baseline | -8.38 | 0.290 | 515 | -10.00 | 0.046 | 404 | FAIL |
| A:not_suspicious_corr|baseline | -10.00 | 0.152 | 1432 | -9.37 | 0.157 | 1079 | FAIL |
| A:seed_payload|baseline | -8.22 | 0.185 | 1351 | -8.65 | 0.177 | 1015 | FAIL |
| A:seed_constants|baseline | -28.22 | 0.028 | 81 | -18.43 | 0.000 | 64 | FAIL |
| A:authority_known_ok|baseline | -9.82 | 0.000 | 22 | -8.83 | 0.000 | 17 | UNVALIDATED |
| A:hour_00_06|baseline | -10.58 | 0.255 | 656 | — | 0.000 | 0 | UNVALIDATED |
| A:hour_06_12|baseline | — | 0.000 | 0 | — | 0.000 | 0 | UNVALIDATED |
| A:hour_12_18|baseline | — | 0.000 | 0 | — | 0.000 | 0 | UNVALIDATED |
| A:hour_18_24|baseline | -9.50 | 0.018 | 776 | -9.45 | 0.155 | 1079 | FAIL |
| A:dev0_rep40|baseline | -9.41 | 0.012 | 228 | -9.95 | 0.017 | 208 | FAIL |
| A:dev0_sample2|baseline | -9.45 | 0.014 | 187 | -9.40 | 0.000 | 92 | FAIL |
| A:dev0_gradpos|baseline | — | 0.000 | 0 | — | 0.000 | 0 | UNVALIDATED |
| A:dev010_rep40|baseline | -8.25 | 0.277 | 720 | -9.05 | 0.205 | 626 | FAIL |
| A:devpos_rep50|baseline | +17.61 | 2.384 | 36 | -7.50 | 0.143 | 23 | UNVALIDATED |
| A:devpos_avgperf|baseline | +9.19 | 1.926 | 63 | -10.66 | 0.027 | 97 | FAIL |
| A:devpos_surv|baseline | -4.97 | 0.541 | 321 | -9.87 | 0.155 | 387 | FAIL |
| A:rep40_grad25|baseline | +29.01 | 6.039 | 3 | -9.16 | 0.000 | 4 | UNVALIDATED |
| A:rep50_sample5|baseline | +16.28 | 2.562 | 38 | -6.77 | 0.210 | 16 | UNVALIDATED |
| A:l24le1_devpos|baseline | -10.93 | 0.081 | 439 | -8.84 | 0.223 | 368 | FAIL |
| A:l24le1_rep40|baseline | -11.40 | 0.062 | 661 | -9.31 | 0.164 | 508 | FAIL |
| A:ladder_corr_0|baseline | -10.00 | 0.152 | 1428 | -9.42 | 0.153 | 1072 | FAIL |
| A:ladder_stored_0|baseline | -10.00 | 0.152 | 1432 | -9.37 | 0.157 | 1079 | FAIL |
| A:ladder_corr_30|baseline | -10.00 | 0.152 | 1428 | -9.42 | 0.153 | 1072 | FAIL |
| A:ladder_stored_30|baseline | -10.00 | 0.152 | 1432 | -9.37 | 0.157 | 1079 | FAIL |
| A:ladder_corr_35|baseline | -10.00 | 0.152 | 1428 | -9.42 | 0.153 | 1072 | FAIL |
| A:ladder_stored_35|baseline | -10.00 | 0.152 | 1432 | -9.37 | 0.157 | 1079 | FAIL |
| A:ladder_corr_40|baseline | -10.02 | 0.155 | 1387 | -9.55 | 0.148 | 1041 | FAIL |
| A:ladder_stored_40|baseline | -10.03 | 0.155 | 1391 | -9.49 | 0.151 | 1048 | FAIL |
| A:ladder_corr_45|baseline | -10.70 | 0.117 | 1281 | -9.28 | 0.159 | 982 | FAIL |
| A:ladder_stored_45|baseline | -10.71 | 0.117 | 1283 | -9.22 | 0.163 | 989 | FAIL |
| A:ladder_corr_50|baseline | +11.60 | 1.973 | 47 | -7.50 | 0.143 | 23 | UNVALIDATED |
| A:ladder_stored_50|baseline | +6.19 | 1.408 | 50 | -7.50 | 0.143 | 23 | UNVALIDATED |
| A:ladder_corr_55|baseline | +18.91 | 2.386 | 30 | +0.34 | 1.050 | 4 | UNVALIDATED |
| A:ladder_stored_55|baseline | +11.13 | 1.597 | 31 | -2.83 | 0.630 | 6 | UNVALIDATED |
| A:ladder_corr_60|baseline | — | 0.000 | 0 | — | 0.000 | 0 | UNVALIDATED |
| A:ladder_stored_60|baseline | — | 0.000 | 0 | -9.16 | 0.000 | 2 | UNVALIDATED |
| A:ladder_corr_65|baseline | — | 0.000 | 0 | — | 0.000 | 0 | UNVALIDATED |
| A:ladder_stored_65|baseline | — | 0.000 | 0 | — | 0.000 | 0 | UNVALIDATED |
| A:ladder_corr_70|baseline | — | 0.000 | 0 | — | 0.000 | 0 | UNVALIDATED |
| A:ladder_stored_70|baseline | — | 0.000 | 0 | — | 0.000 | 0 | UNVALIDATED |
| B:delay_30s|baseline | -22.07 | 0.079 | 1217 | -25.96 | 0.062 | 869 | FAIL |
| B:delay_60s|baseline | -22.08 | 0.079 | 1217 | -26.49 | 0.061 | 863 | FAIL |
| B:delay_120s|baseline | -23.88 | 0.020 | 1145 | -31.77 | 0.021 | 770 | FAIL |
| B:delay_300s|baseline | -33.67 | 0.001 | 798 | -46.07 | 0.003 | 511 | FAIL |
| B:delay_600s|baseline | -33.72 | 0.001 | 616 | -48.37 | 0.000 | 469 | FAIL |
| B:delay_900s|baseline | -44.34 | 0.001 | 512 | -46.77 | 0.000 | 449 | FAIL |
| B:delay_1800s|baseline | -50.29 | 0.001 | 389 | -58.16 | 0.000 | 301 | FAIL |
| B:dip_10pct_15m|baseline | -50.38 | 0.030 | 21 | -10.53 | 0.396 | 18 | UNVALIDATED |
| B:dip_10pct_30m|baseline | -48.24 | 0.029 | 23 | -24.68 | 0.177 | 20 | UNVALIDATED |
| B:dip_10pct_60m|baseline | -45.38 | 0.029 | 26 | -23.57 | 0.173 | 22 | UNVALIDATED |
| B:dip_10pct_120m|baseline | -45.38 | 0.029 | 26 | -28.25 | 0.136 | 23 | UNVALIDATED |
| B:dip_20pct_15m|baseline | -59.85 | 0.024 | 9 | -14.20 | 0.405 | 10 | UNVALIDATED |
| B:dip_20pct_30m|baseline | -57.08 | 0.024 | 10 | -29.30 | 0.189 | 12 | UNVALIDATED |
| B:dip_20pct_60m|baseline | -52.29 | 0.024 | 12 | -27.18 | 0.183 | 14 | UNVALIDATED |
| B:dip_20pct_120m|baseline | -52.29 | 0.024 | 12 | -33.28 | 0.137 | 15 | UNVALIDATED |
| B:dip_30pct_15m|baseline | -51.23 | 0.000 | 7 | -9.10 | 0.503 | 9 | UNVALIDATED |
| B:dip_30pct_30m|baseline | -47.48 | 0.000 | 8 | -29.26 | 0.183 | 10 | UNVALIDATED |
| B:dip_30pct_60m|baseline | -41.59 | 0.000 | 10 | -26.74 | 0.177 | 12 | UNVALIDATED |
| B:dip_30pct_120m|baseline | -41.59 | 0.000 | 10 | -26.74 | 0.177 | 12 | UNVALIDATED |
| B:dip_40pct_15m|baseline | -56.00 | 0.000 | 6 | -14.01 | 0.399 | 5 | UNVALIDATED |
| B:dip_40pct_30m|baseline | -51.40 | 0.000 | 7 | -43.74 | 0.124 | 5 | UNVALIDATED |
| B:dip_40pct_60m|baseline | -47.56 | 0.000 | 8 | -37.45 | 0.119 | 7 | UNVALIDATED |
| B:dip_40pct_120m|baseline | -47.56 | 0.000 | 8 | -37.45 | 0.119 | 7 | UNVALIDATED |
| B:dip_50pct_15m|baseline | -44.06 | 0.000 | 4 | -8.25 | 0.646 | 5 | UNVALIDATED |
| B:dip_50pct_30m|baseline | -44.06 | 0.000 | 4 | -39.90 | 0.201 | 5 | UNVALIDATED |
| B:dip_50pct_60m|baseline | -44.06 | 0.000 | 4 | -34.31 | 0.193 | 7 | UNVALIDATED |
| B:dip_50pct_120m|baseline | -44.06 | 0.000 | 4 | -34.31 | 0.193 | 7 | UNVALIDATED |
| B:mom_5pct_z1_60m|baseline | -55.22 | 0.070 | 33 | -55.48 | 0.013 | 28 | UNVALIDATED |
| B:mom_5pct_z1_180m|baseline | -54.63 | 0.069 | 34 | -55.48 | 0.013 | 28 | UNVALIDATED |
| B:mom_5pct_z2_60m|baseline | -57.35 | 0.000 | 13 | -31.50 | 0.054 | 9 | UNVALIDATED |
| B:mom_5pct_z2_180m|baseline | -55.81 | 0.000 | 14 | -31.50 | 0.054 | 9 | UNVALIDATED |
| B:mom_5pct_z3_60m|baseline | -73.14 | 0.000 | 3 | -22.36 | 0.000 | 3 | UNVALIDATED |
| B:mom_5pct_z3_180m|baseline | -67.88 | 0.000 | 4 | -22.36 | 0.000 | 3 | UNVALIDATED |
| B:mom_10pct_z1_60m|baseline | -51.59 | 0.067 | 31 | -59.06 | 0.009 | 24 | UNVALIDATED |
| B:mom_10pct_z1_180m|baseline | -51.13 | 0.066 | 32 | -59.06 | 0.009 | 24 | UNVALIDATED |
| B:mom_10pct_z2_60m|baseline | -57.57 | 0.000 | 11 | -37.40 | 0.000 | 7 | UNVALIDATED |
| B:mom_10pct_z2_180m|baseline | -56.14 | 0.000 | 12 | -37.40 | 0.000 | 7 | UNVALIDATED |
| B:mom_10pct_z3_60m|baseline | -71.82 | 0.000 | 2 | -18.39 | 0.000 | 2 | UNVALIDATED |
| B:mom_10pct_z3_180m|baseline | -65.71 | 0.000 | 3 | -18.39 | 0.000 | 2 | UNVALIDATED |
| B:mom_20pct_z1_60m|baseline | -48.13 | 0.098 | 24 | -69.32 | 0.000 | 18 | UNVALIDATED |
| B:mom_20pct_z1_180m|baseline | -47.68 | 0.096 | 25 | -69.32 | 0.000 | 18 | UNVALIDATED |
| B:mom_20pct_z2_60m|baseline | -59.23 | 0.000 | 8 | -41.19 | 0.000 | 6 | UNVALIDATED |
| B:mom_20pct_z2_180m|baseline | -57.62 | 0.000 | 9 | -41.19 | 0.000 | 6 | UNVALIDATED |
| B:mom_20pct_z3_60m|baseline | -84.37 | 0.000 | 1 | -17.57 | 0.000 | 1 | UNVALIDATED |
| B:mom_20pct_z3_180m|baseline | -76.70 | 0.000 | 2 | -17.57 | 0.000 | 1 | UNVALIDATED |
| B:mom_50pct_z1_60m|baseline | -46.21 | 0.130 | 16 | -77.87 | 0.000 | 11 | UNVALIDATED |
| B:mom_50pct_z1_180m|baseline | -46.21 | 0.130 | 16 | -77.87 | 0.000 | 11 | UNVALIDATED |
| B:mom_50pct_z2_60m|baseline | -50.47 | 0.000 | 5 | -51.42 | 0.000 | 3 | UNVALIDATED |
| B:mom_50pct_z2_180m|baseline | -50.47 | 0.000 | 5 | -51.42 | 0.000 | 3 | UNVALIDATED |
| B:mom_50pct_z3_60m|baseline | -79.66 | 0.000 | 1 | -17.57 | 0.000 | 1 | UNVALIDATED |
| B:mom_50pct_z3_180m|baseline | -79.66 | 0.000 | 1 | -17.57 | 0.000 | 1 | UNVALIDATED |
| B:rev_20pct_60m|baseline | -82.38 | 0.000 | 2 | -87.51 | 0.000 | 2 | UNVALIDATED |
| B:rev_20pct_120m|baseline | -82.38 | 0.000 | 2 | -84.39 | 0.000 | 3 | UNVALIDATED |
| B:rev_30pct_60m|baseline | -91.54 | 0.000 | 1 | -93.78 | 0.000 | 1 | UNVALIDATED |
| B:rev_30pct_120m|baseline | -91.54 | 0.000 | 1 | -95.35 | 0.000 | 1 | UNVALIDATED |
| B:rev_40pct_60m|baseline | -87.66 | 0.000 | 1 | -103.19 | 0.000 | 0 | UNVALIDATED |
| B:rev_40pct_120m|baseline | -87.66 | 0.000 | 1 | -103.19 | 0.000 | 0 | UNVALIDATED |
| B:grad_event|baseline | -38.23 | 0.140 | 13 | -63.19 | 0.000 | 6 | UNVALIDATED |
| B:grad_pumpswap|baseline | -40.31 | 0.142 | 12 | -66.82 | 0.000 | 6 | UNVALIDATED |

### Crossing — Family C (156 configurations)

| Config | Screen exp% | PF | n | Validate exp% | PF | n | Validate gates |
|---|---|---|---|---|---|---|---|
| C:A:grad_pos_s2|A_TP10 | -2.34 | 0.797 | 70 | -3.70 | 0.612 | 43 | FAIL |
| C:A:grad_pos_s2|A_TP25_SL40 | -2.34 | 0.797 | 70 | -3.70 | 0.612 | 43 | FAIL |
| C:A:grad_pos_s2|A_TP50_SL25 | -4.92 | 0.624 | 70 | -3.70 | 0.612 | 43 | FAIL |
| C:A:grad_pos_s2|A_TP100_SL25 | -4.92 | 0.624 | 70 | -3.70 | 0.612 | 43 | FAIL |
| C:A:grad_pos_s2|B_trail25_after2x | -8.16 | 0.383 | 70 | -9.96 | 0.000 | 43 | FAIL |
| C:A:grad_pos_s2|B_trail40_from_entry | -8.15 | 0.383 | 70 | -9.96 | 0.000 | 43 | FAIL |
| C:A:grad_pos_s2|C_30min | -8.16 | 0.383 | 70 | -9.96 | 0.000 | 43 | FAIL |
| C:A:grad_pos_s2|C_1h | -8.16 | 0.383 | 70 | -9.96 | 0.000 | 43 | FAIL |
| C:A:grad_pos_s2|D_liq30_from_peak | -8.15 | 0.383 | 70 | -9.96 | 0.000 | 43 | FAIL |
| C:A:grad_pos_s2|D_liq50_from_entry | -8.15 | 0.383 | 70 | -9.96 | 0.000 | 43 | FAIL |
| C:A:grad_pos_s2|F_comb_p7 | -2.34 | 0.797 | 70 | -3.70 | 0.612 | 43 | FAIL |
| C:A:grad_pos_s2|QUICK | -2.34 | 0.797 | 70 | -3.70 | 0.612 | 43 | FAIL |
| C:A:grad_pos_s2|QUICK_SL | -2.34 | 0.797 | 70 | -3.70 | 0.612 | 43 | FAIL |
| C:A:devsol_0_0p5|A_TP10 | -7.17 | 0.332 | 474 | -6.59 | 0.437 | 446 | FAIL |
| C:A:devsol_0_0p5|A_TP25_SL40 | -7.21 | 0.329 | 474 | -6.62 | 0.435 | 446 | FAIL |
| C:A:devsol_0_0p5|A_TP50_SL25 | -7.57 | 0.310 | 474 | -6.69 | 0.431 | 446 | FAIL |
| C:A:devsol_0_0p5|A_TP100_SL25 | -7.11 | 0.353 | 474 | -6.69 | 0.431 | 446 | FAIL |
| C:A:devsol_0_0p5|B_trail25_after2x | -7.82 | 0.290 | 474 | -10.77 | 0.092 | 446 | FAIL |
| C:A:devsol_0_0p5|B_trail40_from_entry | -7.81 | 0.290 | 474 | -10.77 | 0.092 | 446 | FAIL |
| C:A:devsol_0_0p5|C_30min | -7.82 | 0.290 | 474 | -10.77 | 0.092 | 446 | FAIL |
| C:A:devsol_0_0p5|C_1h | -7.82 | 0.290 | 474 | -10.77 | 0.092 | 446 | FAIL |
| C:A:devsol_0_0p5|D_liq30_from_peak | -7.82 | 0.290 | 474 | -10.77 | 0.092 | 446 | FAIL |
| C:A:devsol_0_0p5|D_liq50_from_entry | -7.82 | 0.290 | 474 | -10.77 | 0.092 | 446 | FAIL |
| C:A:devsol_0_0p5|F_comb_p7 | -7.21 | 0.329 | 474 | -6.62 | 0.435 | 446 | FAIL |
| C:A:devsol_0_0p5|QUICK | -7.17 | 0.332 | 474 | -6.59 | 0.437 | 446 | FAIL |
| C:A:devsol_0_0p5|QUICK_SL | -7.16 | 0.332 | 474 | -6.59 | 0.437 | 446 | FAIL |
| C:A:seed_payload|A_TP10 | -7.88 | 0.210 | 1351 | -7.14 | 0.319 | 1015 | FAIL |
| C:A:seed_payload|A_TP25_SL40 | -7.89 | 0.211 | 1351 | -7.20 | 0.318 | 1015 | FAIL |
| C:A:seed_payload|A_TP50_SL25 | -8.07 | 0.201 | 1351 | -7.50 | 0.297 | 1015 | FAIL |
| C:A:seed_payload|A_TP100_SL25 | -8.14 | 0.197 | 1351 | -7.51 | 0.296 | 1015 | FAIL |
| C:A:seed_payload|B_trail25_after2x | -8.34 | 0.176 | 1351 | -9.94 | 0.068 | 1015 | FAIL |
| C:A:seed_payload|B_trail40_from_entry | -8.34 | 0.176 | 1351 | -9.98 | 0.068 | 1015 | FAIL |
| C:A:seed_payload|C_30min | -8.37 | 0.174 | 1351 | -9.92 | 0.068 | 1015 | FAIL |
| C:A:seed_payload|C_1h | -8.37 | 0.174 | 1351 | -9.94 | 0.068 | 1015 | FAIL |
| C:A:seed_payload|D_liq30_from_peak | -8.34 | 0.176 | 1351 | -9.99 | 0.067 | 1015 | FAIL |
| C:A:seed_payload|D_liq50_from_entry | -8.34 | 0.176 | 1351 | -9.94 | 0.068 | 1015 | FAIL |
| C:A:seed_payload|F_comb_p7 | -7.94 | 0.208 | 1351 | -7.23 | 0.317 | 1015 | FAIL |
| C:A:seed_payload|QUICK | -7.89 | 0.209 | 1351 | -7.12 | 0.319 | 1015 | FAIL |
| C:A:seed_payload|QUICK_SL | -7.91 | 0.209 | 1351 | -7.21 | 0.316 | 1015 | FAIL |
| C:A:dev_0_2|A_TP10 | -7.00 | 0.347 | 474 | -6.88 | 0.418 | 461 | FAIL |
| C:A:dev_0_2|A_TP25_SL40 | -7.04 | 0.344 | 474 | -6.91 | 0.416 | 461 | FAIL |
| C:A:dev_0_2|A_TP50_SL25 | -7.40 | 0.325 | 474 | -6.98 | 0.412 | 461 | FAIL |
| C:A:dev_0_2|A_TP100_SL25 | -6.99 | 0.363 | 474 | -6.98 | 0.412 | 461 | FAIL |
| C:A:dev_0_2|B_trail25_after2x | -7.70 | 0.300 | 474 | -10.92 | 0.088 | 461 | FAIL |
| C:A:dev_0_2|B_trail40_from_entry | -7.70 | 0.300 | 474 | -10.92 | 0.088 | 461 | FAIL |
| C:A:dev_0_2|C_30min | -7.70 | 0.300 | 474 | -10.92 | 0.088 | 461 | FAIL |
| C:A:dev_0_2|C_1h | -7.70 | 0.300 | 474 | -10.92 | 0.088 | 461 | FAIL |
| C:A:dev_0_2|D_liq30_from_peak | -7.70 | 0.300 | 474 | -10.92 | 0.088 | 461 | FAIL |
| C:A:dev_0_2|D_liq50_from_entry | -7.70 | 0.300 | 474 | -10.92 | 0.088 | 461 | FAIL |
| C:A:dev_0_2|F_comb_p7 | -7.04 | 0.344 | 474 | -6.91 | 0.416 | 461 | FAIL |
| C:A:dev_0_2|QUICK | -7.00 | 0.347 | 474 | -6.88 | 0.418 | 461 | FAIL |
| C:A:dev_0_2|QUICK_SL | -6.99 | 0.347 | 474 | -6.88 | 0.418 | 461 | FAIL |
| C:A:risk_le40|A_TP10 | +3.15 | 1.309 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|A_TP25_SL40 | +3.15 | 1.309 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|A_TP50_SL25 | +3.15 | 1.309 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|A_TP100_SL25 | +8.23 | 1.806 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|B_trail25_after2x | +6.43 | 1.630 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|B_trail40_from_entry | +6.43 | 1.630 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|C_30min | +6.43 | 1.630 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|C_1h | +6.43 | 1.630 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|D_liq30_from_peak | +6.41 | 1.627 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|D_liq50_from_entry | +6.41 | 1.627 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|F_comb_p7 | +3.15 | 1.309 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|QUICK | +3.15 | 1.309 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:A:risk_le40|QUICK_SL | +3.15 | 1.309 | 59 | -8.92 | 0.031 | 101 | FAIL |
| C:B:delay_30s|A_TP10 | -21.70 | 0.090 | 1217 | -24.55 | 0.111 | 869 | FAIL |
| C:B:delay_30s|A_TP25_SL40 | -21.72 | 0.090 | 1217 | -24.60 | 0.111 | 869 | FAIL |
| C:B:delay_30s|A_TP50_SL25 | -21.84 | 0.090 | 1217 | -24.89 | 0.105 | 869 | FAIL |
| C:B:delay_30s|A_TP100_SL25 | -22.00 | 0.085 | 1217 | -24.90 | 0.104 | 869 | FAIL |
| C:B:delay_30s|B_trail25_after2x | -22.25 | 0.074 | 1217 | -27.10 | 0.025 | 869 | FAIL |
| C:B:delay_30s|B_trail40_from_entry | -22.25 | 0.074 | 1217 | -27.13 | 0.025 | 869 | FAIL |
| C:B:delay_30s|C_30min | -22.27 | 0.073 | 1217 | -27.08 | 0.025 | 869 | FAIL |
| C:B:delay_30s|C_1h | -22.27 | 0.073 | 1217 | -27.10 | 0.025 | 869 | FAIL |
| C:B:delay_30s|D_liq30_from_peak | -22.25 | 0.074 | 1217 | -27.15 | 0.025 | 869 | FAIL |
| C:B:delay_30s|D_liq50_from_entry | -22.25 | 0.074 | 1217 | -27.10 | 0.025 | 869 | FAIL |
| C:B:delay_30s|F_comb_p7 | -21.74 | 0.089 | 1217 | -24.63 | 0.111 | 869 | FAIL |
| C:B:delay_30s|QUICK | -21.70 | 0.090 | 1217 | -24.53 | 0.111 | 869 | FAIL |
| C:B:delay_30s|QUICK_SL | -21.71 | 0.090 | 1217 | -24.61 | 0.111 | 869 | FAIL |
| C:B:delay_60s|A_TP10 | -21.70 | 0.090 | 1217 | -25.07 | 0.109 | 863 | FAIL |
| C:B:delay_60s|A_TP25_SL40 | -21.72 | 0.090 | 1217 | -25.12 | 0.109 | 863 | FAIL |
| C:B:delay_60s|A_TP50_SL25 | -21.84 | 0.090 | 1217 | -25.41 | 0.103 | 863 | FAIL |
| C:B:delay_60s|A_TP100_SL25 | -22.01 | 0.085 | 1217 | -25.42 | 0.102 | 863 | FAIL |
| C:B:delay_60s|B_trail25_after2x | -22.25 | 0.074 | 1217 | -27.62 | 0.024 | 863 | FAIL |
| C:B:delay_60s|B_trail40_from_entry | -22.25 | 0.074 | 1217 | -27.66 | 0.024 | 863 | FAIL |
| C:B:delay_60s|C_30min | -22.27 | 0.073 | 1217 | -27.60 | 0.024 | 863 | FAIL |
| C:B:delay_60s|C_1h | -22.27 | 0.073 | 1217 | -27.62 | 0.024 | 863 | FAIL |
| C:B:delay_60s|D_liq30_from_peak | -22.25 | 0.074 | 1217 | -27.67 | 0.024 | 863 | FAIL |
| C:B:delay_60s|D_liq50_from_entry | -22.25 | 0.074 | 1217 | -27.62 | 0.024 | 863 | FAIL |
| C:B:delay_60s|F_comb_p7 | -21.75 | 0.089 | 1217 | -25.15 | 0.109 | 863 | FAIL |
| C:B:delay_60s|QUICK | -21.70 | 0.090 | 1217 | -25.05 | 0.109 | 863 | FAIL |
| C:B:delay_60s|QUICK_SL | -21.71 | 0.090 | 1217 | -25.14 | 0.109 | 863 | FAIL |
| C:B:delay_120s|A_TP10 | -23.84 | 0.022 | 1145 | -31.03 | 0.040 | 770 | FAIL |
| C:B:delay_120s|A_TP25_SL40 | -23.88 | 0.022 | 1145 | -31.09 | 0.040 | 770 | FAIL |
| C:B:delay_120s|A_TP50_SL25 | -23.90 | 0.023 | 1145 | -31.24 | 0.038 | 770 | FAIL |
| C:B:delay_120s|A_TP100_SL25 | -23.94 | 0.022 | 1145 | -31.25 | 0.038 | 770 | FAIL |
| C:B:delay_120s|B_trail25_after2x | -23.97 | 0.020 | 1145 | -32.26 | 0.005 | 770 | FAIL |
| C:B:delay_120s|B_trail40_from_entry | -23.97 | 0.020 | 1145 | -32.31 | 0.005 | 770 | FAIL |
| C:B:delay_120s|C_30min | -23.98 | 0.019 | 1145 | -32.24 | 0.005 | 770 | FAIL |
| C:B:delay_120s|C_1h | -23.99 | 0.019 | 1145 | -32.26 | 0.005 | 770 | FAIL |
| C:B:delay_120s|D_liq30_from_peak | -23.97 | 0.020 | 1145 | -32.31 | 0.005 | 770 | FAIL |
| C:B:delay_120s|D_liq50_from_entry | -23.97 | 0.020 | 1145 | -32.26 | 0.005 | 770 | FAIL |
| C:B:delay_120s|F_comb_p7 | -23.91 | 0.021 | 1145 | -31.09 | 0.040 | 770 | FAIL |
| C:B:delay_120s|QUICK | -23.84 | 0.021 | 1145 | -31.00 | 0.040 | 770 | FAIL |
| C:B:delay_120s|QUICK_SL | -23.85 | 0.021 | 1145 | -31.07 | 0.040 | 770 | FAIL |
| C:B:delay_300s|A_TP10 | -33.75 | 0.001 | 798 | -46.12 | 0.003 | 511 | FAIL |
| C:B:delay_300s|A_TP25_SL40 | -33.76 | 0.001 | 798 | -46.08 | 0.003 | 511 | FAIL |
| C:B:delay_300s|A_TP50_SL25 | -33.75 | 0.001 | 798 | -46.07 | 0.004 | 511 | FAIL |
| C:B:delay_300s|A_TP100_SL25 | -33.75 | 0.001 | 798 | -46.09 | 0.003 | 511 | FAIL |
| C:B:delay_300s|B_trail25_after2x | -33.75 | 0.001 | 798 | -46.09 | 0.003 | 511 | FAIL |
| C:B:delay_300s|B_trail40_from_entry | -33.75 | 0.001 | 798 | -46.09 | 0.003 | 511 | FAIL |
| C:B:delay_300s|C_30min | -33.77 | 0.000 | 798 | -46.06 | 0.003 | 511 | FAIL |
| C:B:delay_300s|C_1h | -33.78 | 0.000 | 798 | -46.09 | 0.003 | 511 | FAIL |
| C:B:delay_300s|D_liq30_from_peak | -33.75 | 0.001 | 798 | -46.09 | 0.003 | 511 | FAIL |
| C:B:delay_300s|D_liq50_from_entry | -33.75 | 0.001 | 798 | -46.09 | 0.003 | 511 | FAIL |
| C:B:delay_300s|F_comb_p7 | -33.77 | 0.000 | 798 | -46.05 | 0.003 | 511 | FAIL |
| C:B:delay_300s|QUICK | -33.77 | 0.000 | 798 | -46.10 | 0.003 | 511 | FAIL |
| C:B:delay_300s|QUICK_SL | -33.77 | 0.000 | 798 | -46.10 | 0.003 | 511 | FAIL |
| C:B:delay_900s|A_TP10 | -44.40 | 0.000 | 512 | -46.81 | 0.000 | 449 | FAIL |
| C:B:delay_900s|A_TP25_SL40 | -44.40 | 0.001 | 512 | -46.81 | 0.000 | 449 | FAIL |
| C:B:delay_900s|A_TP50_SL25 | -44.39 | 0.001 | 512 | -46.81 | 0.000 | 449 | FAIL |
| C:B:delay_900s|A_TP100_SL25 | -44.39 | 0.001 | 512 | -46.81 | 0.000 | 449 | FAIL |
| C:B:delay_900s|B_trail25_after2x | -44.39 | 0.001 | 512 | -46.81 | 0.000 | 449 | FAIL |
| C:B:delay_900s|B_trail40_from_entry | -44.39 | 0.001 | 512 | -46.81 | 0.000 | 449 | FAIL |
| C:B:delay_900s|C_30min | -44.43 | 0.000 | 512 | -46.77 | 0.000 | 449 | FAIL |
| C:B:delay_900s|C_1h | -44.43 | 0.000 | 512 | -46.80 | 0.000 | 449 | FAIL |
| C:B:delay_900s|D_liq30_from_peak | -44.39 | 0.001 | 512 | -46.81 | 0.000 | 449 | FAIL |
| C:B:delay_900s|D_liq50_from_entry | -44.39 | 0.001 | 512 | -46.81 | 0.000 | 449 | FAIL |
| C:B:delay_900s|F_comb_p7 | -44.43 | 0.000 | 512 | -46.77 | 0.000 | 449 | FAIL |
| C:B:delay_900s|QUICK | -44.41 | 0.000 | 512 | -46.77 | 0.000 | 449 | FAIL |
| C:B:delay_900s|QUICK_SL | -44.41 | 0.000 | 512 | -46.77 | 0.000 | 449 | FAIL |
| C:DEVBUY_positive|A_TP10 | -8.01 | 0.283 | 863 | -7.42 | 0.351 | 825 | FAIL |
| C:DEVBUY_positive|A_TP25_SL40 | -8.04 | 0.284 | 863 | -7.51 | 0.348 | 825 | FAIL |
| C:DEVBUY_positive|A_TP50_SL25 | -8.31 | 0.270 | 863 | -7.85 | 0.326 | 825 | FAIL |
| C:DEVBUY_positive|A_TP100_SL25 | -8.37 | 0.268 | 863 | -7.85 | 0.326 | 825 | FAIL |
| C:DEVBUY_positive|B_trail25_after2x | -8.69 | 0.239 | 863 | -10.81 | 0.072 | 825 | FAIL |
| C:DEVBUY_positive|B_trail40_from_entry | -8.69 | 0.239 | 863 | -10.85 | 0.072 | 825 | FAIL |
| C:DEVBUY_positive|C_30min | -8.73 | 0.236 | 863 | -10.81 | 0.072 | 825 | FAIL |
| C:DEVBUY_positive|C_1h | -8.74 | 0.236 | 863 | -10.81 | 0.072 | 825 | FAIL |
| C:DEVBUY_positive|D_liq30_from_peak | -8.69 | 0.239 | 863 | -10.87 | 0.072 | 825 | FAIL |
| C:DEVBUY_positive|D_liq50_from_entry | -8.69 | 0.239 | 863 | -10.81 | 0.072 | 825 | FAIL |
| C:DEVBUY_positive|F_comb_p7 | -8.10 | 0.280 | 863 | -7.58 | 0.346 | 825 | FAIL |
| C:DEVBUY_positive|QUICK | -8.03 | 0.282 | 863 | -7.42 | 0.351 | 825 | FAIL |
| C:DEVBUY_positive|QUICK_SL | -8.06 | 0.281 | 863 | -7.54 | 0.348 | 825 | FAIL |
| C:A:ALL|A_TP10 | -9.63 | 0.175 | 1432 | -8.04 | 0.279 | 1079 | FAIL |
| C:A:ALL|A_TP25_SL40 | -9.66 | 0.175 | 1432 | -8.09 | 0.279 | 1079 | FAIL |
| C:A:ALL|A_TP50_SL25 | -9.76 | 0.173 | 1432 | -8.38 | 0.261 | 1079 | FAIL |
| C:A:ALL|A_TP100_SL25 | -9.93 | 0.161 | 1432 | -8.39 | 0.260 | 1079 | FAIL |
| C:A:ALL|B_trail25_after2x | -10.12 | 0.144 | 1432 | -10.66 | 0.060 | 1079 | FAIL |
| C:A:ALL|B_trail40_from_entry | -10.12 | 0.144 | 1432 | -10.69 | 0.059 | 1079 | FAIL |
| C:A:ALL|C_30min | -10.15 | 0.143 | 1432 | -10.64 | 0.060 | 1079 | FAIL |
| C:A:ALL|C_1h | -10.15 | 0.143 | 1432 | -10.66 | 0.060 | 1079 | FAIL |
| C:A:ALL|D_liq30_from_peak | -10.12 | 0.144 | 1432 | -10.70 | 0.059 | 1079 | FAIL |
| C:A:ALL|D_liq50_from_entry | -10.12 | 0.144 | 1432 | -10.66 | 0.060 | 1079 | FAIL |
| C:A:ALL|F_comb_p7 | -9.70 | 0.173 | 1432 | -8.12 | 0.278 | 1079 | FAIL |
| C:A:ALL|QUICK | -9.64 | 0.174 | 1432 | -8.02 | 0.280 | 1079 | FAIL |
| C:A:ALL|QUICK_SL | -9.65 | 0.174 | 1432 | -8.11 | 0.278 | 1079 | FAIL |
