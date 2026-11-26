# EXPERIMENT_RESULTS.md — Phase 8: Backtesting and Research

**Phase:** 8 of 10 (Backtesting and Research) · **Date:** 2026-11-26 · **Status:** COMPLETE
**Paper-only.** No live trading, no wallet/signing code, no GitHub push (Phase 10).
**Supporting files:** pre-registration `backtesting/PHASE8_PREREGISTRATION.md` (written 2026-11-26 20:01 UTC, before any experiment ran) · harness `backtesting/phase8_experiments.py` (extends Phase 5's `first_block_experiment.py`) · all numbers machine-readable in `backtesting/PHASE8_RESULTS.json` · code-audit and unavailable-strategy detail in `backtesting/PHASE8_AUDIT_NOTES.md`.

---

## 1. Pre-registered experiment definitions (summary)

Recorded in full in `backtesting/PHASE8_PREREGISTRATION.md` **before** execution. Key terms:

- **Data source:** sqlite3 online-backup copy of the live DB, snapshot **2026-11-26 19:59:49 UTC** (`~/workspace/pumpfun-phases/phase8-work/p8_copy.db`; verified: 2,129 tokens, 90,183 feature snapshots, 12,801 market-state snapshots, 109 paper trades at snapshot). The live DB was never written by this phase; the runner was never restarted.
- **Period / population:** 1,998 recorded launches, **2026-11-24 21:17 UTC → 2026-11-26 19:59 UTC** (~46.7 hours — the entire recorded history of the system).
- **Splits:** chronological train 999 / validation 499 / test 500. The test split was never used for any selection; thresholds are the live variants' own values, untuned. Nothing was fitted anywhere.
- **Execution assumptions (Phase 7 verified cost model):** entry 0.0472 SOL (median live fill, Phase 5 convention); bonding-curve simulator with 1.25%/side fee; network cost 0.001505 SOL per entry attempt and per exit leg; exits valued by selling into recorded states (estimated exit value), never at displayed marks; UNMEASURED positions (no recorded post-entry state in the exit window) counted at −100% in headline metrics and reported as their own rate.
- **Feature availability:** decision-time features only. For the corrected-as-of arm, creator features were recomputed per launch with Phase 6's `metrics_as_of(as_of = t0 + 200 ms)`. Stored snapshot reputations were **not** trusted for the corrected arm (they were computed by the pre-Phase-6 leaky code for essentially the whole population).
- **Metrics:** opportunities, eligible, decisions, trades, closed, win rate, avg win, avg loss, expectancy, profit factor, net SOL, max drawdown, unsellable (UNMEASURED) rate, modelled slippage, entry-delay observability, median holding time, MFE, MAE, time-to-peak, regime performance.
- **Market regime:** **no regime label exists in the recorded data — regime performance is NOT AVAILABLE and none was invented.** (A window-to-window difference was observed in walk-forward; it is reported as an observation, not labelled a regime.)
- **Failure conditions (Part 22 gates, per configuration):** ≥30 closed trades · expectancy > 0 after costs · profit factor ≥ 1.20 · max drawdown ≤ 35% · unsellable rate ≤ 10%.
- **UNVALIDATED rule:** any configuration/strategy with < 30 closed trades is marked UNVALIDATED regardless of other metrics.
- **F-13:** verified — neither the Phase 8 nor Phase 5 harness imports `scoring.probability_model`; the placeholder creates, sizes, and vetoes nothing (also pinned by a unit test; import scan recorded in the JSON).

---

## 2. Experiment 1 — Five-configuration comparison (launch_sniper filter ablations)

Test split (500 opportunities), Phase 7 costs:

| Config | Eligible | Closed | Win % | Avg win (SOL) | Avg loss (SOL) | Expectancy | PF | Net SOL | MaxDD % | Unsellable % | Gates |
|---|---|---|---|---|---|---|---|---|---|---|---|
| (1) FULL — current stack | 397 | 379 | 2.37 | +0.0653 | −0.00668 | **−14.74%** | 0.175 | −2.762 | 14.7 | 4.53 | **FAIL** |
| (2) NO-DEPLOYER | 425 | 406 | 2.71 | — | — | −15.76% | 0.168 | −3.162 | 15.8 | 4.47 | **FAIL** |
| (3) NO-FIRST-BLOCK | 472 | 451 | 2.22 | — | — | −14.92% | 0.155 | −3.325 | 14.9 | 4.45 | **FAIL** |
| (4) NO-BUNDLE | 397 | 379 | 2.37 | +0.0653 | −0.00668 | −14.74% | 0.175 | −2.762 | 14.7 | 4.53 | **FAIL** |
| (5) NO-FILTERS (buy everything) | 500 | 478 | 2.51 | — | — | −15.78% | 0.151 | −3.724 | 15.8 | 4.40 | **FAIL** |

(Full metric set per config/split — MFE/MAE, holding times, slippage — in `PHASE8_RESULTS.json`. FULL extras: modelled slippage +1.42% vs seed spot; median holding 1,073 s; mean MFE +5.15%; mean MAE −6.90%; mean time-to-peak 190 s; median first post-entry state delay 124 s = observation cadence. True entry delay remains unobservable — nominal 400 ms only, labelled as such.)

Findings:

- **Every configuration fails exactly the same two gates** — expectancy > 0 and PF ≥ 1.20 — and passes the other three (n, drawdown, unsellable). The filter stack is not the binding constraint; the recorded price paths are (consistent with Phase 7: median MFE −1.40% on live paths, only 6.2% ever above entry).
- **The bundle layer is empirically empty, as pre-registered it might be:** `creator_initial_allocation` is non-null in **0 of 1,998** earliest snapshots (bundle_observations: 7 rows total in the DB). FULL ≡ NO-BUNDLE *exactly* — reported as an equality, not a difference.
- **The first-block layer is not empty** (dev-buy measured on 1,592/1,998 launches): removing it admits 75 more test trades and makes results slightly worse.
- Removing the deployer gate (config 2) admits more trades and loses more — the gate helps marginally on this split but nowhere near profitability.

## 3. Experiment 2 — HEADLINE RERUN: deployer filter with corrected as-of features

**Question (from Phase 6 §9):** Phase 5's Experiment A concluded the deployer-reputation filter made results *worse* (PF 0.15 vs 0.33 unfiltered) — but it used reputation values Phase 6 proved were corrupted by look-ahead leakage (as-of graduation rate wrong at 10.7% of repeat-creator decision points). Does the verdict change with corrected as-of features?

Phase-5-exact treatment (no network costs) for direct comparability with the published verdict:

| Arm | Full population exp. / PF (n) | Test split exp. / PF (n) |
|---|---|---|
| ALL unfiltered | −7.97% / 0.342 (1,998) | −9.49% / 0.241 (500) |
| A — stored (leaky) reputation | −9.39% / 0.191 (1,927) | −8.64% / 0.253 (472) |
| A — **corrected as-of** reputation | −9.45% / 0.188 (1,918) | −8.83% / 0.243 (467) |
| FULL stack, corrected as-of | −9.54% / 0.192 (1,726) | −8.69% / 0.271 (392) |

**VERDICT: Phase 5's conclusion stands.** On the full population the corrected gate is still worse than no filter (−9.45% / PF 0.188 vs −7.97% / 0.342); on the test split it is a wash (PF 0.243 vs 0.241). The leak correction changes the eligible set only slightly (1,918 vs 1,927 launches) and does not rescue the deployer gate. A contributing fact: corrected reputation at decision time is heavily compressed (p50 = p90 = 49.17, max 58.89 over 1,997 launches) — the score barely discriminates at the moment it is used. Under Phase 7 costs, all arms also FAIL Part 22 (PF 0.11–0.22). The Phase 5 result was not a leakage artefact.

**Leak-proof self-test: PASS.** For 25 sampled repeat-creator launches, hypothetical future MIGRATION events and future GRADUATED tokens for their creators were inserted into a scratch copy; every corrected decision-time feature (reputation, sample size, classification, graduation rate) was byte-identical before and after — 0 diffs.

## 4. Experiment 3 — Walk-forward validation

The recorded span is ~46.7 hours, so walk-forward **degenerates to 2 windows** — stated plainly, per the pre-registration. Nothing was fitted in either window (thresholds are the live values).

| Window | FULL exp. / PF | NO-FILTERS exp. / PF |
|---|---|---|
| W1: train 999 → test 499 (2026-11-25 02:43 → 2026-11-26 18:55 UTC) | −15.97% / 0.021 (elig 417, closed 400) | −16.11% / 0.017 (elig 499, closed 481) |
| W2: train 1,498 → test 500 (2026-11-26 18:55 → 19:59 UTC) | −14.74% / 0.175 (elig 397, closed 379) | −15.78% / 0.151 (elig 500, closed 478) |

All five configurations × both windows are in the JSON; **every window/configuration FAILs** on expectancy and PF. Window 1 is markedly worse for every configuration (PF ≈ 0.02) — an observed difference in the recorded data, reported without a regime label (none exists).

## 5. Per-strategy status — the strategies that cannot be backtested

Detail and evidence: `backtesting/PHASE8_AUDIT_NOTES.md` Part 2. Structural fact: `strategy_decisions` stores **no decision-time feature values** for these strategies (only the sniper's slot-0 snapshots exist), so any would-have-triggered reconstruction would require backfilling from later/current state — exactly the look-ahead Phase 6 eliminated. Where a count is NOT COMPUTABLE below, that is the reason.

| Strategy | Recorded decisions | Trades | What CAN be evaluated | Status |
|---|---|---|---|---|
| graduation_dip | 4,960 (1,990 mints): REJECT 3,556 (3,547 on liquidity-UNKNOWN), DSU-WAIT 1,405 (100% of post-Phase-4 decisions), BUY 0 | 0 | Decision coverage/continuity; DSU-reporting correctness; input coverage: liquidity_snapshots 35 rows with locked_pct/burned_pct non-NULL **0/35**; in 90,182 feature snapshots, locked/burned, unique_sell_buy_ratio_5m, sell_pressure_stabilising all **0.00%** | **UNVALIDATED — DATA SOURCE UNAVAILABLE** (lock/burn observation + per-trade sell/buy series never recorded; would-have-triggered NOT COMPUTABLE) |
| momentum_confirmation | 4,961: WAIT 3,636 (2,231 "buyers not increasing" + 1,405 DSU), REJECT 1,325 (1,316 wash-guard vs empty series), BUY 0 | 0 | Coverage as above; `unique_buyers` present in 99.97% of snapshots but **non-zero in 0** (max 0); token_events = CREATE 2,037 + MIGRATION 160, **0 payloads with a trade side**; nearest buildable input is market_observations txns_h1_* aggregates on 35% of rows — not unique buyers, not persisted per-decision | **UNVALIDATED — DATA SOURCE UNAVAILABLE** (per-trade unique-buyer series does not exist) |
| wallet_following | 4,753, all WAIT (3,863 pre-DSU "no activity" + 890 DSU), BUY/REJECT 0 | 0 | Coverage as above; wallets table 0 rows; `wallet_stats_available()` False by construction (no producer exists; runner hard-codes `{}`) | **UNVALIDATED — DATA SOURCE UNAVAILABLE** (no trade stream, no wallet-stats producer; logic is fixture-testable only, which is not validation) |
| hybrid_adaptive (sniper variant family) | 4,961: WAIT 4,272, REJECT 689, BUY 0, DSU 0 (EVALUATING by design) | 0 | deployer_metrics 5,302 rows: max reputation 67.49, **≥70 in 0 rows** (branch (i) gate), ≥60 in 13; branch (ii) inputs are the same absent trade data | **UNVALIDATED** (EVALUATING, degraded: branch (i) unpopulated, branch (ii) data-blocked) |
| launch_sniper — strict variant | REJECT 61,655, BUY 0 | 0 | Corrected as-of reputation over 1,997 launches: min 37.16, p50 49.17, p90 49.17, **max 58.89, n ≥ 60 = 0** | **UNVALIDATED** (zero decision-time-eligible launches by construction — the ≥60 bar is never met at decision time; confirms Phase 5) |
| launch_sniper — dev_buy_zero variant | BUY 16,625 decisions | 5 positions, **all OPEN, 0 closed** | Position accounting only (Phase 7) | **UNVALIDATED** (0 closed trades — no win rate/expectancy/PF exists yet) |
| launch_sniper — balanced variant | BUY 51,504 decisions | 104 positions, 99 closed at Phase 7 (−0.4417 SOL recorded) | Fully backtested above (Experiments 1–3 are this variant's filter stack) | **VALIDATED AS FAILING** — the only strategy with a testable record, and it fails the Part 22 gates in every configuration |

## 6. Backtesting-code audit (summary; full detail in PHASE8_AUDIT_NOTES.md Part 1)

- Core metric formulas in `performance_metrics.py` hand-verified correct (win rate, expectancy, PF, drawdown ordered by exit time). `point_in_time.py` and `walk_forward.py` are point-in-time/chronologically sound; no shuffling anywhere. `experiment_manager.py`'s Part 22 classifier is honest (FAILED is never softened). `state_replay.py` is a sound SOL-native substrate. No backtesting module is dead code, but none has a production caller either — only `analytics/daily_report.py` and `analytics/trade_journal.py` touch the live path.
- **B-1 FIXED:** `state_replay.chronological_splits` used the last event's timestamp as the end-exclusive bound, silently dropping all final-timestamp events into "outside". Bound is now last timestamp + 1µs; regression tests added (`tests/test_phase8_audit_regressions.py`).
- **Documented, not fixed:** B-2 "before-costs" PnL in performance_metrics still deducts entry costs (conservative direction; fix needs a schema change) · B-3 `historical_runner` records a non-closing PARTIAL exit as UNSELLABLE at 0 proceeds, discarding partial proceeds · B-4 `historical_runner.load_events_from_db` feeds USD mark prices as SOL prices and kinds MIGRATION as "trade" (no production caller) · B-5 classifier sample-gate label mismatch · B-6 `first_block_experiment` win-rate/PF definitions differ from `performance_metrics` (closed-only win rate; PF loads UNMEASURED into losses) — **never compare metrics across the two modules** · B-7 (live-path analytics) daily/weekly reports count OPEN trades (net_pnl NULL → 0) as losing trades, deflating reported win rates · B-8 weekly calibration counts BUY decisions, not trades (up to ~21× per trade, the F-63 inflation pattern).

## 7. Gate summary and conclusions

- **Part 22 gates:** all five sniper configurations FAIL (test split, Phase 7 costs) — each passes n ≥ 30 closed, maxDD ≤ 35%, unsellable ≤ 10%, and fails expectancy > 0 and PF ≥ 1.20. All walk-forward windows fail identically. graduation_dip, momentum_confirmation, wallet_following, hybrid_adaptive, strict, and dev_buy_zero are **UNVALIDATED** (no testable sample exists).
- **The deployer-filter question is closed:** with leakage removed and a leak-proof self-test passed, the filter does not help (full population) or is neutral (test split). Phase 5's negative verdict was real.
- **No configuration, filter subset, or exit stack tested in Phases 5–8 has ever cleared the Part 22 gates.** The binding constraint across all evidence is the recorded price paths of newly launched tokens in this environment (median MFE negative; ~94% of paths never trade above entry at observation cadence), compounded by observation cadence (~2 min median to first post-entry state) — not by filter choice, exit choice, or accounting error.
- Nothing in this phase tuned parameters on the test set, claimed profitability from synthetic data, or fabricated feature history for the unavailable strategies.

## 8. Verification (coordinator, first-hand)

- Test suite run by the coordinator on the final tree: **312 passed** (baseline 302; +8 Phase 8 experiment tests, +2 audit regression tests), zero regressions.
- Live runner at phase end: alive, heartbeat ~10 s, **10 open paper positions intact**, providers ok; live DB writes by this phase: none (research ran on the 19:59:49 UTC backup copy; the one additional live closed trade since Phase 7 — 100 closed at phase end vs 99 — is the runner's own live paper activity).
- One coordinated restart: **none required and none performed.**
