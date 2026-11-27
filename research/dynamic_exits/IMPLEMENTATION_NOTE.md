# Dynamic Exit Rules — Implementation Note

**Date:** 2026-11-27 · **Contract:** `backtesting/DYNAMIC_EXIT_DESIGN.md`
(pre-registered; not modified) · **Scope:** paper-only exit-model change.
No entry logic, strategies, sizing or wallet code touched.

## Files changed

- `risk/exit_manager.py` — `ExitManager` gains variant `"dynamic"` with
  explicit kwargs for every design §2 parameter (defaults = centre/fixed
  values); `_evaluate_dynamic()` implements §1 rules 3–7 in order
  (spike-collapse → decaying-TP ladder → armed trailing stop with
  breakeven lock → stagnation → max hold), with the hard stop handled in
  `evaluate()` as rule `dynamic_stop_loss`. `evaluate()` now also tracks
  `peak_at` (initialisation per §1: `opened_at` when the recorded peak is
  at/below entry, else the first evaluation that sees the peak; it moves
  exactly when `peak_price` improves; reads via `getattr` so duck-typed
  positions don't crash). `confirm_partial_exit` generalised:
  `dynamic_partial_harvest` + FILLED/PARTIAL sets `position.harvested`;
  `sell_half_at_2x` behaviour unchanged. `exit_params_from_limits()`
  translates `exit_variant` + `dynamic_exit` YAML keys; with those keys
  absent its output is exactly the pre-dynamic dict.
- `execution/paper_executor.py` — `PositionState` gains `peak_at`
  (datetime | None, default None) and `harvested` (bool, default False);
  `sync_position_bookkeeping` persists `peak_at` and `dynamic_harvested`;
  `PaperExecutor.confirm_partial_exit` persists when EITHER
  `sold_half_at_2x` or `harvested` changes.
- `backend/database/schema.py` — `PaperPosition` gains
  `peak_at = Column(DateTime(timezone=True))` and
  `dynamic_harvested = Column(Integer)`, with a Phase-style comment.
- `backend/database/migrations.py` — `ADDED_COLUMNS["paper_positions"]`
  gains `"peak_at": "DATETIME"` and `"dynamic_harvested": "INTEGER"`.
- `runner/paper_trader.py` — restore reads `row.peak_at` /
  `row.dynamic_harvested` with the §3 fallbacks (peak_at NULL →
  `opened_at` if peak ≤ entry else restore time; dynamic_harvested NULL
  → False) and passes them into `PositionState`; the status snapshot's
  `exit_manager` dict gains a `"dynamic"` sub-dict with all parameters
  when variant == `"dynamic"` (no existing keys renamed/removed);
  `_manage_exits` now also syncs bookkeeping when `peak_at` changes
  (previously only on `peak_price` change — needed so a first-evaluation
  `peak_at` initialisation is persisted).
- `config/risk_limits.yaml` — under `risk_limits:`: `exit_variant:
  dynamic` and a `dynamic_exit:` block with every §2 parameter at
  centre/fixed values (tp_ladder as `[ceiling_minutes_or_null, gain_pct]`
  pairs, YAML `null` for the final rung).
- `tests/test_dynamic_exits.py` — NEW: 26 regression tests (arming,
  breakeven lock, TP decay steps, harvest confirm discipline incl. an
  executor end-to-end fill + persistence, spike-collapse window/min-gain,
  stagnation incl. new-peak reset and gain threshold, max hold,
  gap-through-stop, both `peak_at` initialisation branches on a
  duck-typed legacy position, decision-only mutation audit, config
  translation with/without the new keys, YAML centre values, kill
  switch, bookkeeping persistence, runner restore fallbacks, status
  snapshot, creator_baseline/benchmark parity sequence).
- `tests/test_phase7_executor.py` — ONE assertion updated (see
  Deviations): `test_exit_params_from_limits_yaml` now expects the
  translated dict including the dynamic keys.
- `tests/test_runner.py`, `tests/test_phase10_validation.py` — the two
  aged-position sweep tests updated (see Deviations): the fixture now
  ages `peak_at` with `opened_at`, and the expected closing rule is
  `dynamic_stagnation` instead of the old 3h `time_exit`. All other
  assertions (sweep coverage, staleness journaling, trade closure) are
  unmodified.

## Disable procedure (kill switch)

Set `exit_variant: creator_baseline` in `config/risk_limits.yaml`
(or remove `exit_variant` and the `dynamic_exit:` block entirely) and
restart the runner. `exit_params_from_limits()` then yields no dynamic
variant and positions are managed by the creator_baseline stack again.
No code change or DB rollback is needed; the additive
`peak_at` / `dynamic_harvested` columns are inert under the other
variants. Reverting the YAML to the pre-change file restores the exact
old `exit_params_from_limits()` output.

## Deviations from the design note

1. **`tests/test_phase7_executor.py::test_exit_params_from_limits_yaml`
   updated (forced).** That test asserted
   `exit_params_from_limits(load_limits())` equals exactly the three
   pre-dynamic keys, reading the REAL YAML. Design §3 mandates the YAML
   gain `exit_variant`/`dynamic_exit` and that the translator emit them,
   so the old assertion cannot hold simultaneously. Only that test's
   expected dict was extended (all other assertions in the file are
   unmodified, and F-08/F-35 tests pass unchanged). The
   byte-for-byte-old-behaviour guarantee for absent keys is covered by
   `test_exit_params_without_new_keys_is_old_behaviour` in the new test
   file.
2. **Two aged-position sweep tests updated (forced).**
   `test_runner.py::test_time_exit_sweep_closes_aged_position_with_stale_mark`
   and `test_phase10_validation.py::test_scheduled_exit_evaluation`
   asserted that a position aged 4h (only `opened_at` moved back)
   closes in the sweep via the creator_baseline 3h `time_exit` — the
   rule stack design §1 explicitly replaces for live positions. Under
   the dynamic rules the closing rule for a dead aged position is
   `dynamic_stagnation`, whose clock is time-since-peak; a genuinely
   aged flat position has `peak_at ≈ opened_at` (exactly the §3
   restore fallback), so the fixtures now age `peak_at` alongside
   `opened_at` and the runner test expects `exit_rule ==
   "dynamic_stagnation"` in the journal. Every other assertion in both
   tests (young position untouched, staleness persisted/journalled,
   trade CLOSED) is unchanged.
3. **Runner sync trigger widened (additive, §3-compatible).**
   `_manage_exits` previously persisted bookkeeping only when
   `peak_price` changed; it now also persists when `peak_at` changes,
   so the §1 initialisation of `peak_at` on a legacy position (peak
   unchanged, timestamp newly set) is not lost on a restart. No
   decisions are affected.

No other deviations: rule order/semantics, parameter values, F-08
confirm discipline, and benchmark/creator_baseline decision behaviour
are exactly per the design note. The deployed YAML values are the
centre/fixed values; the evaluation freeze (arm/giveback/ladder) is a
later config-only edit by the coordinator.

## Verification

- Targeted: `tests/test_dynamic_exits.py` (26) + `tests/test_risk.py` +
  `tests/test_phase7_executor.py` — 50 passed; the two updated sweep
  tests pass individually.
- Full suite: first full run after the change was 409 passed / 2
  failed — the two sweep tests of Deviation 2, before their fixture
  update. Final full run after that update: **411 passed, 0 failed**
  (385 baseline + 26 new dynamic-exit tests), run with
  `TMPDIR=~/workspace/tmp-pytest .venv/bin/python -m pytest -q`.
