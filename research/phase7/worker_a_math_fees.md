# Phase 7 — Worker A: Math & Fee Layer Verification (Items 1–8 + F-37)

Scope: `execution/bonding_curve_simulator.py`, `execution/pumpswap_simulator.py`,
`execution/transaction_costs.py`, `execution/price_impact.py` (verified + tests).
`execution/paper_executor.py` and `execution/fill_engine.py` were read only.
Protocol facts from
`~/workspace/research_notes/pumpfun-sniper-framework-research-20261124-1644/report.md` §1
(fee table lines 37–46).

**Headline: no proven bug was found in the four in-scope files, so no
production code was changed.** All verification is encoded in the new test
file `tests/test_phase7_math.py` (37 tests, all passing; `tests/test_execution.py`
15 tests still passing — 52 total in the two files). Two genuine findings
concern files owned by the other worker / runner and are reported below
(Items 6 and F-37) without edits.

Independent references used for recomputation (in the tests, sharing no code
with the simulators): exact rational arithmetic (`fractions.Fraction`) and
integer lamport/token-base-unit arithmetic with floor rounding (SOL = 1e9
lamports, token = 1e6 base units, 6 decimals).

---

## Item 1 — Bonding-curve math

**Verdict: correct-within-tolerance.** Tolerance vs the exact constant-product
formula: relative error ≤ 5e-14. Tolerance vs the on-chain integer program:
≤ 2 token base units on buys, ≤ 5 lamports on sells — immaterial at the
project's ~0.047 SOL position size (relative effect < 1e-7).

Evidence:

- `simulate_buy` (`bonding_curve_simulator.py:90-112`): fee off the SOL input,
  net enters virtual SOL, `tokens_out = virtual_tokens − k/new_vsol`. Matches
  the Fraction reference to rel. 1e-12 or better for buys of
  0.01 / 0.047 / 0.1 / 0.5 / 1 / 5 / 10 SOL (worst abs. diff vs exact rational:
  4.8e-8 tokens on a 0.5 SOL buy; worst rel. diff 3.3e-14 at 0.01 SOL).
- `simulate_sell` (`:115-131`): gross out from the same formula, fee off the
  output, reserves move by gross amounts. Matches the Fraction reference to
  rel. 1e-12 for sells of 1% / 10% / 50% / 100% of a 2 SOL buy position.
- `sol_out_for_tokens` / `tokens_out_for_sol` (`:134-140`) are thin wrappers
  over `simulate_sell` / `simulate_buy` — identical results, no second
  implementation to drift.
- `k` is preserved exactly (rel. 1e-12) by both reserve updates.
- Float-vs-integer divergence (floor-rounding integer reference): buys differ
  by at most 1 token base unit (1e-6 token) across 0.01–10 SOL — e.g. at
  0.047 SOL, float 1,657,456.193813 vs integer 1,657,456.193814 tokens;
  sells differ by at most 1.3 lamports (full-exit of a 2 SOL buy: float
  1.950312500 vs integer 1.950312501 SOL). Fees are identical to the lamport
  at every tested size. **Float error is not material at ~0.047 SOL
  positions** (worst case ≈ 1e-9 SOL of value).
- Graduation constants: the exact derivation is
  30 × 1073 / (1073 − 793.1) − 30 = **85.005359 SOL** (virtual SOL
  115.005359, market cap 410.88 ≈ 411 SOL). The coded
  `GRADUATION_NET_SOL = 85.005` (`:33`) is the report's rounded figure; it
  can trip the `net_sol_bought` graduation check at most 0.00036 SOL early,
  and the exact `real_tokens_remaining <= 0` condition (`:61`) is the
  primary trigger. Correct-within-tolerance; not changed (the constant
  intentionally mirrors the verified report figure).

## Item 2 — PumpSwap pool calculations

**Verdict: correct against the three verified anchors; one flagged
unverified region, already handled by documented conservatism — no fix.**

- Pool math (`pumpswap_simulator.py:79-112`) is constant product on real
  reserves with the same fee convention as the curve (fee off SOL input on
  buys, off SOL output on sells). A 0.5 SOL buy into a 100 SOL / 200M-token
  pool matches the Fraction reference to rel. 1e-12; `k` preserved.
- Tier selection (`fee_rate_for_market_cap`, `:28-36`; `CANONICAL_FEE_TIERS`,
  `:20-24`) against the report table (report.md lines 40–43):
  - 0–420 SOL → 1.25% (0.30 creator / 0.93 protocol / 0.02 LP) ✓ — boundary
    inclusive: 419.999 → 1.25%, 420.0 → 1.20%.
  - 420–1,470 SOL → 1.20% (0.95 / 0.05 / 0.20 — the code comment at `:22`
    reproduces the report's split exactly) ✓.
  - ≥98,240 SOL → 0.30% (0.05 / 0.05 / 0.20) ✓ — 98,239.999 → previous tier,
    98,240.0 → 0.30%.
  - Non-canonical flat 0.30% ✓ (report: 0 / 0.05 / 0.25 split; only the
    total is exposed in code, and the total is right).
- **Flagged unverified values:** the real schedule has 25 tiers; between
  1,470 and 98,240 SOL the true rate falls somewhere in (0.30%, 1.20%) and
  is **not verified** in the report. The code encodes no invented tiers: it
  holds the last verified rate (1.20%) across the whole unverified region
  (`:21-24` + module docstring `:3-9`). That is an upper bound on fees —
  conservative for paper PnL (it can only overstate costs, never understate
  them). Decision: **keep the existing structure** — it is already the
  least-invention option the task allows, and the behaviour is now pinned
  by `test_pumpswap_unverified_region_holds_last_verified_rate` so any
  future change is a deliberate edit. The tier is selected from the
  pre-trade market cap (`PoolState.fee_rate`, `:66-68`), the natural read
  of a per-pool fee config.

## Items 3–5 — Fees: splits, exactly-once round trip, platform fee

**Verdict: correct.**

- Splits: `transaction_costs.py:17-19` — `CURVE_FEE_RATE = 0.0125`,
  `CURVE_CREATOR_FEE_RATE = 0.0030`, `CURVE_PROTOCOL_FEE_RATE = 0.0095`;
  0.0030 + 0.0095 = 0.0125 exactly, matching the report (0.30% creator +
  0.95% protocol). These constants are the only place curve decomposition
  is exposed; `SwapResult` / `PoolSwapResult` expose only the total
  `fee_sol`, which is the full 1.25% / tier rate — no place decomposes
  incorrectly. PumpSwap splits appear only as comments in
  `pumpswap_simulator.py:21-23` and match the report table line-for-line.
- Exactly once per side (recomputed, both venues):
  - Curve, 0.047 SOL round trip at launch: buy fee 0.000587500 SOL
    (= 1.2500% of gross input), sell fee 0.000580156 SOL (= 1.2500% of
    gross output 0.046412500), net back 0.045832344 SOL. A full round trip
    restores the curve to virtual SOL 30.000000000 / virtual tokens
    1,073,000,000 exactly — proof there is no double-charge and no missing
    charge anywhere in the reserve path. Same result at 0.5 SOL
    (fees 0.00625 / 0.006171875, net back 0.487578125).
  - PumpSwap, 0.5 SOL round trip in a 100 SOL / 200M pool (mcap 500 →
    1.20% tier): buy fee 0.006 = 1.20% of input, sell fee 0.005928 = 1.20%
    of gross output, pool SOL reserve restored to 100.0 exactly.
- App platform fee (+0.45%): **absent everywhere, as documented.** No
  `0.0045` / platform-fee constant or addition exists in any project source
  file (searched `execution/`, `runner/`, `backtesting/`, `analytics/`,
  `backend/`, `strategies/`, `risk/`). `cost_breakdown`
  (`transaction_costs.py:35-46`) totals exactly venue fee + the three
  simulated network constants — a platform fee appearing anywhere in that
  path would break `test_cost_breakdown_has_no_app_platform_fee`.
- Executor double-count check (read-only, `paper_executor.py:140-150`):
  the executor calls `cost_breakdown(gross, fee_rate)` but uses **only**
  `priority_fee_sol + tip_sol + base_fee_sol` from it (`:147`); the
  breakdown's `venue_fee_sol` is discarded. The ledger charges the venue
  fee exactly once, inside the simulator amounts (buy: `sol_used` is gross
  of the fee-on-input; sell: `sol_received` is net of the fee-on-output),
  and `PaperFill.fee_sol = venue_fee_sol + network` (`:152`) is reporting,
  not a second ledger charge. For sells the `gross` passed in is correctly
  reconstructed as `sol_received + venue_fee_sol` (`:145`). **No
  double-count.** (Minor, for the owning worker: `fee_rate` at `:143-144`
  reads `land_state.fee_rate` for PumpSwap — correct pre-trade tier.)

## Item 6 — Priority fees

**Verdict: stated-assumption model, internally consistent in the in-scope
files; one inconsistency found in the executor path (other worker's file —
reported, not edited).**

- The only priority-fee treatment in the project is the three flat
  simulated constants in `transaction_costs.py:21-23`
  (`SIMULATED_PRIORITY_FEE_SOL = 0.0005`, `SIMULATED_TIP_SOL = 0.0010`,
  `SIMULATED_BASE_FEE_SOL = 0.000005`; `network_costs()` = 0.001505 SOL).
  They are labelled simulated in the module docstring (`:3-6`), in the
  constant names, in the section comment (`:20`), and on the
  `CostBreakdown` fields (`:29-31`). No other priority-fee value exists in
  the execution path (grep-verified). Surfaces outside this package
  (`FillResult.network_cost_sol`, `paper_executor.py:63`) do not carry the
  word "simulated" in the field name — worth the owning worker labelling
  it in dashboard output, but the values are the same constants.
- Failed attempts: the simulated-landing-failure path charges
  `network_costs()` to the ledger (`paper_executor.py:118-123`) ✓, and
  `test_execution.py::test_failed_fill_leaves_no_position` pins that the
  balance drops by exactly `network_costs()`.
- **Inconsistency (report-only):** other FAILED outcomes charge **no**
  network cost — stale/missing state (`paper_executor.py:112-113`),
  priced FAILED / insufficient liquidity (`:133-139`), unsellable exit
  (`:126-132`), and below-min-fill after a successful pricing (`:140-143`).
  On-chain, a transaction that lands and fails still pays base + priority
  fees; a never-submitted order pays nothing. The stale-state zero charge
  is defensible; the priced-FAILED and below-min-fill zero charges are the
  questionable ones (the simulation did "land" the order to price it).
  Effect size: 0.001505 SOL per such attempt. Recommendation to the owning
  worker: charge `network_costs()` on priced-FAILED and below-min-fill
  paths, or document why those paths are treated as never-submitted. No
  edit made here (file out of scope).

## Item 7 — Slippage (fill engine, read-only)

**Verdict: correct and consistent for BUY and SELL.**

- `fill_engine.py:103` (BUY): `slippage = avg_price / decision_spot − 1`;
  `:116` (SELL): `slippage = 1 − avg_price / decision_spot`. Both use the
  decision-time spot of the decision state, and both use the simulator's
  average price (gross-of-fee for buys, net-of-fee for sells), so the fee
  is inside slippage symmetrically on both sides.
- With decision state == landing state, `slippage_pct` equals the
  simulator's `price_impact_pct` to rel. 1e-9 for both sides (pinned by
  `test_fill_engine_slippage_is_vs_decision_spot_for_both_sides`) — i.e.
  slippage = price impact + queue-position move vs decision spot, nothing
  else hiding in it.
- SELL `sol_used` in `PricedFill` (`fill_engine.py:117`) is
  `qty × avg_price + fee_sol` = gross SOL out of the venue — consistent
  with its field comment and with the executor's gross reconstruction.

## Item 8 — Price impact & edge cases

**Verdict: correct.**

- `price_impact.py`: `spot_price` guards `reserve_tokens <= 0`;
  `average_price` guards `tokens <= 0`; `price_impact_pct` (`:14-24`)
  returns 0.0 for unusable spot/avg, BUY = avg/spot − 1, SELL =
  1 − avg/spot, both signed so positive = worse execution. Both simulators
  capture the spot **before** mutating reserves (`bonding_curve_simulator.py:92,119`;
  `pumpswap_simulator.py:82,99`) — impact is vs pre-trade spot everywhere.
- Zero/negative trades: `simulate_buy` / `simulate_sell` on both venues
  return a zero result with an unchanged state copy (guards at
  `bonding_curve_simulator.py:91,117`, `pumpswap_simulator.py:80,97`) —
  tested.
- Duplicate trades: the simulator layer has no dedup by design; applying
  the same trade twice is two sequential trades against the moved curve
  (second 0.5 SOL buy at launch receives fewer tokens; virtual SOL ends at
  30 + 2 × 0.49375). Dedup belongs to the provider/executor layer. Pinned
  by test so the semantics are explicit.
- Partial fill (`bonding_curve_simulator.py:98-107`): when the curve would
  sell more than `real_tokens_remaining`, tokens are capped and
  `net_needed` is recomputed as `k/(virtual_tokens − tokens_out) −
  virtual_sol`, grossed up by `1/(1 − fee)`. Verified exactly against the
  Fraction reference for 1,000,000 remaining tokens: gross `sol_used`
  0.028339316 SOL, net 0.027985075 SOL, new virtual SOL 30.027985075 —
  exact to 1e-12, and the resulting state is graduated.
- Oversell (`simulate_sell` with 1e12 tokens): gross out is bounded by the
  reserve asymptote (0 < gross < 30 SOL from launch), the `max(gross, 0.0)`
  floor at `bonding_curve_simulator.py:123` holds, the fee is still exactly
  1.25% of gross, and the new virtual SOL stays positive. (State-model
  note, not a math bug: an oversell pushes `real_tokens_remaining` above
  the 793.1M launch figure — 1,000,793,100,000 in the test — because the
  simulator does not cap sells at tokens actually issued from the curve.
  The executor only ever sells quantities it bought, so this is
  unreachable in the paper path; capping it would invent program
  behaviour, so it is flagged here rather than changed.)

## Migration fee (F-37) — `MIGRATION_FEE_SOL = 0.015`

**Verdict: correctly not a per-trade charge; one seeding caller ignores it,
with immaterial effect at project sizes. Recommendation only — no fix made.**

- On-chain the 0.015 SOL is deducted from the curve's SOL **at graduation**
  (report.md line 33: "deducted from the curve for SOL-paired coins"), so
  it reduces the PumpSwap pool's initial SOL reserve. It is not, and must
  never become, a per-trade or per-fill charge. Its current status —
  defined at `bonding_curve_simulator.py:35`, used nowhere — is therefore
  correct for the four in-scope files: `pumpswap_simulator.py` has **no
  initial-state construction** (a `PoolState` is just caller-supplied
  reserves), so there is nothing inside it to account for the fee.
- The actual seeding site is `runner/market_state.py:138-158`
  (`seed_graduated`, outside my remit): it seeds
  `sol_reserve = net_sol_bought` (≈ 85.005 SOL at graduation) with
  `token_reserve = sol_reserve / spot`, **without** deducting the 0.015
  SOL. That overstates pool SOL depth by 0.015 / 85.005 ≈ **0.0176%**.
- Materiality (pinned by
  `test_migration_fee_effect_on_seeded_pool_is_immaterial_at_our_sizes`):
  a 0.047 SOL buy into the correctly-seeded pool (84.990 SOL) vs the
  currently-seeded pool (85.005 SOL) differs in tokens received by
  < 0.02% — well below every other modelling error in the system.
- **Recommendation:** when the runner is next touched, seed with
  `sol_reserve = max(net_sol_bought − MIGRATION_FEE_SOL, 0)` in
  `seed_graduated` for faithfulness (it also makes the seeded token
  reserve 206.87M vs the on-chain reserved 206.9M — already close). Do
  **not** add the fee to `pumpswap_simulator` or to any trade path. Per
  instructions, no seeding change was implemented here: the current
  seeding is wrong by exactly 0.015 SOL but provably immaterial at the
  project's position sizes.

---

## Fixes made

None — no proven bug exists in the four in-scope files. Changes are
additive only:

- `tests/test_phase7_math.py` (new): 37 tests covering all items above.

## Test results

- `tests/test_phase7_math.py`: **37 passed**
- `tests/test_execution.py`: **15 passed** (no regression)
- Full suite not run (coordinator's step; baseline 253 passed).
