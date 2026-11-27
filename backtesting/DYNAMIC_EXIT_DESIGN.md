# DYNAMIC EXIT RULES — pre-registered design note

**Written:** 2026-11-27 (BEFORE any evaluation of the dynamic rules and
before implementation). This note freezes the rule mechanics, the
parameter grid, the freeze rule and the evaluation protocol. Any
deviation discovered necessary during implementation/evaluation must
be recorded as a dated amendment in DYNAMIC_EXIT_RESULTS.md, never
silently folded in.

**Mandate:** the owner directed, verbatim: "we should make some
dynamic exit rules so that it could exit earlier more often with
profit." This is an owner-authorised change to the live PAPER exit
model. Paper-only. No entry-logic, entry-threshold, sizing or
strategy changes. No wallet/signing code.

**Evidence base:** EXIT_RESEARCH.md (Phase 7), STRATEGY_SEARCH_RESULTS.md
(283-config search), DATA_PIPELINE_ROOT_CAUSE.md (stream cutover
2026-11-26 22:57:38 UTC), EXECUTION_AUDIT.md (cost model, F-33/F-08/F-35).

---

## 1. Rule set — new ExitManager variant `"dynamic"`

All rules evaluate on the ESTIMATED EXIT PRICE per token (the F-33
valuation the runner already passes to `evaluate()`), never spot.
`gain_pct = exit_price / entry_price − 1`, in percent.
`peak_price` / `peak_gain_pct` = max over estimated exit prices seen
since entry (existing F-35-persisted peak tracking, extended below).

Evaluation order (first match wins):

1. **Signal exits** — unchanged, unreachable live (F-09: all three
   DATA UNAVAILABLE; the runner passes no signals).
2. **Hard stop-loss (outer bound, unchanged):** `gain <= stop_loss_pct`
   (YAML `stop_loss_pct`, −25%) → SELL_ALL, rule `dynamic_stop_loss`.
3. **Spike-collapse:** `peak_gain >= spike_min_gain_pct` AND
   drawdown from peak `>= spike_collapse_dd_pct` AND
   `(now − peak_at) <= spike_window_seconds` → SELL_ALL,
   rule `dynamic_spike_collapse`.
4. **Time-decaying take-profit:** the TP level depends on position age:
   the first ladder rung whose age ceiling (minutes) is >= age applies;
   the final rung (ceiling `null`) is the floor level. If
   `gain >= tp_level`:
   - not yet harvested → SELL_PARTIAL `harvest_fraction`,
     rule `dynamic_partial_harvest`;
   - already harvested → SELL_ALL, rule `dynamic_take_profit`.
5. **Armed trailing stop with breakeven lock:** armed iff
   `peak_gain >= arm_pct`. Stop line in gain space:
   `line = max(peak_gain − trail_giveback_points, breakeven_lock_pct)`.
   If armed AND `gain <= line` → SELL_ALL, rule `dynamic_trailing_stop`.
6. **Stagnation:** `(now − peak_at) >= stagnation_minutes` AND
   `gain < stagnation_max_gain_pct` → SELL_ALL,
   rule `dynamic_stagnation`.
7. **Max hold (outer bound):** `age >= max_hold_hours` → SELL_ALL,
   rule `dynamic_max_hold`.

Semantics notes (binding on both implementation and replay):

- `peak_at` = time the current peak was set. It updates exactly when
  `peak_price` improves. Before any evaluation it is initialised:
  `opened_at` if `peak_price <= entry_price`, else the time of the
  first evaluation that sees the peak (restore rule, §3).
- The breakeven lock (+3.5%) is derived, not tuned: the entry network
  cost is 0.001505 SOL on the standard 0.0472 SOL ticket = 3.19% of
  stake, and it is the one round-trip cost NOT already reflected in
  the estimated-exit-price gain (exit-side curve fee and impact are
  inside the valuation; the entry curve fee is inside the entry
  price). +3.5% = 3.19% + a small buffer. Once armed, the trailing
  rule therefore cannot close a trade below whole-trade breakeven —
  except by gapping through the line between evaluations, which the
  fill engine realises honestly (a stop is not a guaranteed price).
- Partial harvest accounting is the Phase 7 F-07 machinery
  (realized proceeds/basis accumulators). The `harvested` flag follows
  F-08 discipline: set ONLY by the confirm step after a FILLED/PARTIAL
  result, never inside `evaluate()`.
- Unsellable handling is unchanged: decisions route through the fill
  engine; an unsellable fill fails and the position stays open.
  In replay, a sell simulating to <= 1e-6 SOL marks the position
  unsellable (valued 0, counted in the unsellable rate).
- Stale-state behaviour is unchanged (F-34): the sweep evaluates on
  the best available state; the time-based rules (TP decay,
  stagnation, max hold) use `now`, so they can fire on a stale mark
  with the staleness journalled — the same documented behaviour as
  the existing time exit.
- The dynamic variant REPLACES the creator_baseline rule stack for
  live positions when selected; `benchmark` and `creator_baseline`
  remain implemented and selectable. The 2x sell-half rule does not
  exist inside the dynamic variant (the decaying TP + harvest +
  trailing stack is its replacement).

## 2. Parameters

Fixed by this note (NOT tuned on any data):

| Parameter | Value | Basis |
|---|---|---|
| stop_loss_pct | −25% | existing YAML outer bound |
| breakeven_lock_pct | +3.5% | derived above |
| harvest_fraction | 0.50 | mirrors existing 2x sell-half fraction |
| spike_min_gain_pct | +15% | below the smallest observed live spike (+27.9%) |
| spike_collapse_dd_pct | 12% | < the +27.9% spike's collapse depth |
| spike_window_seconds | 180 | the +27.9% spike lived < 3 min |
| stagnation_minutes | 45 | design brief |
| stagnation_max_gain_pct | +2% | "below a small threshold" |
| max_hold_hours | 6 | outer bound (existing time exit is 3h) |

Gridded on the stream-regime VALIDATION segment only:

| Parameter | Grid | Centre (default) |
|---|---|---|
| arm_pct | {10, 15, 20, 25} | 15 |
| trail_giveback_points | {8, 12, 20} | 12 |
| tp_ladder | centre / lower | centre |

TP ladder, centre: age <10 min → +60%; <60 min → +40%;
<180 min → +25%; thereafter → +15%.
TP ladder, lower: age <10 min → +40%; <60 min → +25%;
<180 min → +15%; thereafter → +10%.

Grid size: 4 × 3 = 12 configs on the centre ladder, plus the lower
ladder at the best (arm, giveback) = 13 dynamic configurations.

**Freeze rule:** the deployed configuration is the grid configuration
with the highest stream-validation expectancy among those with
n_closed >= 30 on validation; ties break on higher profit factor.
If NO grid configuration reaches n_closed >= 30 on validation, the
CENTRE configuration (arm 15, giveback 12, centre ladder) is frozen
and the stream regime is reported UNVALIDATED. Only arm_pct,
trail_giveback_points and the ladder choice may differ from centre in
the deployed config; every other parameter stays at the fixed value
above. The frozen configuration is evaluated exactly ONCE on the
stream holdout segment.

## 3. Implementation contract (binding)

- `risk/exit_manager.py`: `ExitManager(variant="dynamic", ...)` with
  explicit kwargs for every parameter in §2 (defaults = centre/fixed
  values). `evaluate()` keeps its signature and its F-08 side-effect
  discipline (peak/peak_at updates are the only mutations; both are
  pure functions of observed prices/times).
- `execution/paper_executor.py`: `PositionState` gains
  `peak_at: datetime | None = None` and `harvested: bool = False`.
- Persistence follows the Phase 7 additive pattern:
  `backend/database/schema.py` PaperPosition gains `peak_at`
  (DateTime) and `dynamic_harvested` (Integer);
  `backend/database/migrations.py` ADDED_COLUMNS gains both;
  `sync_position_bookkeeping` persists them; the runner restore reads
  them back with the documented fallback: `peak_at` NULL →
  `opened_at` if peak <= entry else restore time; `dynamic_harvested`
  NULL → False.
- `risk/exit_manager.confirm_partial_exit` is generalised: rule
  `dynamic_partial_harvest` + FILLED/PARTIAL sets `position.harvested`;
  rule `sell_half_at_2x` keeps its existing behaviour. The executor's
  confirm step persists when either flag changes. Existing F-08 tests
  must keep passing unmodified in what they assert.
- Config (F-15 single source): `config/risk_limits.yaml` gains
  `exit_variant: dynamic` and a `dynamic_exit:` block holding every
  §2 parameter; `exit_params_from_limits()` translates them into
  constructor kwargs (ladder as [ceiling_minutes_or_null, gain_pct]
  pairs). With the new keys absent, translation is byte-for-byte the
  old behaviour. Setting `exit_variant: creator_baseline` (or removing
  the key) fully disables the dynamic rules — this is the documented
  kill switch.
- The runner's published status snapshot must report the dynamic
  parameters when the dynamic variant is active (extend the existing
  `exit_manager` status dict; do not rename existing keys).
- The new rules govern ALL pre-existing open positions from
  deployment (owner-directed; the stagnation rule is expected to
  flush the dead book shortly after the restart).

## 4. Evaluation protocol

Costs everywhere: Phase 7 model — 1.25%/side curve fee inside the
swap math, 0.001505 SOL network cost per leg, fills priced by selling
into the recorded state (never at a displayed mark), unsellable = 0
headline. Standard ticket 0.0472 SOL. Part 22 gates: n_closed >= 30,
expectancy > 0 after costs, PF >= 1.20, max drawdown <= 35%,
unsellable <= 10%. n_closed < 30 ⇒ UNVALIDATED.

**Regime A — STREAM (headline).** Source: `curve_state_updates` on a
read-only copy of the live DB. Population: mints with >= 5 updates
whose first state admits a `simulate_buy` at the standard ticket;
entry at the first recorded state, entry time = its `received_at`.
Exits evaluated at every subsequent recorded state, no interpolation.
Chronological split by entry time: first 60% of mints = validation
(grid + references), last 40% = holdout (frozen config, once).
Models: LIVE BASELINE (creator_baseline at live config), QUICK
(static +10% TP / 30-min — mirror the exact definition already used
in backtesting/strategy_search.py), DYNAMIC (grid per §2).
Also, descriptively only: the live system's actual post-cutover
entries (paper_positions opened_at >= 2026-11-26 22:57:38 UTC)
replayed on their mints' stream paths at their actual entry
price/time. Expected n is tiny; it is reported as anecdote, never
as evidence.
Metrics: n entries/closed, expectancy % and SOL, profit factor,
win % (net-positive closes), median hold, unsellable %,
max drawdown, MFE capture (per trade with peak_gain > 0:
realised gain % / peak gain %; report median and mean), and for the
dynamic configs a per-rule fire count with mean net PnL per rule.

**Regime B — SNAPSHOT (sanity check, UNDER-MEASURED).** The Phase 7
population and harness conventions (1,808 launches,
market_state_snapshots, chronological 60/40). Models: LIVE BASELINE,
QUICK, DYNAMIC at the frozen config. A trailing stop sampled every
~74–300 s is not the same rule as at stream cadence; results are a
lower-bound check and are labelled as such wherever reported.

**Parity requirement:** the replay must drive the REAL
`risk.exit_manager.ExitManager` (variant="dynamic" and
variant="creator_baseline") over synthetic PositionState objects,
pricing each evaluation with the same estimated-exit-price
construction the live valuation uses (full-quantity
`sol_out_for_tokens` / quantity). A re-implemented copy of the rules
in the harness invalidates the evaluation.

**Reporting rule:** if the dynamic set loses in backtest, the
deliverable says so at the top, unsoftened. The live paper run is
the owner's ordered forward test regardless of the backtest verdict;
the backtest verdict is never buried under the deployment.

## 5. Deployment protocol

One coordinated restart of `pumpfun-terminal` (systemd units to be
reinstalled from scripts/systemd/ first — a VM replacement wiped
them on 2026-11-27 ~00:32 UTC and the runner is currently DOWN;
this restart is therefore also the recovery). Verify after restart:
service active, positions restored == positions before (9),
heartbeat fresh, curve stream flowing, and observe the first exit
evaluations under the new rules (the stagnation rule is expected to
flush dead positions whose mints have a usable state; positions
whose mints have no usable state cannot be priced and stay open,
flagged stale — report the split exactly).
