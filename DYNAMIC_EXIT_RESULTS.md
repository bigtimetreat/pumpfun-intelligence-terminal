# DYNAMIC EXIT RULES — design, evaluation, deployment

**Status:** implemented, backtested, and DEPLOYED to the live paper
system on 2026-11-27. Paper-only. Design pre-registered in
`backtesting/DYNAMIC_EXIT_DESIGN.md` (written before any evaluation);
evaluation harness and full machine-readable results in
`research/dynamic_exits/` (`harness.py`, `results.json`, `SUMMARY.md`,
`IMPLEMENTATION_NOTE.md`).

## Verdict first (unsoftened, per the design note's reporting rule)

**The dynamic exit set loses in backtest in both regimes.** On the
stream-regime holdout it returns −18.44% expectancy (PF 0.165) and on
the snapshot-regime test split −18.96% (PF 0.134); it fails every
Part 22 gate in every regime and split. It is modestly *less bad*
than the live baseline it replaces (stream holdout −19.69%,
snapshot test −19.46%) and it captures peaks measurably better than
that baseline at snapshot resolution — but it does **not** beat the
static quick-exit (+10% TP / 30-min) on expectancy in either regime
(−17.73% stream holdout, −14.67% snapshot test). The binding
constraint is the same one Phases 5–8 found: most recorded tokens
never move enough for any exit rule to harvest. Deployment proceeded
because the owner ordered the change; the live paper run is the
forward test, and this verdict is stated here, before the deployment
record, exactly as the design note required.

## 1. The deployed rule set (frozen configuration)

New `ExitManager` variant `"dynamic"`, selected by
`exit_variant: dynamic` in `config/risk_limits.yaml` (the F-15 single
config source). All rules evaluate on the estimated exit price
(F-33), never spot. Evaluation order:

1. Signal exits — unchanged, unreachable live (F-09 DATA UNAVAILABLE).
2. `dynamic_stop_loss` — gain ≤ −25% (existing YAML outer bound).
3. `dynamic_spike_collapse` — peak gain ≥ +15% AND drawdown from peak
   ≥ 12% AND peak set within the last 180 s → sell all.
4. **Time-decaying take-profit** (LOWER ladder, frozen): age <10 min →
   +40%; <60 min → +25%; <180 min → +15%; thereafter → +10%. First
   touch sells 50% (`dynamic_partial_harvest`; the `harvested` flag is
   set only by the post-fill confirm step, F-08 discipline); a later
   touch sells the rest (`dynamic_take_profit`).
5. `dynamic_trailing_stop` — armed once peak gain ≥ **+10%** (frozen);
   stop line = max(peak gain − **20 points** (frozen), **+3.5%**
   breakeven lock). The lock is derived, not tuned: the 0.001505 SOL
   entry network cost is 3.19% of the 0.0472 SOL ticket and is the one
   round-trip cost not already inside the estimated-exit-price gain.
6. `dynamic_stagnation` — no new peak for 45 min AND gain < +2% →
   sell all.
7. `dynamic_max_hold` — age ≥ 6 h → sell all (outer bound).

Everything not listed here is a design-fixed parameter from the
design note §2 and was never tuned. The three gridded dimensions
(arm, giveback, ladder) were frozen by the §2 freeze rule on
stream-validation results: **dynamic_arm10_gb20_lower** — arm 10,
giveback 20, lower ladder — the highest-expectancy grid configuration
with n_closed ≥ 30 on validation (−18.42%, n = 190), so the freeze is
rule-based, not the UNVALIDATED centre fallback.

The new rules govern **all pre-existing open positions from
deployment** (design §3, owner-directed). Per-position state added:
`peak_at` and `harvested`, persisted via new additive columns
`paper_positions.peak_at` / `dynamic_harvested` (F-35 pattern;
restore fallbacks documented in the design note).

**Disable / reproduce:** set `exit_variant: creator_baseline` in
`config/risk_limits.yaml` (or remove `exit_variant` + `dynamic_exit`)
and restart the runner — the dynamic rules are then fully inert and
the previous stack governs. Reproduce the evaluation with
`.venv/bin/python -m research.dynamic_exits.harness` (baseline/QUICK
stages) and `.venv/bin/python -m research.dynamic_exits.harness
dynamic` (grid, freeze, holdout, snapshot-dynamic, anecdote) against
the archived copy `research/dynamic_exits/eval.db`.

## 2. Regime A — STREAM (headline)

Population: `curve_state_updates` on a read-only DB copy — 7,247
rows, 344 mints, **2026-11-26 22:57:49 → 2026-11-27 00:32:22 UTC**
(the stream stopped at 00:32 because the runner was down; see §4).
318 mints had ≥5 updates and admitted an entry at the first recorded
state (0.0472 SOL ticket); chronological split by entry time:
validation 190 mints, holdout 128 mints. Exits evaluated at every
recorded state, no interpolation; Phase 7 costs throughout.
State mapping (documented in `research/dynamic_exits/SUMMARY.md`):
the two virtual reserves map directly onto `CurveState` (the sell
math consumes only them); `real_sol_reserves` is not stored in the
stream table and is consumed by nothing, so nothing was substituted.

### Validation grid (dynamic, centre ladder unless noted)

All 13 configurations cluster within a third of a percentage point —
expectancy −18.42% to −18.68%, PF 0.028–0.035, win rate 2.1–2.6%,
all FAIL. At a fixed arm level the giveback width made **no**
difference at all (identical results for 8/12/20 points): the
trailing stop was never the binding rule on validation paths. Arm 10
was marginally better than arms 15–25 (which were mutually
identical). The lower ladder at arm 10 / giveback 20 was the best of
the 13 (−18.42%, PF 0.0346, win 2.63%) and is the frozen config.

### Holdout (frozen config evaluated exactly once; n = 128, all closed, unsellable 0.0%)

| Model | Expectancy % | Expectancy SOL | PF | Win % | Median hold | Max DD % | MFE capture med / mean | Gate |
|---|---|---|---|---|---|---|---|---|
| Live baseline (creator_baseline) | −19.69 | −0.00929 | 0.142 | 3.9 | 45.9 min | 19.7 | −0.57 / −2.57 | FAIL |
| QUICK (+10% TP / 30-min) | −17.73 | −0.00837 | 0.152 | 8.6 | 30.6 min | 20.8 | +0.44 / −1.92 | FAIL |
| **Dynamic (frozen)** | **−18.44** | **−0.00871** | **0.165** | **6.25** | **45.0 min** | **18.4** | **−0.63 / −2.55** | **FAIL** |

Validation references (n = 190): baseline −19.33% (PF 0.023, win
1.6%), QUICK −17.63% (PF 0.042, win 4.2%) — both FAIL.

Dynamic per-rule record on the holdout (trades by closing rule):
`dynamic_spike_collapse` 2 fires, mean **+0.0222 SOL**;
`dynamic_take_profit` 6 fires, mean **+0.0293 SOL**;
`dynamic_stagnation` 61 fires, mean −0.0059 SOL;
`dynamic_stop_loss` 23 fires, mean −0.0328 SOL;
end-of-data 36, mean −0.0061 SOL. The two profit-taking rules did
exactly what they were built for on the trades they caught — there
were just only 8 such trades in 128. The trailing stop was the
closing rule for **zero** holdout trades (peaks that armed it were
resolved by TP, stagnation or stop first, or never retraced to the
line within the recorded path).

### Live post-cutover entries (anecdote — labelled, not evidence)

The 4 live positions opened after the stream cutover, replayed at
their actual entry price/time: under the dynamic rules all three
replayable positions close at **identical PnL** to baseline
(Ea3C… −0.00432 SOL, closed by `dynamic_stagnation` instead of
end-of-data; 6qtL… −0.04767 and Ce1H… −0.03139, both
`dynamic_stop_loss` as baseline's stop). The fourth mint (12ht…)
has zero stream states after its entry and cannot be replayed.

## 3. Regime B — SNAPSHOT (sanity check, UNDER-MEASURED)

Phase 7 population and conventions (1,808 launches over
`market_state_snapshots`; validation 1,084 entries / 1,037 closed,
test 724 / 656). A trailing stop sampled every ~74–300 s is not the
same rule as at stream cadence; this regime is a lower-bound check.
Parity: the harness reproduced EXIT_RESEARCH.md's published test
rows for baseline (−19.46%, PF 0.115) and QUICK (−14.67%, PF 0.210)
exactly, which validates the harness against Phase 7.

| Split | Model | Expectancy % | PF | Win % | Median hold | MFE capture med | Gate |
|---|---|---|---|---|---|---|---|
| Validation | Baseline | +0.45 | 1.021 | 2.4 | 121.1 min | −0.14 | FAIL (PF) |
| Validation | QUICK | +8.67 | 1.586 | 4.9 | 49.9 min | +0.75 | PASS* |
| Validation | Dynamic (frozen) | +3.05 | 1.145 | 3.0 | 50.0 min | +0.09 | FAIL (PF) |
| Test | Baseline | −19.46 | 0.115 | 1.7 | 24.6 min | −0.13 | FAIL |
| Test | QUICK | −14.67 | 0.210 | 3.7 | 25.6 min | +0.86 | FAIL |
| Test | **Dynamic (frozen)** | **−18.96** | **0.134** | **2.7** | **23.6 min** | **+0.39** | **FAIL** |

*QUICK's validation PASS is the known Phase 7 mirage — it fails on
the untouched test split, as does everything else. Dynamic's
validation expectancy is positive (+3.05%, +1.5613 SOL total) but
its PF (1.145) misses the 1.20 gate even there.

Dynamic per-rule record on the test split: `dynamic_trailing_stop`
11 fires, mean +0.0078 SOL; `dynamic_spike_collapse` 2 fires, mean
+0.0206 SOL; `dynamic_take_profit` 3 fires, mean +0.0378 SOL;
`dynamic_stagnation` 64 fires, mean −0.0043 SOL;
`dynamic_stop_loss` 48 fires, mean −0.0320 SOL; end-of-data 528,
mean −0.0030 SOL. At snapshot cadence the trailing stop does close
trades, profitably on average — the mechanism works; the population
doesn't provide enough peaks.

## 4. Deployment record

- **Pre-state:** the runner was DOWN before this programme began
  its deployment step — a VM replacement wiped the systemd units
  and the runner shut down cleanly at 2026-11-27 00:32:50 UTC
  (the same hazard recorded in Phase 9; the watchdog units were
  wiped with everything else, so nothing restarted it). This
  restart is therefore also the recovery. The new DB columns are
  added at startup by the existing `ensure_added_columns`
  migration, called from the session factories.
- **Tests on the final tree:** 411 passed, 0 failed (baseline 385 +
  26 new dynamic-exit tests; three pre-existing tests were updated
  for the replaced live stack / frozen config — the F-15 YAML
  translation pin in `test_phase7_executor.py` and two aged-position
  sweep tests whose fixtures now age `peak_at` with `opened_at`;
  every other assertion in those files is unchanged). Full suite
  re-run by the coordinator on the final tree after the freeze edit:
  **411 passed**.
- **Restart:** units reinstalled from `scripts/systemd/`
  (terminal service + watchdog/backup/logs timers enabled);
  `pumpfun-terminal` started **2026-11-27 06:15:09 UTC** — the one
  coordinated restart of this programme.
- **Positions before:** 9 open (ids 111–114 balanced, opened
  2026-11-26 21:38 UTC; ids 116–120 dev_buy_zero, opened
  22:42–23:03 UTC). **Positions after:** all 9 restored at startup
  (verified in the live DB), and the closed record was unchanged at
  the moment of the restart: 114 closed / 0 wins / −0.6177 SOL.

### Post-deployment observation (2026-11-27 06:15–06:21 UTC)

- **The dead book flushed immediately, as designed.** All 9
  pre-existing positions closed between 06:15:28 and 06:16:11 UTC —
  within ~62 seconds of startup — at small losses (−0.0043 to
  −0.0078 SOL each, −0.0424 SOL total). Position 120's journal
  records the rule explicitly as `dynamic_stagnation`; for the
  other eight the journal rows do not carry the rule name, but no
  price rule could have fired on them (peak == entry, gain ≈ flat),
  and stagnation precedes max-hold in the evaluation order, so
  stagnation is the firing rule by construction. None was left
  stuck unpriced.
- **The TP machinery fired end-to-end within minutes.** The log
  shows `dynamic_partial_harvest` fills followed 12 s and 4 s later
  by `dynamic_take_profit` fills on the same mints (HNAQ…,
  F2je…) — the F-08 confirm path working live: harvest flag set
  only after the partial fill, remainder sold at the next TP touch.
- **The first winning closes in the system's history.** At the
  06:21 UTC check the live record stood at **169 closed / 4 wins /
  −0.6225 SOL, 7 open**. The 4 wins are 3 mints (one held by both
  variants): +0.13539 SOL (peak +296.4%, exit +296.0%), +0.0603 SOL
  (peak +137.3%, exit +137.0%), and +0.0279 / +0.0275 SOL (peak
  +68.8%, exit +68.3%) — exit gains within 0.3–0.8 points of peak
  gains, i.e. ~99% MFE capture on the trades that ran. All four
  closed under the dynamic rules during the post-restart burst.
- **Aggregate of the first 55 post-deployment closes: −0.0048 SOL**
  (4 wins, +0.2511 SOL of winning trades) versus ≈ −0.26 SOL
  predicted by the historical −9.93%-per-trade baseline expectancy.
  The 42 ordinary (non-flush, non-winning) closes lost ≈ −0.0051
  SOL each (≈ −10.8%/trade) — the historical loss rate on ordinary
  trades is unchanged so far; what changed is that the runners were
  captured instead of held to collapse.
- **Caveat, stated plainly:** this burst is the runner
  reprocessing ~5.7 hours of accumulated creates in minutes
  (11,487 decisions, 174 buys filled by 06:20 UTC) — not the
  normal live regime, and 55 closes dominated by a catch-up burst
  prove nothing about the forward expectancy. The wins are real
  recorded fills under the new rules; the sample is not yet
  evidence the expectancy has changed. That judgement needs
  normal-regime closes (see §5).
- **Stream health:** the curve stream resumed on the new code —
  469 `curve_state_updates` rows in the 10 minutes around the
  check, latest receipt within ~1 minute of it; service active,
  heartbeat fresh, watchdog/backup/logs timers enabled, errors 0.

## 5. What would change this verdict

The dynamic rules demonstrably bank the spikes they catch
(spike-collapse and take-profit closes are profitable on average in
both regimes, and MFE capture beats the baseline at snapshot
resolution). What the recorded population lacks is spikes: at
stream cadence only 8 of 128 holdout trades ever reached a
profit-taking rule. The live run now accumulates exactly the data
that can settle whether the post-cutover population behaves
differently — every future position is marked at ~0.6 s cadence and
exits under these rules, with the rule name journalled on every
close. If the live forward record under the dynamic stack is not
materially better than −9.93%-per-trade baseline expectancy after a
meaningful sample (≥30 closes), the honest conclusion will be that
exit design was never the binding constraint, and the kill switch
in §1 restores the previous stack in one config edit.
