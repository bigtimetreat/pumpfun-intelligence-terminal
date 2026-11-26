# EXIT RESEARCH — Phase 7 (Execution & Exits)

**Status:** complete. **Paper-only research** — counterfactual replay on a
read-only copy of the live database (`research/phase7/research.db`); no live
exit rule was changed by this research. Reproducible via
`research/phase7/exit_research.py`; full machine-readable tables (all 31
configurations × both splits × both cohorts, with hold times, drawdowns and
exit-reason counts) in `research/phase7/exit_research_results.json`.
Worker evidence file: `research/phase7/worker_d_exit_research.md`.

## Method and resolution limits (read before any number below)

- **Population:** 1,808 launches with a CREATE event and an earliest feature
  snapshot, each with its recorded `market_state_snapshots` path.
- **Counterfactual entry:** first recorded state at/after launch, 0.0472 SOL,
  priced with the project's own engine (`simulate_buy` / `simulate_sell`,
  1.25%/side curve fee inside the math) plus the constant simulated network
  cost 0.001505 SOL per leg. Every sell is priced by selling into the
  recorded state — never at a displayed mark. A leg simulating to ≤1e-6 SOL
  is **unsellable**: valued at 0 in headline PnL and counted in the
  unsellable rate. Tokens with no post-entry state are **unmeasured**:
  counted at full loss and inside the unsellable rate (`n_unmeasured`
  reported separately in the JSON).
- **RESOLUTION LIMIT — applies to every table:** exits are evaluated **only
  at recorded observation times; no interpolation**. Measured cadence on
  this data is coarser than earlier phases assumed: median first post-entry
  state arrives **297 s** after entry; median gap between observations is
  **301 s**; the median closed counterfactual hold is **3 observations**.
  Most paths simply end, so the dominant exit reason in almost every model
  is end-of-data liquidation at the last recorded state. These results
  measure exit rules *at snapshot resolution on short recorded paths*, not
  continuous trading. Sub-cadence exit precision is unmeasurable here.
- **Split discipline:** chronological by launch time — first 60%
  (n = 1,084) = selection/validation, last 40% (n = 724) = test. The
  combined model F's components were chosen on validation only; test
  numbers were used for no selection. No configuration fell below 30 closed
  trades in any split/cohort (min closed = 535), so no UNVALIDATED markings
  were required.

## The bound: what any exit model could have captured (MFE/MAE)

On 1,693 measurable paths (spot vs entry, observation resolution):

| Quantile | MFE % | MAE % |
|---|---|---|
| p5 | −1.40 | −78.84 |
| p25 | −1.40 | −1.40 |
| median | **−1.40** | **−1.40** |
| p75 | −1.40 | −1.40 |
| p95 | +7.72 | −1.38 |

Only **6.2%** of paths ever trade above entry at a recorded observation;
**4.5%** ever reach +10%; **1.7%** ever reach +100% (2×). The median path's
maximum favourable excursion is **−1.40%** — the typical recorded path never
exceeds its entry price at all (the −1.40% plateau is the launch-state
reconstruction level, the same artefact family as F-62). This reproduces
and widens Phase 5's live-trade finding (peaks ≈ −1.1%): **at recorded
resolution there is almost no upside for any exit rule to capture** —
exit-model differences are second-order versus this bound. The p5 MAE of
−78.8% shows a minority of paths do collapse, which is where stop-losses
earn their (small) differences.

## Headline comparison — TEST split (last 40%, all tokens, n = 724, closed 656)

| Configuration | Expectancy % | Expectancy SOL | PF | Win % | Unsellable % |
|---|---|---|---|---|---|
| **Live reference (actual live trades, reconciled)** | **−9.93** | **−0.004689** | **0.00** | **0.0** | — |
| A — owner quick-exit: TP +10% | **−14.67** | −0.006924 | 0.210 | 3.7 | 9.4 |
| A — best test grid (TP+25 / SL−40) | −17.72 | −0.008363 | 0.179 | 2.9 | 9.4 |
| B — trailing 25/40/50% armed after 2× | −16.92 | −0.007988 | 0.106 | 0.9 | 9.4 |
| B / F — creator_baseline (live stack shape) | −19.46 | −0.009188 | 0.115 | 1.7 | 9.4 |
| B — trailing from entry (25%) | −20.12 | −0.009498 | 0.091 | 0.9 | 9.4 |
| C — 30 min (**owner quick-exit horizon**) | −16.85 | −0.007954 | 0.106 | 0.9 | 9.4 |
| C — 1h / 3h live shape / 6h / 24h (identical) | −16.85 | −0.007954 | 0.106 | 0.9 | 9.4 |
| D — liquidity −30% from entry/peak | −19.71 | −0.009304 | 0.092 | 0.9 | 9.4 |
| D — liquidity −50% | −19.07 | −0.009002 | 0.095 | 0.9 | 9.4 |
| F — combined (best-on-validation) | −18.03 | −0.008511 | 0.176 | 2.9 | 9.4 |

## Per-model findings

- **A — Fixed take-profit / stop-loss.** Wider stops and lower targets lose
  less; the entire grid is negative on test (−17.7% to −19.5%). **Owner
  quick-exit: TP +10%** (the owner's 2026-11-24 hypothesis) is the best A
  configuration on test (−14.67%, PF 0.210) — but it fires on only 24 of
  656 closed test trades; the rest end at end-of-data. On validation it
  looked genuinely good (+8.66%, PF 1.585). That did **not** survive
  out-of-sample.
- **B — Trailing stop.** Trailing from entry is the worst family (it exits
  into the −1.4% plateau immediately). Arming after 2× barely matters — 2×
  is reached on ~1% of paths, and all three trail widths give identical
  test results. `creator_baseline` (SL −25%, sell-half at 2×, 40% trailing
  on the remainder) = −19.46% on test; its 2× partial leg fired on only 5
  test paths.
- **C — Time-based exit.** All horizons give **identical** test results:
  recorded paths are so short and sparse that the first observation
  at/after 30 min is usually already the last recorded state. The 30-min
  **owner quick-exit horizon**, 1h, the 3h/<+5% live shape, 6h and 24h
  collapse to the same trades. The time dimension is effectively
  unmeasurable beyond ~30 min on this data.
- **D — Liquidity deterioration. MEASURABLE** (snapshots carry
  `virtual_sol` / `sol_reserve`; implemented from recorded reserves only,
  no price substitution) — and among the worst families on test
  (−19.1% to −19.7%): at this cadence, reserve drops lag the price
  collapse.
- **E — Creator/insider selling warning. DATA UNAVAILABLE.** The recorded
  data contains **zero** sell/trade events: `token_events` holds only
  CREATE (1,846) and MIGRATION (140). No creator/insider sell signal
  exists to replay, and no price-drop rule was relabelled as E. (Live-side
  disposition matches: see EXECUTION_AUDIT.md, F-09.)
- **F — Combined.** The live stack = −19.46% on test. The
  validation-selected combined stack (SL−40% / trail 25% after 2× /
  TP+25% / 30-min cap) = −18.03% on test — better than the live stack but
  still deeply negative, and its validation performance (+2.52%,
  PF 1.121) did not hold out-of-sample.

## Cohort: dev-buy-positive (test n = 592, closed 535)

Same ordering, marginally less bad: owner quick-exit TP +10% again best
(−14.18%, PF 0.251, win 4.3%); creator_baseline −19.92%; combined −18.18%.
The dev-buy-positive filter — the one cohort Phase 5 found had real upside
(MFE +7.4% in the live sample) — does **not** rescue any exit model on the
test split.

## Validation → test regime break (the central caution)

On the validation split, several configurations were *positive*: owner
quick-exit +8.66% (PF 1.585), C 30-min +2.79%, combined +2.52%,
creator_baseline +0.45%. On the untouched test split **every**
configuration sits between −14.7% and −20.1%. Any "best exit model" claim
fitted on the earlier period would have been a selection artefact. In the
test period only ~3–4% of paths ever reach even +10% at a recorded
observation.

## Verdict

**Nothing beat the live reference out-of-sample, and no tested exit model
turns this population profitable at recorded resolution.** The live
record's fills-derived expectancy is −9.93% of stake per trade (0 wins in
99, PF 0.0 — a different, sniper-selected population, so the comparison is
indicative, not like-for-like), and every counterfactual configuration on
the test split is worse, the owner quick-exit TP +10% least so at −14.67%.
The binding constraint is the recorded paths themselves (median MFE
−1.40%), not the exit rule. **Proposal consequence:** no live exit-model
replacement is justified by this research; adopting any of these
configurations live would be tuning to a validation period that the test
split refutes. If exit behaviour is ever revisited, the prerequisite is
denser observation (a real trades feed), not a different rule on this
data.
