# Phase 7 — Worker D, Part 2: Exit Model Research (EXIT_RESEARCH evidence base)

**Source:** read-only copy `research/phase7/research.db`. Script: `research/phase7/exit_research.py` (reproducible). Machine-readable tables: `research/phase7/exit_research_results.json`.

## Method

- **Population:** 1,808 launches with a CREATE event (`token_events.observed_at` = launch time, the Phase 5 definition) and an earliest `feature_snapshots` row, each with its recorded `market_state_snapshots` path (seed/launch row excluded). Cohort field `dev_buy_pct` is taken from that earliest feature snapshot, exactly as in `backtesting/first_block_experiment.py` (`DEVBUY_positive` = `dev_buy_pct` measured and > 0; n = 1,170).
- **Counterfactual entry:** at the **first recorded state at/after launch** (Phase 5 `first_observed` bracket), 0.0472 SOL, priced with the project's own engine (`execution/bonding_curve_simulator.simulate_buy` / `pumpswap_simulator.simulate_buy`; 1.25%/side curve fee inside the math) plus the constant simulated network cost 0.001505 SOL per transaction leg (`execution/transaction_costs.py`). Every sell leg is priced by selling into the recorded state (`simulate_sell`), never at a displayed mark, and pays its own network cost. A leg whose exit simulates to ≤ 1e-6 SOL is **unsellable**: valued at 0 in headline PnL and counted in the unsellable rate. Tokens with no post-entry recorded state are **unmeasured**: counted at full loss (−stake − entry network) and inside the unsellable rate, with `n_unmeasured` reported separately.
- **RESOLUTION LIMIT — applies to every table below:** exits are evaluated **only at recorded observation times; no interpolation**. The recorded cadence is sparse: median first post-entry state arrives **297 s** after launch and the median gap between observations is **301 s** (the ~150 s / ~90 s figures in the task brief do not match this DB copy; measured values are reported instead). Median closed counterfactual hold is only **3 observations**. Most paths simply end (median recorded path is short), so the dominant exit reason in almost every model is `end_of_data` liquidation at the last recorded state — these results measure exit rules *at snapshot resolution on short recorded paths*, not continuous trading.
- **Split discipline:** chronological by launch time — first 60% (n = 1,084) = selection/validation, last 40% (n = 724) = test. `F_combined_best_on_validation` components were chosen on the validation split only (best A: TP+25%/SL−40%; best B: trail 25% after 2x; best C: 30 min cap → combined stack SL−40% / trail 25% / TP+25% / 30 min cap). Test numbers were not used for any selection. Configurations with < 30 closed counterfactual trades in a split are marked UNVALIDATED — **no configuration in either cohort or split fell below that bar** (min closed = 535), so no UNVALIDATED markings were needed in the tables.

## MFE/MAE bounds — what any exit model could have captured

On 1,693 measurable paths (spot vs entry price, observation resolution):

| Quantile | MFE % | MAE % |
|---|---|---|
| p5 | −1.40 | −78.84 |
| p25 | −1.40 | −1.40 |
| median | **−1.40** | **−1.40** |
| p75 | −1.40 | −1.40 |
| p95 | +7.72 | −1.38 |

Only **6.2%** of paths ever trade above entry at a recorded observation; **4.5%** ever reach +10%; **1.7%** ever reach +100% (2x). The median path's maximum favourable excursion is **−1.40%** — i.e. the typical recorded path *never exceeds its entry price at all* (the −1.40% plateau is the launch-state reconstruction level, the same artefact family as F-62). This reproduces and widens Phase 5's live-trade finding (peaks ≈ −1.1%): **at recorded resolution there is almost no upside for any exit rule to capture** — exit-model differences are second-order versus this bound. The p5 MAE of −78.8% shows a minority of paths do collapse, which is where stop-losses earn their (small) differences.

## Headline comparison — TEST split (last 40%, ALL cohort, n = 724, closed 656)

Resolution limit applies: exits only at recorded observation times, no interpolation.

| Configuration | Expectancy % | Expectancy SOL | PF | Win % (closed) | Unsellable % |
|---|---|---|---|---|---|
| **Live reference (actual live trades, Part 1)** | **−9.93** | **−0.004689** | **0.00** | **0.0** | — |
| A owner quick-exit: TP +10% | **−14.67** | −0.006924 | 0.210 | 3.7 | 9.4 |
| A best test grid (TP+25/SL−40) | −17.72 | −0.008363 | 0.179 | 2.9 | 9.4 |
| B trail 25/40/50% after 2x | −16.92 | −0.007988 | 0.106 | 0.9 | 9.4 |
| B creator_baseline | −19.46 | −0.009188 | 0.115 | 1.7 | 9.4 |
| B trailing from entry (25%) | −20.12 | −0.009498 | 0.091 | 0.9 | 9.4 |
| C 30 min (owner quick-exit horizon) | −16.85 | −0.007954 | 0.106 | 0.9 | 9.4 |
| C 1h / 3h live shape / 6h / 24h (identical) | −16.85 | −0.007954 | 0.106 | 0.9 | 9.4 |
| D liquidity −30% from entry/peak | −19.71 | −0.009304 | 0.092 | 0.9 | 9.4 |
| D liquidity −50% | −19.07 | −0.009002 | 0.095 | 0.9 | 9.4 |
| F live creator_baseline stack | −19.46 | −0.009188 | 0.115 | 1.7 | 9.4 |
| F combined (best-on-validation) | −18.03 | −0.008511 | 0.176 | 2.9 | 9.4 |

(Full 31-configuration tables per split and cohort, with hold times in observations and seconds, max drawdown, and exit-reason counts, are in `exit_research_results.json`.)

## Per-model findings

- **A (fixed TP/SL grid):** Wider stops and lower targets lose less; the whole grid is negative on test (−17.7% to −19.5%). **Owner quick-exit: TP +10%** is the best A configuration on test (−14.67%, PF 0.210) — it fires on only 24 of 656 closed test trades, the rest end at end-of-data. On validation it looked genuinely good (+8.66%, PF 1.585) — that did **not** survive out-of-sample.
- **B (trailing / creator_baseline):** Trailing from entry is the worst family (exits into the −1.4% plateau immediately). Arming after 2x barely matters (2x is reached on ~1% of paths; all three trail widths give identical test results). `creator_baseline` (SL−25%, sell-half at 2x, 40% trailing) = −19.46% on test; its 2x partial leg fired on only 5 test paths.
- **C (time exits):** All horizons give **identical** test results — recorded paths are so short/sparse that the first observation at/after 30 min is usually already the last recorded state, so 30 min, 1h, the 3h/<+5% live shape, 6h and 24h collapse to the same trades. The time dimension is effectively unmeasurable beyond ~30 min on this data.
- **D (liquidity deterioration): MEASURABLE** — snapshots carry `virtual_sol` (curve) and `sol_reserve` (pumpswap), so D was implemented from recorded reserves only, no price substitution. It is among the worst families on test (−19.1% to −19.7%): reserve drops lag the price collapse at this cadence.
- **E (creator/insider selling warning): DATA UNAVAILABLE.** The DB copy stores **zero** sell/trade events: `token_events` contains only CREATE (1,846) and MIGRATION (140). No creator/insider sell signal exists to replay, and no price-drop rule was relabelled as E.
- **F (combined):** The live stack (F_live_creator_baseline_stack) = −19.46% on test. The validation-selected combined stack = −18.03% on test — better than the live stack but still deeply negative, and its validation performance (+2.52%, PF 1.121) did not hold out-of-sample.

## Cohort findings (dev-buy-positive, test n = 592, closed 535)

Same ordering, marginally less bad: owner quick-exit TP +10% is again best (−14.18%, PF 0.251, win 4.3%); creator_baseline −19.92%; combined −18.18%. The dev-buy-positive filter does **not** rescue any exit model on the test split. (Validation-split cohort numbers are in the JSON; the same validation→test sign flip occurs there.)

## Validation → test regime break (the central caution)

On the validation split (first 60% of launches), several configurations were *positive*: owner quick-exit +8.66% (PF 1.585), C 30 min +2.79%, combined +2.52%, creator_baseline +0.45%. On the untouched test split **every** configuration is between −14.7% and −20.1%. Any "best exit model" claim fitted on the earlier period would have been a selection artefact. This mirrors the MFE bound: in the test period only ~3–4% of paths ever reach even +10% at a recorded observation.

## Verdict vs the live reference

**Nothing beat the live reference out-of-sample.** The live record's fills-derived expectancy is −9.93% of stake per trade (0 wins in 99, PF 0.0 — a different, sniper-selected population, so the comparison is indicative, not like-for-like), and every counterfactual configuration on the test split is worse (−14.7% at best, the owner quick-exit TP +10%). No exit model tested turns this population profitable at recorded resolution; the binding constraint is the paths themselves (median MFE −1.40%), not the exit rule.
