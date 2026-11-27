# DYNAMIC EXIT EVALUATION — Worker A (evaluation)

**Status: PARTIAL — baseline + QUICK + both regimes COMPLETE; DYNAMIC stage
PENDING_IMPLEMENTATION.** As of this run, `risk/exit_manager.py` implements
only `variant in ("benchmark", "creator_baseline")` — `ExitManager(variant=
"dynamic")` raises `ValueError`, and `PositionState` has no `peak_at` /
`harvested` fields yet. The parallel implementation had not landed when the
dynamic stage was reached. Everything else in design §4 is built, run, and
reported below. **To complete the evaluation once the variant lands, run
exactly one command** (it runs the full §2 grid on stream validation, applies
the freeze rule, evaluates the frozen config once on the stream holdout,
adds dynamic-frozen to both snapshot splits, and re-does the anecdote with
the frozen config; it merges into the existing `results.json`):

```
.venv/bin/python -m research.dynamic_exits.harness dynamic
```

**Headline verdict for what exists:** on the stream regime both reference
models lose heavily in both splits (baseline −19.3%/−19.7% expectancy,
QUICK −17.6%/−17.7%); no gate passes anywhere on stream. On the snapshot
regime the harness reproduces Phase 7 exactly (see Parity check), including
QUICK's validation-only mirage (PASS on validation, FAIL on test).

Paper-only research. The live DB was never opened: all work ran on
`research/dynamic_exits/eval.db`, a sqlite-backup copy of `data/pumpfun.db`
taken 2026-11-27 ~03:38 UTC (runner down; nothing restarted, nothing written
to the live DB). Regime B reads the Phase 7 copy
`research/phase7/research.db` read-only (reason below).

## Protocol as-run

- **Costs (both regimes):** 1.25%/side curve fee inside the swap math;
  network 0.001505 SOL per executed leg (entry + each sell leg); ticket
  0.0472 SOL. A sell simulating to ≤ 1e-6 SOL = unsellable (valued 0,
  counted, position ends unsellable). End of data = liquidate remaining at
  the last recorded state under the same rule. Exits evaluated only at
  recorded states, no interpolation.
- **Parity:** baseline (and dynamic, when it lands) drive the REAL
  `risk.exit_manager.ExitManager` over synthetic
  `execution.paper_executor.PositionState` objects. Every evaluation is
  priced as the live F-33 valuation prices it
  (`PaperExecutor.valuation`, paper_executor.py ~line 580): estimated exit
  price = `sol_out_for_tokens(state, remaining_qty) / remaining_qty`.
  Partial fills are confirmed through the real
  `risk.exit_manager.confirm_partial_exit` (F-08 discipline). Partial-sell
  accounting mirrors Phase 7 F-07: proceeds accumulate net of per-leg
  network; a pro-rata share of the original basis (stake + entry network)
  moves to the realised-basis accumulator per leg.
- **QUICK semantics (mirrored, with citation):** `backtesting/
  strategy_search.py`, `EXIT_SPECS["QUICK"] = {"kind": "QUICK"}` and the
  `kind in ("QUICK", "QUICK_SL")` branch (~lines 625–640 as read
  2026-11-27): iterate post-entry points in order; `u` = unit exit value
  of ONE token (`pos.unit(p)` = `exit_value(kind, state, spot, 1.0)`);
  if `u >= 1.10 * entry_price` → sell all, reason `take_profit`; otherwise
  if the point time is ≥ entry_time + 1800 s → sell all, reason
  `time_exit` (the time check runs even when `u <= 0`, after the TP
  check); **no stop-loss** (the −25% stop exists only in the separate
  `QUICK_SL` spec); if no point triggers, liquidate at the last point.
  The harness's QUICK evaluator reproduces this decision logic exactly;
  fills are priced by selling the full remaining quantity into the
  recorded state (same as strategy_search's `pos.sell`).
- **Metrics:** n entries/closed, expectancy % of stake and SOL, profit
  factor (gross win / gross loss over all entries, Phase 7/8 convention),
  win % = net-positive closes / closed, median hold minutes, unsellable %
  (positions ending unsellable — plus, snapshot regime, unmeasured
  positions with no post-entry state — over n entries; the Phase 7
  `summarise()` convention), MFE capture (closed trades with
  peak_gain > 0: realised gain % of stake / peak gain %; median + mean),
  per-rule fire counts with mean net PnL of trades closed by each rule.
- **Max drawdown convention:** `backtesting/strategy_search.py`'s
  `block()` → `backtesting/phase8_experiments.summarise_ext`: equity =
  cumulative net SOL in close order; max DD (SOL) = max peak-to-trough;
  **DD % = max_dd_sol / (n_entries × 0.0472) × 100** (percent of deployed
  stake). Gates mirror `strategy_search.search_gates` (Part 22):
  n_closed ≥ 30, expectancy > 0, PF ≥ 1.20, DD ≤ 35%, unsellable ≤ 10%;
  n_closed < 30 → UNVALIDATED.

## State-mapping choices (Regime A, `curve_state_updates` → `CurveState`)

Inspected `execution/bonding_curve_simulator.py`: `simulate_sell` /
`sol_out_for_tokens` consume **only** `virtual_sol` and `virtual_tokens`
(via `k = virtual_sol × virtual_tokens`); `simulate_buy` additionally
consults `real_tokens_remaining` (partial-fill cap at graduation).
`CurveState` has exactly three numeric fields plus `venue`.

| Stream column | Mapping |
|---|---|
| `virtual_sol` | → `CurveState.virtual_sol`, direct |
| `virtual_tokens` | → `CurveState.virtual_tokens`, direct |
| `real_tokens_remaining` | → `CurveState.real_tokens_remaining`, direct (NULL → 0.0, Phase 7 convention) |
| `spot_price_sol` | **Not a `CurveState` field.** `CurveState.spot_price` is the derived property `virtual_sol / virtual_tokens`. The stored column is used only as the QUICK evaluator's unit price (strategy_search's `load_curve_launches` uses the same stored column for its points' spot/unit construction) |
| `complete` | **Not a `CurveState` field** and consumed by no simulator function. Ignored (documented, not silently dropped) |
| `real_sol_reserves` | **Not stored in `curve_state_updates` and not a `CurveState` field.** Nothing consumes it: sell math needs only the two virtual reserves. There is nothing to map and no substitute was invented |

Snapshot regime mapping is Phase 7's own (`exit_research.load_launches` /
`Pos`): curve snapshots → `CurveState(virtual_sol, virtual_tokens,
real_tokens_remaining or 0)`; pumpswap snapshots → `PoolState(sol_reserve,
token_reserve)`; spot-only rows priced at `spot × (1 − 1.25%)`; seed rows
excluded from paths. Entry = Phase 7 `Pos` construction at the first
recorded post-launch state.

## Regime A — STREAM (headline)

Span as-run: **7,247 `curve_state_updates` rows, 344 mints,
2026-11-26 22:57:49 → 2026-11-27 00:32:22 UTC** (received_at). Mints with
≥ 5 updates: **318**; all 318 admitted a `simulate_buy` at 0.0472 SOL at
their first state → **population 318**. Chronological split by entry
(first-state) time: **validation 190 / holdout 128**. Every position
closes (each mint has post-entry states by construction); unsellable
rate 0.0% in both splits — no recorded sell simulated to dust.

| Split | Model | n | Exp % | Exp SOL | PF | Win % | Med hold (min) | Unsell % | DD % | MFE cap med / mean | Gate |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Validation | Baseline (live) | 190 | −19.33 | −0.00912 | 0.023 | 1.6 | 8.6 | 0.0 | 19.3 | −1.32 / −1.81 | FAIL |
| Validation | QUICK | 190 | −17.63 | −0.00832 | 0.042 | 4.2 | 9.0 | 0.0 | 17.8 | 0.30 / −0.98 | FAIL |
| Holdout | Baseline (live) | 128 | −19.69 | −0.00929 | 0.142 | 3.9 | 45.9 | 0.0 | 19.7 | −0.57 / −2.57 | FAIL |
| Holdout | QUICK | 128 | −17.73 | −0.00837 | 0.152 | 8.6 | 30.6 | 0.0 | 20.8 | 0.44 / −1.92 | FAIL |
| Holdout | Dynamic (frozen) | — | *pending implementation* | | | | | | | | |

Exit reasons — validation baseline: stop_loss 30, end_of_data 160 (the 2x
sell-half never fired at full-quantity estimated-exit pricing);
validation QUICK: take_profit 9, time_exit 16, end_of_data 165; holdout
baseline: stop_loss 26, end_of_data 102; holdout QUICK: take_profit 11,
time_exit 117, end_of_data 0. Most stream paths are short: the dominant
"exit" in validation is simply the end of the recorded path.

**Validation grid top-5 / frozen configuration: NOT YET RUNNABLE** — the
grid drives `ExitManager(variant="dynamic")`, which does not exist yet
(see top of this file). No config was frozen; no holdout dynamic number
exists. Nothing was substituted or re-implemented in the harness — a
re-implemented copy of the rules would invalidate the evaluation
(design §4 parity requirement).

## Regime B — SNAPSHOT (sanity check, UNDER-MEASURED — design §4)

Population: **1,808 launches** from `research/phase7/research.db` (the
Phase 7 copy), chronological 60/40: validation 1,084 / test 724. Using
the current live-DB copy instead would silently change the population
(it has since grown to 3,959 launches), so Regime B deliberately reads
the Phase 7 copy. Snapshot cadence (~74–300 s) under-measures trailing
rules; treat as a lower-bound check only.

| Split | Model | n | Closed | Exp % | Exp SOL | PF | Win % | Med hold (min) | Unsell % | DD % | MFE cap med / mean | Gate |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Validation | Baseline | 1,084 | 1,037 | +0.45 | +0.00021 | 1.021 | 2.4 | 121.1 | 4.3 | 13.3 | −0.14 / −0.48 | FAIL |
| Validation | QUICK | 1,084 | 1,037 | +8.67 | +0.00409 | 1.586 | 4.9 | 49.9 | 4.3 | 5.8 | 0.75 / 0.02 | **PASS** |
| Test | Baseline | 724 | 656 | −19.46 | −0.00919 | 0.115 | 1.7 | 24.6 | 9.4 | 19.5 | −0.13 / −0.21 | FAIL |
| Test | QUICK | 724 | 656 | −14.67 | −0.00692 | 0.210 | 3.7 | 25.6 | 9.4 | 15.3 | 0.86 / 0.49 | FAIL |
| Both | Dynamic (frozen) | — | *pending implementation* | | | | | | | | |

**Parity check (harness validation):** the snapshot test rows reproduce
`EXIT_RESEARCH.md`'s published Phase 7 numbers to the reported precision
— creator_baseline test −19.46% / −0.009188 SOL / PF 0.115 / win 1.7% /
unsellable 9.4%, and the owner quick-exit (TP +10%) test −14.67% /
PF 0.210 / win 3.7% / unsellable 9.4%, including QUICK's +8.66–8.67%
validation expectancy that does not survive out-of-sample. This is the
Phase 7 mirage repeating exactly, not a new finding.

## Live post-cutover entries — ANECDOTE ONLY (not evidence)

`paper_positions` with `opened_at >= 2026-11-26 22:57:38` on the copy:
**4 positions**. Each replayed on its mint's stream path at its actual
stored entry price/time/quantity (closed rows have `quantity = 0`
stored; their quantity was recovered from the BUY fill in `paper_fills`,
labelled `from_buy_fill`). Dynamic column pending implementation.

| Mint | Opened (UTC) | Stored status | Qty source | Stream states after entry | Baseline replay PnL (SOL) | Baseline reason | Hold (min) | Dynamic (frozen) |
|---|---|---|---|---|---|---|---|---|
| Ea3CQH8digujPqPm3eudM8Tq2vojcn2GmAwwatk8jEfy | 2026-11-26 23:03:57 | OPEN | stored | 62 | −0.00432 | end_of_data | 88.4 | pending |
| 6qtLQJQqEDMccigLQkGDu47pDBSsNmNdaQHir7CLpump | 2026-11-26 23:53:53 | CLOSED | from_buy_fill | 25 | −0.04767 | stop_loss | 1.4 | pending |
| Ce1H78Y4b1HvG6qggy1ts96hMYqBpqd7qU1cdH3wpump | 2026-11-26 23:55:22 | CLOSED | from_buy_fill | 24 | −0.03139 | stop_loss | 2.7 | pending |
| 12htLGoQaBBKyxsd7gGVBs1KVrr6v3CFax3tgZKLiVew | 2026-11-26 23:58:15 | CLOSED | from_buy_fill | 0 | — (no stream states after entry; cannot replay) | — | — | pending |

## What could not be constructed honestly

1. **The entire dynamic stage** (grid, freeze, stream holdout dynamic,
   snapshot dynamic, anecdote dynamic column): blocked on
   `ExitManager(variant="dynamic")` + `PositionState.peak_at/harvested`
   landing in the shared tree. The harness stage is written and wired
   (grid {10,15,20,25}×{8,12,20} centre ladder, lower ladder at the best
   (arm, giveback), §2 freeze rule with the centre-config UNVALIDATED
   fallback, one-shot holdout) and runs via the single command at the
   top of this file. One caveat for whoever runs it: `make_dynamic()`
   maps grid values onto whichever constructor kwarg names the landed
   implementation exposes (`arm_pct`, `trail_giveback_points` /
   `giveback_points` / `trailing_giveback_points`, `tp_ladder` /
   `ladder`) by signature inspection — verify the landed names match
   design §3's contract before trusting the grid output.
2. **Anecdote row 4** (12htL…): its mint has zero `curve_state_updates`
   after its `opened_at`, so no replay path exists at actual entry.
3. Nothing else was approximated: no interpolation, no substitute
   reserves for `real_sol_reserves` (not consumed by the math), no
   re-implemented exit rules anywhere in the harness.
