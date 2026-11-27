# Phase 7 — Worker B Report: Execution & Exits

Scope: `execution/paper_executor.py`, `execution/fill_engine.py` (Order only),
`risk/exit_manager.py`, `runner/paper_trader.py`,
`backend/database/schema.py` (+ the project's idempotent migration registry in
`backend/database/migrations.py`), `risk/portfolio_limits.py`.
Paper-only; no wallet/signing code added. No recorded history rewritten:
all schema changes are additive nullable columns; the only writes to
pre-existing rows are (a) backfilling the NEW `variant` columns from the
trade journal where a variant was recorded there, and (b) the new
`paper_positions.exit_stale*` flags going forward. The systemd service was
NOT restarted.

Test counts (this worker): working subset
`tests/test_execution.py tests/test_risk.py tests/test_runner.py
tests/test_recovery.py` = **36 passed at baseline → 48 passed** after the
work (36 subset + 12 new in `tests/test_phase7_executor.py`). A full-suite
run during this work also passed: **290 passed** (excluding the new file;
coordinator runs the authoritative full suite). Import check:
`.venv/bin/python -c "import runner.paper_trader"` → OK.

One existing test was updated because it encoded the F-08 bug:
`tests/test_risk.py::test_creator_baseline_two_x_then_trailing` now sets
the flag through the confirm step before asserting the trailing stop.

---

## F-07 — Partial-exit PnL omitted the partial leg

**What the code did:** on a partial sell the executor credited proceeds to
the ledger and removed proportional basis, but at final close wrote
`PaperTrade.net_pnl_sol = final-leg proceeds − final basis share`
(`paper_executor.py` old lines 183-203). Partial-leg proceeds never entered
the trade's PnL, corrupting the DB-backed daily-loss halt.

**Fix:** `PositionState` now carries `realized_proceeds_sol`,
`realized_basis_sol` and `original_cost_basis_sol`, accumulated on every
sell leg (`execution/paper_executor.py`, SELL branch of `execute()`,
~line 330). At close:
`net_pnl_sol = realized_proceeds_sol − original_cost_basis_sol`.
Also fixed a latent bug found by the new F-33 test: removal of a closed
position from the live book was nested inside `if pos.db_trade_id:` — it is
now unconditional on close.

**Regression test:** `test_partial_exit_pnl_includes_all_legs` — buy, sell
50% at 2×, sell the rest; asserts trade `net_pnl_sol` equals both legs'
proceeds minus the original basis (0.5 + network), equals the ledger delta
(`balance == 10 + net_pnl`), and that the mid-portfolio balance after the
partial leg is exact.

**Migration notes:** none. No partial sell has occurred live (all live
sells are full), so no recorded trade is affected.

## F-08 — `sold_half_at_2x` was set before execution

**What the code did:** `ExitManager.evaluate()` set
`position.sold_half_at_2x = True` while merely *deciding* the 2× partial
sale. If `execute_exit` then failed, the sale was never retried and the
trailing stop armed as if the sale had happened.

**Fix:** `evaluate()` no longer mutates the flag
(`risk/exit_manager.py:149` ff.). The only mutation left in `evaluate()` is
`peak_price = max(peak, price)` — a pure max over observed prices,
idempotent and harmless to repeat after a failed execution (documented in
the module docstring). The flag is set by a new confirm step,
`risk.exit_manager.confirm_partial_exit(position, decision, result)`
(`risk/exit_manager.py:118`), which sets it only for rule
`sell_half_at_2x` with a FILLED/PARTIAL result.
`PaperExecutor.confirm_partial_exit` (`execution/paper_executor.py:234`)
wraps it and persists the bookkeeping; the runner calls it in the exit
path right after a filled exit (`runner/paper_trader.py`, `_manage_exits`).

**Regression test:** `test_sold_half_flag_only_after_confirmed_fill`
(evaluate → SELL_PARTIAL, flag unset; confirm with FAILED → still unset,
evaluate offers SELL_PARTIAL again; confirm with FILLED → flag set,
trailing stop arms and fires) and
`test_partial_exit_confirm_persists_flag` (real partial fill through the
fill engine; DB row shows `sold_half_at_2x = 1` and the halved quantity).

## F-09 — Signal exits were dead; now honestly DATA UNAVAILABLE

**What the code did:** the exit manager implements dev_selling /
insider_selling / liquidity_deterioration SELL_ALL exits, but the only live
caller passed `signals={}` unconditionally, so they could never fire and
nothing said so.

**Investigation:** Phase 6 proved zero sell/trade events are stored —
verified again on the live DB: `token_events` holds only CREATE (1,851)
and MIGRATION (140) rows, and `bundle_observations.insider_sell_pressure`
is NULL on every row. So dev_selling and insider_selling have **no honest
data source**. liquidity_deterioration was checked for an honest
definition from state the runner already has: it does not exist either —
`liquidity_snapshots` holds 30 sparse point-in-time rows total (no
per-mint trajectory at exit cadence), and `market_state_snapshots` are
reconstructed model state, not observed liquidity. Treating either as a
liquidity-deterioration signal would be fabrication.

**Fix / disposition — all three signals are DATA UNAVAILABLE, none live:**
`risk/exit_manager.py` defines `EXIT_SIGNAL_STATUS` (all three →
`"DATA UNAVAILABLE"`) and `EXIT_SIGNAL_NOTES` (why, per signal). The runner
publishes them verbatim in `PaperTrader.status_snapshot()`
(`runner/paper_trader.py:291`), which rides along on every dashboard
snapshot push as `snapshot["runner_status"]`. The runner still passes
`signals={}` — now an explicit, documented "no signal is fabricated"
choice in `_manage_exits`; the exit manager's signal branches remain for
callers that genuinely have stored sell data.

**Regression test:** `test_status_snapshot_reports_unavailable_and_off_models`
asserts all three signals report DATA UNAVAILABLE with notes in the
published snapshot.

## F-10 — Bankroll was not rebuilt on restart

**What the code did:** `balance()` derived solely from the in-memory
`_ledger`; `_restore_positions` restored positions but never the ledger,
so every restart reset balances to 10 SOL/strategy and a restored
position's sale credited proceeds against a cost never debited.

**Fix:** `PaperExecutor.rebuild_ledger()` (`execution/paper_executor.py:453`),
called by the runner at the start of `_restore_positions`. It replays
every recorded fill joined to its order: BUY delta = `−(price × quantity +
network_costs())`, SELL delta = `price × quantity − network_costs()`.
This is **exact**, not approximate: fill `price × quantity` is the gross
SOL that moved (buy) / net-of-venue-fee SOL received (sell), and the
simulated network cost is a deterministic constant
(`network_costs()` = 0.001505 SOL in `execution/transaction_costs.py`), so
the only tolerance needed is float summation order — stated in the rebuild
summary as `tolerance_sol = 1e-6`.

**Named gap:** simulated network charges for FAILED attempts have no fill
row and cannot be reconstructed. With the live `failure_rate = 0` there
are none; if the failure model is ever enabled, post-restart balances
will be higher than pre-restart balances by (failed attempts × 0.001505).

**Regression test:** `test_ledger_rebuilt_on_restart_reconciles` — builds
a full close, a partial sell on an open position, and an untouched open
position; snapshots the balance; a fresh executor on the same DB rebuilds
and matches within the stated tolerance; also asserts the tolerance value
and the replayed fill count (5).

**Live-DB validation (on a backup COPY, never the live DB):** restore
produced portfolio `launch_sniper:balanced` balance **9.29204060054276
SOL**, matching a direct independent fill replay of the copy to the last
digit (9.292040600542759). It differs from `10 + Σ recorded closed
net_pnl − open buy costs` by exactly **0.022575 SOL = 15 × 0.001505** —
15 live closed trades were closed under the old F-35 restore
approximation (basis without entry network cost), so their *recorded*
`net_pnl_sol` is overstated by one network cost each. Those rows are
history and were not rewritten; the fill replay is the self-consistent
figure.

## F-35 — Restart reset exit bookkeeping

**What the code did:** restored positions got `peak_price = entry_price`,
`sold_half_at_2x = False`, and cost basis `entry_price × quantity`
(dropping entry network costs).

**Fix:** additive nullable columns on `paper_positions` — `peak_price`,
`sold_half_at_2x`, `cost_basis_sol` (plus `variant` and `exit_stale*`,
below) — in `backend/database/schema.py`, with idempotent migration
entries in `backend/database/migrations.py` (`ensure_added_columns`,
already run by `build_session_factory`/`create_all` on every startup).
The executor writes them at buy, on every sell, and via
`sync_position_bookkeeping()` (`execution/paper_executor.py:217`) whenever
peak/sold-half/basis change (runner calls it when the peak moves and in
the confirm step). `_restore_positions` reads them back; realized
accumulators for an already-partially-sold lot are recomputed from its
recorded sell fills (`lot_realized`, `execution/paper_executor.py:544`).

**NULL rule for pre-existing rows (documented, nothing invented):**
NULL peak → entry price; NULL sold_half → False; NULL cost_basis →
`entry_price × quantity`. Live consequence, measured on the DB copy: the
5 open positions' restored bases sum to 0.236205 SOL vs the fill-exact
0.243729 SOL — each is understated by exactly one network cost
(0.001505), the documented approximation; their peaks restore to entry
price and sold_half to False, which matches their true state (none has
sold a partial leg; peaks were never persisted before).

**Regression test:** `test_exit_bookkeeping_survives_restart` — a position
with peak = 3× entry and sold_half = True survives a simulated restart
(new PaperTrader + `_restore_positions`) intact, basis included.

## F-33 — Exit triggers used spot, not exit value

**What the code did:** `_manage_exits` passed `state.spot_price` to
`ExitManager.evaluate`; `executor.valuation()` was never called by the
runner, so TP/SL/trailing/time triggers ignored own-size impact and exit
fees.

**Fix:** `_manage_exits` (`runner/paper_trader.py:1317`) now calls
`executor.valuation(pos, state)` and evaluates on
`estimated_exit_price` (full-position net exit, per token). The mark price
is recorded alongside in the closing trade's journal notes
(`mark_price`, `estimated_exit_price`, `mark_stale`, `mark_age_seconds`).

**Regression test:** `test_exit_triggers_use_estimated_exit_price` — a
500M-token position on the launch curve whose spot is 2.1× entry but whose
estimated exit price is only ~1.41× entry does NOT trigger the 2× partial
sale; symmetrically, a position whose spot is only −20% (no stop on spot)
but whose estimated exit is ~−46% DOES stop out.

## F-34 — No staleness gate + coverage hole for young positions

**What the code did:** the 30 s sweep only re-evaluated positions aged
≥ 3 h; a younger position whose mint stopped being observed received no
exit checks at all; missing state was skipped with a log line only.

**Fix:** `_sweep_time_exits` (`runner/paper_trader.py:1393`) now evaluates
**all** open positions on the sweep cadence regardless of age (it keeps
its name for compatibility; the docstring states the new contract).
`_manage_exits` computes mark age from the provider's
`last_observation_at`; beyond `EXIT_STALE_THRESHOLD_SECONDS = 120 s`
(matching the entry staleness threshold in `portfolio_limits.py`) — or
with no state at all — the position is flagged as a recorded, queryable
fact: `paper_positions.exit_stale = 1`, `exit_stale_at`,
`exit_stale_age_seconds` (`_flag_exit_stale`, `runner/paper_trader.py:1271`),
mirrored in `status_snapshot()["exit_stale_positions"]`, and cleared on
the first fresh-mark evaluation. Evaluation still runs on stale state, so
the time exit fires on stale data with `mark_stale` / `mark_age_seconds` /
`last_observation_at` recorded in the journal notes — a position is never
silently un-exitable. (This upgrades the old `mark_stale` journal-note
mechanism into a persisted fact; the journal notes are kept too.)

**Round-3 priority observation — verified still holding:**
`ingestion/historical_collector.py::priority_mints()` reads OPEN
`paper_positions` rows and polls those mints at the start of every
DexScreener cycle (regression-tested by
`tests/test_ingestion.py::test_open_position_mint_always_in_observation_priority`).
It keys off DB rows, so it is unaffected by the variant keying — restored
and variant positions are OPEN rows like any other. Interaction: priority
observation makes staleness rare; when a mint still goes stale, the
persisted flag + snapshot entry is the visible record and the sweep keeps
the position exitable.

**Regression test:** `test_exit_sweep_covers_young_position_and_flags_stale`
— a young, never-observed position is sweep-evaluated and its DB row
carries `exit_stale = 1` with a timestamp (and appears in the status
snapshot); a young position whose price crashed is stopped out by the
sweep (the old sweep skipped it entirely).

## F-63 — Sniper variants were not independent portfolios

**What the code did:** the three sniper variants (confirmed from
`strategies/launch_sniper.py::VARIANTS`: **balanced, strict,
dev_buy_zero**) shared one `strategy_id`, one ledger, one 5-position cap,
and `(strategy, mint)` position keys — 33,000 BUY decisions collapsed into
24 fills + hundreds of `duplicate_position_open` rejections.

**Fix:** portfolios are keyed by **(strategy, variant)**:
- `Order` gains `variant` (`execution/fill_engine.py`); the runner threads
  `decision.variant` through sizing, limits and the order
  (`_route_buy`, `runner/paper_trader.py:1153`). `ExitManager.execute_exit`
  and strategy-EXIT routing carry the position's variant on sell orders.
- `PaperExecutor` keys positions by `(portfolio_key, mint)` where
  `portfolio_key = "launch_sniper:balanced"` etc.; unvarianted strategies
  keep the bare strategy id as key, so all existing callers/tests keyed by
  strategy keep working. The ledger is per portfolio key; each variant
  portfolio gets its own 10 SOL bankroll (Document 1 independent bankroll;
  `strategies.yaml`'s identical-bankroll-for-fair-comparison, applied per
  variant). `balance(strategy, variant=...)`, `open_position(..., variant=...)`
  and `positions_for(key)` are the accessors; unqualified
  `open_position(strategy, mint)` still resolves a strategy's single
  position in a mint (used by strategy EXIT decisions, which carry no
  variant) and refuses to guess when ambiguous.
- Caps are per portfolio: the runner passes only the variant portfolio's
  positions to `PortfolioLimits.check_entry`, and daily-loss accounting is
  per variant (`PortfolioLimits.daily_realised_pnl(..., variant=...)`;
  `variant="legacy"` counts NULL-variant trades). Additive `variant`
  columns on `paper_orders`, `paper_positions`, `paper_trades` record the
  originating variant on every new row.

**Migration rule for live state (runs at next startup, inside
`rebuild_ledger` + `_restore_positions`; validated here only against a
backup copy of the live DB, never against the live DB):** a
position/trade/fill is attributed by, in order — (1) its recorded variant
column (post-Phase-7 rows), (2) the variant in its trade_journal entry
context (`entry_context.variant`, which the runner has always written at
entry), (3) fill-level timing/single-variant matching against its lot —
and anything still unattributable goes to the documented legacy portfolio
key **`launch_sniper:legacy`** with its own ledger seeded from its
recorded fills. Attribution only partitions the same fills, so totals
reconcile exactly: sum of portfolio deltas after migration == the
single-ledger delta before it.

**Attribution outcome on the live DB structure (from the copy):**
**104 of 104 trades and 104 of 104 positions attributed to `balanced`**
via journal entry contexts (backfilled into the new variant columns);
**0 to strict, 0 to dev_buy_zero, 0 to legacy.** The **5 currently open
positions** (ids 98, 99, 100, 103, 104) all restore under
`launch_sniper:balanced`, remain open and exitable, with the balanced
portfolio balance at 9.29204060054276 SOL (exact fill replay, see F-10).
Numbers will shift if the live runner trades before the coordinated
restart; the rule, not the count, is the contract.

**Regression tests:** `test_variant_portfolios_are_independent` (two
variants hold the same mint simultaneously; duplicate within a variant
still rejected; balances independent; 5 balanced positions block balanced
entries via the cap but not strict's) and `test_legacy_migration_reconciles`
(journal-attributed fills land in `launch_sniper:balanced`,
unattributed fills in `launch_sniper:legacy`, portfolio deltas sum to the
pre-migration delta within tolerance, variant backfilled onto the trade
row).

## F-19 / F-32 — Honest surfacing of the inert failure model and repricing

**What the code did:** `simulated_failure_rate` defaults to 0 and is never
set by the runner; landing repricing is real in the fill engine but the
live `ReconstructedStateProvider` implements no `intervening_trades` and
ignores `at_time`, so it is a no-op live. Nothing surfaced either fact.
No failure rate or intervening flow was invented.

**Fix:** `PaperExecutor.execution_status()` (`execution/paper_executor.py:200`)
reports, driven by the actual config/capability: `failure_model` =
`"OFF"` iff `failure_rate == 0` (else `"ON"`, with the rate), and
`landing_repricing` = `"NO-OP (no intervening-trades source)"` unless the
provider actually supplies `intervening_trades` (then `"ACTIVE"`). The
runner publishes it in `status_snapshot()["execution"]`, attached to every
dashboard snapshot push as `runner_status`.

**Regression tests:** `test_status_snapshot_reports_unavailable_and_off_models`
(live-shaped trader: OFF + NO-OP) and
`test_execution_status_reflects_actual_config` (a provider with
intervening trades + rate 0.5 reads ACTIVE + ON — proving the values are
derived, not constants).

## F-15 — Exit parameters in `risk_limits.yaml` were decorative

**What the code did:** the runner constructed `ExitManager()` with no
arguments; the YAML exit keys were merged only into `PortfolioLimits`,
which never reads them.

**Fix (chosen option: wire the YAML in — it makes config truthful with
the least risk, since the YAML values already coincide with the code
constants):** `risk.exit_manager.exit_params_from_limits()`
(`risk/exit_manager.py:91`) translates the merged limits dict into
constructor kwargs — including the one sign-convention conversion
(YAML `stop_loss_pct: 25` = percent loss → code `−25.0`) — and the runner
constructs `ExitManager(**exit_params_from_limits(self.limits))`. The
module constants remain only as fallbacks for absent keys / bare
construction, and `status_snapshot()["exit_manager"]` publishes the
effective values with `config_source` naming the YAML. Editing
`stop_loss_pct`, `trailing_stop_after_2x_pct` or `time_exit_hours` in
`config/risk_limits.yaml` now changes live exit behaviour at the next
restart.

**Regression test:** `test_exit_params_from_limits_yaml` (translation of
the real loaded YAML, sign conversion included) plus the exit_manager
section assertions in
`test_status_snapshot_reports_unavailable_and_off_models`.

---

## Files changed

- `execution/paper_executor.py` — F-07 accumulators + close PnL, F-08
  confirm wrapper, F-10 `rebuild_ledger`, F-35 bookkeeping sync, F-63
  portfolio keys/ledger/accessors + variant attribution + `lot_realized`,
  F-19/F-32 `execution_status`, unconditional close-removal fix.
- `execution/fill_engine.py` — `Order.variant` only.
- `risk/exit_manager.py` — F-08 side-effect-free `evaluate` +
  `confirm_partial_exit`, F-09 `EXIT_SIGNAL_STATUS`/`EXIT_SIGNAL_NOTES`,
  F-15 `exit_params_from_limits`, sell orders carry the position variant.
- `risk/portfolio_limits.py` — per-variant daily-loss accounting and
  `check_entry(..., variant=...)`.
- `runner/paper_trader.py` — F-15 ExitManager wiring, F-09/F-19/F-32/F-34/
  F-63 `status_snapshot` + snapshot-push integration, F-10/F-35/F-63
  `_restore_positions`, F-63 `_route_buy` variant threading +
  `_route_strategy_exit`, F-33 exit-value evaluation in `_manage_exits`,
  F-34 all-ages sweep + persisted staleness flags, F-08 confirm call.
- `backend/database/schema.py` — additive nullable columns: `variant` on
  `paper_orders`/`paper_positions`/`paper_trades`; `peak_price`,
  `sold_half_at_2x`, `cost_basis_sol`, `exit_stale`, `exit_stale_at`,
  `exit_stale_age_seconds` on `paper_positions`.
- `backend/database/migrations.py` — the same columns registered in
  `ADDED_COLUMNS` (the project's existing idempotent startup-migration
  pattern; additive only).
- `tests/test_phase7_executor.py` — NEW: 12 regression tests listed above.
- `tests/test_risk.py` — one test updated to the F-08 confirm-step
  semantics (it previously encoded the bug).
- `research/phase7/worker_b_executor.md` — this report.

Not touched (other worker's remit): `execution/bonding_curve_simulator.py`,
`execution/pumpswap_simulator.py`, `execution/transaction_costs.py`,
`execution/price_impact.py`. No recorded paper_orders/paper_fills/
paper_positions/paper_trades history was rewritten; migrations are
additive only. The systemd service was not restarted.
