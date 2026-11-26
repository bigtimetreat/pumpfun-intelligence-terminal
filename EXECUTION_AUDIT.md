# EXECUTION AUDIT — Phase 7 (Execution & Exits)

**Status:** complete. **Paper-only** — no wallet, signing, or live-trading
code exists or was added. Worker evidence files:
`research/phase7/worker_a_math_fees.md` (items 1–8),
`research/phase7/worker_b_executor.md` (engine fixes, F-63),
`research/phase7/worker_d_reconciliation.md` (item 14). Exit-model
comparison: `EXIT_RESEARCH.md`.

**Tests:** 253 passed (Phase 6 baseline) → **302 passed** after Phase 7
(37 new math/fees tests, 12 new executor tests), zero regressions,
coordinator-run on the final tree.

**Live deployment:** one coordinated restart 2026-11-26 ~19:46 UTC loaded
the new code and ran the F-63 migration at startup (outcome in §4).
Post-restart health verified: service active, heartbeat ~8 s, all three
providers ok, open positions intact (§4).

---

## 1. The 14 verification items

| # | Item | Verdict |
|---|---|---|
| 1 | Bonding-curve integer math | **Correct-within-tolerance** (float sim; divergence quantified, immaterial) |
| 2 | PumpSwap pool calculations | **Correct** vs the 3 verified anchors; unverified range handled conservatively |
| 3 | Protocol fees (0.95%) | **Correct** |
| 4 | Creator fees (0.30%) | **Correct** |
| 5 | Platform fees | **Correctly not applied** — direct-program assumption, documented |
| 6 | Priority fees | **Stated-assumption model** — flat simulated constants, labelled; one asymmetry → proposal P1 |
| 7 | Slippage | **Correct** |
| 8 | Price impact | **Correct**, incl. partial-fill and oversell edges |
| 9 | Simulated landing delay | **Machinery correct, NO-OP live** — now reported as such |
| 10 | Failed fills | **Paths correct; probabilistic failure model OFF** — now reported OFF; decision: stays off (§3) |
| 11 | Available exit liquidity | **Fixed** — computed all along, now actually used by exit evaluation (F-33) |
| 12 | Unsellable positions | **Correct** — flagged, stay open, headline value 0 |
| 13 | Position accounting | **Fixed** — F-07, F-10, F-35, F-63 (§2, §4) |
| 14 | Net PnL reconciliation | **Fully explained** — 84/99 exact; 15 deltas of exactly −0.001505 SOL, mechanism identified (§5) |

### Item detail

**1. Bonding-curve math.** The simulator uses float constant-product math,
not the on-chain program's integer lamport math. Verified against an exact
Fraction reference (agreement to rel. ≤5e-14 across 0.01–10 SOL buys and
1–100% sells) and against an integer floor-rounding reference: divergence
≤1 token base unit on buys, ≤1.3 lamports on sells — <1e-7 relative at the
project's ~0.047 SOL position size. Immaterial. One note: the exact
graduation requirement is 85.005359 SOL of net buying; the coded 85.005
is the research report's rounded figure. The primary graduation trigger
is `real_tokens_remaining <= 0` (exact); the SOL check is secondary and
can fire ≤0.00036 SOL early. Documented, not changed.

**2. PumpSwap.** Constant-product on real reserves; fee tiers encode
exactly the 3 verified anchors (0–420 SOL mcap → 1.25%; ≥420 → 1.20%;
≥98,240 → 0.30%; splits match the verified table). The unverified
1,470–98,240 range holds the last verified 1.20% — an upper bound that
overstates rather than understates fees. Nothing invented; pinned by
tests.

**3–4. Protocol / creator fees.** Constants 0.95% + 0.30% sum exactly to
the 1.25%/side curve fee. A full simulator round trip restores virtual SOL
to exactly 30.0, proving the fee is charged exactly once per side on both
venues — no double-charge, no missing charge. The executor's use of
`cost_breakdown` discards the venue component and applies only network
costs on top of the simulator's fee (verified read-only,
`paper_executor.py`) — no double-count.

**5. Platform fee.** The +0.45% app platform fee (0.40% with referral)
applies only to app/web/mobile-routed trades. This engine simulates
direct-program execution, so the fee is **not** applied; the decision is
documented in `execution/transaction_costs.py` and the fee is absent from
all project source (verified). If the owner ever wants app-route
semantics, it is a one-constant change — not made.

**6. Priority fees.** Modelled as flat simulated constants (priority
0.0005 + tip 0.0010 + base 0.000005 = **0.001505 SOL per attempt**),
labelled SIMULATED everywhere they surface. This is a stated assumption,
not a measurement — real priority fees are auction-priced per block and
cannot be known to a paper engine. Asymmetry found: among failure paths,
only the RNG landing-failure path charges network costs; priced-FAILED,
below-min-fill, and unsellable-exit failures charge 0. → Proposal P1 (§6).

**7. Slippage.** Computed against decision-time spot symmetrically for
BUY and SELL in the fill engine; with decision state == landing state it
equals the simulators' price-impact figure to 1e-9.

**8. Price impact.** Both simulators use pre-trade spot. Edges verified:
zero/negative trades are no-ops; the curve partial-fill path's
`net_needed` recomputation is exact vs the Fraction reference; oversell
is bounded by the reserve asymptote (gross-out floor holds). One
state-model note: an oversell can push `real_tokens_remaining` above the
793.1M launch figure — unreachable via the executor; documented, not
changed.

**9. Simulated landing delay.** The repricing machinery is real and
test-proven (intervening trades reprice the fill at landing state). Live
it is a **NO-OP**: the live state provider supplies no intervening trades
and ignores `at_time`, so decision and landing states are identical. This
is a data-source limitation, not an engine bug — and it is now *reported*
as NO-OP in every published snapshot (`runner_status.execution.
landing_repricing`, verified live §4) instead of silently implying the
900 ms landing cost is modelled.

**10. Failed fills.** Deterministic failure paths fire correctly
(insufficient liquidity, stale/missing state, unsellable exit,
below-min-fill, duplicate position). The probabilistic landing-failure
model exists but its rate is 0 and was never configured live. Decision:
it **stays OFF** — no defensible rate can be derived from available data,
and inventing one would fabricate precision. It is now reported as OFF in
every snapshot (`runner_status.execution.failure_model`).

**11. Exit liquidity.** `PaperExecutor.valuation()` computes the
full-position estimated exit value through the simulator (net of own-size
impact and exit fees) — but before this phase the runner never called it
for exit decisions (F-33). Fixed: see §2.

**12. Unsellable positions.** A full-exit simulation returning ≤ dust
(1e-6 SOL) flags the position unsellable; it stays open and is valued at
0 in headline accounting. Correct as designed; the counterfactual
population's unsellable rate is 9.4% (EXIT_RESEARCH.md).

**13. Position accounting.** Four defects fixed — F-07, F-10, F-35, F-63
(§2, §4) — plus one latent bug the F-33 regression test exposed
(closed-position removal was nested under the `db_trade_id` check; now
unconditional).

**14. Reconciliation.** §5.

---

## 2. Confirmed-bug fixes in the live engine

All fixes carry regression tests in `tests/test_phase7_executor.py`
(12 new tests). Recorded history was never rewritten by any fix.

- **F-07 — Partial-exit PnL recorded wrong.** At final close the trade's
  `net_pnl_sol` was written as final-leg proceeds − remaining basis
  share, omitting every earlier partial leg (the ledger was credited
  correctly; the trade record was not). `PositionState` now accumulates
  realized proceeds and realized basis across all sell legs; at close,
  `net_pnl = total proceeds − total original basis`.
  Test: `test_partial_exit_pnl_includes_all_legs`.
  (Live impact: none yet — the live record contains zero partial exits;
  see §5. The bug was latent and is now fixed before its first live
  occurrence.)
- **F-08 — `sold_half_at_2x` set before execution.** `ExitManager.
  evaluate()` mutated the flag while deciding; a failed 50% sale was
  never retried and the trailing stop armed as if it had happened.
  `evaluate()` no longer sets the flag; a confirm step
  (`confirm_partial_exit`, executor-persisted) runs only after a
  FILLED/PARTIAL exit result, wired into the runner's exit path.
  Tests: `test_sold_half_flag_only_after_confirmed_fill`,
  `test_partial_exit_confirm_persists_flag`. (One pre-existing test had
  encoded the buggy semantics and was updated to the confirm-step
  contract.)
- **F-09 — Signal exits dead.** The runner passed `signals={}`
  unconditionally, so dev-selling / insider-selling /
  liquidity-deterioration exits could never fire. Disposition after
  checking every candidate source against the live DB: **all three are
  DATA UNAVAILABLE, none wired** — `token_events` holds only CREATE
  (1,851) + MIGRATION (140) rows (zero sell/trade events exist to detect
  dev or insider selling from); `bundle_observations.
  insider_sell_pressure` is NULL everywhere; liquidity_snapshots (30
  sparse rows) hold no per-mint trajectory, and market-state snapshots
  are reconstructed model state, not observed liquidity. No signal is
  fabricated. The per-signal status and reason are published in every
  snapshot (`runner_status.exit_signals`, verified live §4). Model E of
  the exit research is DATA UNAVAILABLE for the same reason
  (EXIT_RESEARCH.md).
- **F-10 — Bankroll ledger never rebuilt on restart.** `balance()`
  derived only from the in-memory ledger, so every restart reset each
  strategy to 10 SOL, inflated sizing capital, and reset the
  account-loss halt input. `rebuild_ledger()` now replays fills joined
  to orders at startup (buy: −(price×qty + network); sell: price×qty −
  network). The reconstruction is exact because the network cost is the
  deterministic constant 0.001505 SOL; stated tolerance 1e-6 (float
  summation only). Named gap: failed-attempt network charges have no
  fill row — none exist live (failure rate 0). Test:
  `test_ledger_rebuilt_on_restart_reconciles`.
- **F-35 — Restart reset exit bookkeeping.** Restored positions got
  peak = entry, `sold_half_at_2x = False`, and a cost basis that dropped
  entry network costs. Exit bookkeeping is now persisted: additive
  nullable columns `peak_price` / `sold_half_at_2x` / `cost_basis_sol`
  on `paper_positions` (idempotent migration), written at buy / sell /
  peak-move / confirm, restored at startup. Pre-existing rows carry
  NULLs; the restore rule for NULL is the old behaviour (peak = entry,
  sold_half = False, basis = entry × quantity) — a documented
  approximation, nothing backfilled or invented. This approximation is
  exactly the source of the 15 reconciliation deltas in §5. Test:
  `test_exit_bookkeeping_survives_restart`.
- **F-33 — Exit triggers fired on mark, not exit value.** The runner
  passed spot price to the exit manager; TP/SL/trailing therefore
  ignored own-size impact and exit fees (Phase 1 observed a −25% stop
  realising −70.4%). Exit evaluation now uses `valuation()`'s estimated
  exit price per token; the mark price is still recorded in journal
  notes. Test: `test_exit_triggers_use_estimated_exit_price` (spot at
  2.1× but exit value ~1.41× → no TP; spot −20% but exit value ~−46% →
  SL fires).
- **F-34 — No staleness gate; coverage hole.** The exit sweep only
  re-evaluated positions aged ≥3h, and missing state was skipped with
  only a log line — a young position whose mint stopped being observed
  received no exit checks at all, silently. Now: the sweep evaluates
  **all** open positions regardless of age; staleness (>120 s or missing
  state) is persisted on the position row (`exit_stale`,
  `exit_stale_at`, `exit_stale_age_seconds`) and mirrored in the status
  snapshot; the time exit still fires on stale data with the staleness
  recorded in the journal — a position can no longer be silently
  un-exitable. Open positions continue to receive priority observations
  (the round-3 `HistoricalCollector.priority_mints`, keyed off OPEN DB
  rows, verified intact and unaffected by F-63 keying). Test:
  `test_exit_sweep_covers_young_position_and_flags_stale`.
- **F-15 — Exit parameters in `risk_limits.yaml` were decorative.** The
  runner constructed `ExitManager()` with no arguments; code constants
  governed. The YAML is now wired in via `exit_params_from_limits()`
  (including the +25 → −25.0 stop-loss sign conversion). Test:
  `test_exit_params_from_limits_yaml`.
- **F-37 — Migration fee never deducted.** `MIGRATION_FEE_SOL = 0.015`
  was defined but used nowhere. It is not a per-trade charge: on-chain it
  is deducted from the curve before SOL moves to the PumpSwap pool.
  `runner/market_state.py::seed_graduated` now seeds the pool with
  `net_sol_bought − 0.015`. Effect is immaterial at our sizes (pool
  depth was overstated by 0.0176%) but the seeding is now correct.

---

## 3. Fee- and model-decisions taken (documented, per spec)

- **Curve fee:** 1.25%/side (0.95% protocol + 0.30% creator), charged on
  the SOL input for buys and the SOL output for sells — the convention
  documented in `bonding_curve_simulator.py` and applied consistently.
- **Platform fee:** not applied (direct-program assumption; §1 item 5).
- **PumpSwap tiers:** only the 3 verified anchors; the unverified range
  holds the last verified rate (conservative overstatement).
- **Priority fees:** flat simulated constants totalling 0.001505 SOL per
  attempt, labelled simulated (§1 item 6).
- **Landing-failure model:** OFF, and reported OFF (§1 item 10).
- **Landing repricing:** machinery on, live NO-OP for lack of an
  intervening-trades source, and reported NO-OP (§1 item 9).

---

## 4. F-63 — Variant-independent portfolios, and the live migration

**Before:** the three sniper variants (balanced / strict / dev_buy_zero)
shared one `strategy_id`, one bankroll ledger, and one 5-position cap
keyed `(strategy, mint)` — 54,569 BUY decisions collapsed into ~104 fills,
and the "identical bankroll per strategy for fair comparison" design did
not hold within the sniper.

**Now:** portfolios are keyed `(strategy, variant)` end to end —
`Order.variant` is threaded from the strategy decision through sizing,
portfolio limits, and the executor; each portfolio has its own 10 SOL
paper bankroll, ledger, position keys, position cap, and daily-loss
accounting. Tests: `test_variant_portfolios_are_independent`,
`test_legacy_migration_reconciles`.

**Migration rule (runs at startup; recorded history never rewritten):**
each existing trade/position is attributed by, in order — (1) a recorded
variant column, (2) `trade_journal.entry_context.variant`, (3) lot
timing / single-variant match, (4) the documented legacy key
`launch_sniper:legacy`, whose ledger is seeded from its own recorded
fills. Attribution only partitions the same fills, so portfolio balances
sum exactly to the pre-migration executor balance.

**Live outcome (validated on a DB copy pre-restart, then executed at the
2026-11-26 ~19:46 UTC restart):**
- 104/104 trades and 104/104 positions attributed to **balanced**;
  0 strict, 0 dev_buy_zero, 0 legacy.
- The 5 pre-existing open positions (ids 98, 99, 100, 103, 104) restored
  open and exitable under `launch_sniper:balanced`, opened_at and
  quantities unchanged; the balanced portfolio balance after rebuild is
  **9.29204060054276 SOL**, matching an independent fill replay to the
  last digit. (It differs from recorded closed-PnL arithmetic by exactly
  15 × 0.001505 SOL — the §5 cohort; those rows were not rewritten.)
- The fix is live-visible: within the restart's backlog reprocessing,
  **dev_buy_zero opened its first 5 positions ever** (ids 105–109,
  stamped with their original decision times 19:41–19:43 UTC) under its
  own cap and bankroll — fills the shared cap had previously crowded
  out. Strict remains at 0 fills, consistent with Phase 5 (its
  reputation gate is unreachable at decision time; an entry-logic
  matter, not an execution one).
- Post-restart snapshot (generated 2026-11-26T19:50:42Z) carries
  `runner_status` with `failure_model: "OFF"`,
  `landing_repricing: "NO-OP (no intervening-trades source)"`, and
  `exit_signals` marking dev_selling and insider_selling **DATA
  UNAVAILABLE** with reasons — verified end-to-end in the published
  snapshot, not only in unit tests.

---

## 5. Item 14 — Net PnL reconciliation

Identity (verified on all 203 fills: implied venue fee + the constant
0.001505 network reproduces every stored `fee_sol`, max error 4.3e-19 —
`fee_sol` itself stores venue + network lumped and is not decomposable
from storage alone):

`PnL_fills = Σ_sell(price×qty − 0.001505) − Σ_buy(price×qty + 0.001505)`

- **99 closed trades** (unchanged since Phase 5), **0 wins** on either
  basis.
- **84 reconcile exactly** (≤1e-9). **15 have deltas, every one exactly
  −0.001505 SOL** — one network constant each.
- Σ recorded `net_pnl_sol` = **−0.441655 SOL** (matches Phase 5's
  −0.4417); Σ fills-derived = **−0.464230 SOL**. Recorded PnL overstates
  by exactly 15 × 0.001505 = **0.022575 SOL**. **Zero unexplained
  deltas.**
- Mechanism, confirmed in code and cohort: the 15 are restart-restored
  trades whose cost basis was rebuilt by the old `_restore_positions`
  as entry_price × quantity, dropping the entry network cost (the old
  docstring admitted the approximation). This is the F-10/F-35 family —
  **not** F-07: the count of closed trades with more than one sell fill
  is **0**, so F-07 was latent for the live record and the fixed code
  prevents its first occurrence from being mis-recorded.
- The 15 historical rows were **not rewritten**; the gap is documented
  here and cannot recur (F-10/F-35 fixes persist basis and rebuild the
  ledger exactly).
- Open positions: fills net quantity equals recorded quantity exactly
  (delta 0.0) for all 5 pre-restart positions.
- F-62 scale check: only 39 distinct entry prices across the 99 closed
  trades; the launch-constant entry 2.835689734311077e-08 appears in
  26/99 and the constant exit 2.7652405674742335e-08 in 25/99 — the
  recorded fills are still priced from launch-constant reconstructed
  states. That is an ingestion/data limitation (Phases 3/5), not an
  accounting error; it bounds how executable the recorded PnL can be
  read as, in both directions.

---

## 6. Proposals (not implemented — owner's call)

- **P1 — Network-cost symmetry on failure paths.** Charge the 0.001505
  SOL simulated network cost on priced-FAILED / below-min-fill /
  unsellable-exit failures (which represent landed-but-failed attempts),
  as the RNG landing-failure path already does. Effect per occurrence is
  one network constant; the change alters live PnL behaviour, so it is
  proposed, not made.
- **P2 — No live exit-model replacement.** EXIT_RESEARCH.md tested six
  exit models counterfactually: every configuration is negative on the
  untouched test split, including the validation-selected combined model
  and the owner's quick-exit configuration. Adopting any of them live
  would be tuning to a refuted validation period. The live
  creator_baseline stack stays until denser observation data (a real
  trades feed) makes exit behaviour measurable at finer resolution.

## 7. Known remaining limitations

- Landing repricing remains NO-OP live until an intervening-trades
  source exists on free data (DATA SOURCE LIMITATION, Phases 3/5).
- Exit evaluation resolution is bounded by observation cadence (median
  first post-entry state 297 s on the research copy) — F-34 guarantees
  evaluation and honest staleness flags, not finer data.
- Startup backlog reprocessing (~33 min degraded window after a
  restart, F-18, deferred in Phase 2) was observed again at this
  phase's restart; positions and exits were covered throughout by the
  F-34 sweep once the runner was up.
