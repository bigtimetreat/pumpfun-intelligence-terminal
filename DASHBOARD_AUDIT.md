# DASHBOARD AUDIT — Phase 9: Dashboard and Operational Reporting

Date: 2026-11-26. Scope: dashboard/ + monitoring/ display chain, per
PHASE_09_DASHBOARD.md. PAPER-ONLY throughout; no live trading exists or
was added.

## The chain every field was traced through

local DB column → `dashboard/sync.py::build_snapshot()` (from
`backend/api/dashboard.py` read functions) → runner push (authenticated
POST, ~5 min cycle; the runner additionally injects `runner_status`
from its own memory at push time) → Cloudflare D1 `pf-term-db` →
Worker API `https://pf-term-api.bigtimetreat.workers.dev/api/snapshot`
→ page render at https://pfterm.pages.dev (frontend fetches the Worker
API only; the round-4 removal of the static fallback was re-verified —
no `snapshot.json` reference exists anywhere in the frontend).

## What was built

Five new snapshot sections (Worker A, data layer) and three new views
plus one new panel (Worker B, frontend):

| Section | Source (file / function / table) | Live-verified value (2026-11-26 21:53–21:57 UTC) |
|---|---|---|
| `strategy_statuses` | `strategies/status.py::strategy_statuses` (availability probes + `strategy_decisions`) + `_variant_breakdown()` in `dashboard/sync.py` from `paper_positions.variant` / `paper_trades.variant` | launch_sniper EVALUATING, 219,019 decisions / 79,078 buy decisions; graduation_dip DATA_SOURCE_UNAVAILABLE (missing: liquidity lock/burn observation; per-trade sell/buy series); momentum_confirmation DATA_SOURCE_UNAVAILABLE (missing: per-trade unique-buyer series); wallet_following DATA_SOURCE_UNAVAILABLE (missing: followed-wallet activity stream; wallet risk-adjusted stats); hybrid_adaptive EVALUATING, 0 buys |
| `strategy_statuses.variants.launch_sniper` | same as above | balanced: 5 open / 104 closed / 0 wins / −0.4666 SOL · dev_buy_zero: 5 open / 1 closed / 0 wins / −0.018117 SOL · strict: 0 / 0 / 0 / 0.0 SOL (zeros rendered as zeros) |
| `execution_assumptions` | NOT PERSISTED anywhere readable — labelled `"availability": "NOT PERSISTED — runner-memory only"`, values verified from the code the live runner runs (`execution/paper_executor.py`, `risk/exit_manager.py::EXIT_SIGNAL_STATUS`) | failure_model OFF, simulated_failure_rate 0.0, landing_repricing "NO-OP (no intervening-trades source)", all three exit signals DATA UNAVAILABLE with verbatim reasons |
| `runner_status` (pre-existing, runner-injected) | `runner/paper_trader.py::_push_snapshot` from live executor/exit-manager state | execution {failure_model OFF, landing_repricing NO-OP, simulated_failure_rate 0, intervening_trades_source false}; exit_signals 3 × DATA UNAVAILABLE with notes; exit_manager {creator_baseline, SL −25%, TP +100%, trailing 40%, time exit 3 h}; portfolios per variant. Frontend renders the Execution Assumptions view preferentially from this live source, falling back to `execution_assumptions` |
| `experiment_results` | `backtesting/PHASE8_RESULTS.json` parsed at build time (fallback: EXPERIMENT_RESULTS.md numbers with source citation) | Five configs, all gates_passed **false** (FULL: 379 closed, win 2.37%, expectancy −14.74%, PF 0.1754, −2.7625 SOL, DD 14.74%, unsellable 4.53%); corrected deployer rerun verdict STANDS (full pop. PF 0.1883 corrected vs 0.3416 unfiltered; test 0.2427 vs 0.2412); per-strategy gates: balanced FAILING; graduation_dip / momentum_confirmation / wallet_following / hybrid_adaptive / strict / dev_buy_zero UNVALIDATED with reasons |
| `data_quality` | `ingestion/data_quality.py::ingestion_quality()` (read-only) + provider semantics | Classification: CONFIRMED 45, OBSERVED 1,633, RECONSTRUCTED 0, INFERRED 0, UNKNOWN 0, UNCLASSIFIED_PRE_PHASE3 1,369 (zeros are data, shipped as 0); token slot coverage 5.71% computed live (moves with the token set; Phase 3's 7.92% was measured on the then-smaller set — the dashboard renders the live value, never the historical one); Helius appended as {status: DISABLED, reason: no account/key — signup refused (DATA_PROVIDER_AUDIT.md §1.5)} — never shown healthy |
| `alerts` | `monitoring/alerts.py::check_alerts()` (side-effect-free; `emit_alerts` never called) | count 0 → frontend renders the explicit state NO ACTIVE ALERTS |
| `heartbeat_at` (new top-level alias) | `command_center().last_heartbeat` — verified already the raw ISO timestamp, not a stored age | e.g. 2026-11-26T21:57:16Z in the runner-pushed snapshot; frontend computes age at view time |

## Frontend rules now enforced (app.js, cache-bust r5-20261126)

- **True heartbeat age**: computed in the browser from the heartbeat
  timestamp (`heartbeat_at` preferred), re-rendered every 1 s. No
  stored age string is displayed. No timestamp → "NO HEARTBEAT
  RECORDED". Age ≥ 15 min → OFFLINE presentation.
- **Freshness**: every view carries an as-of line (snapshot
  `generated_at` + live snapshot age). Snapshot older than 10 min
  (2× the push interval) → prominent STALE banner, panels dimmed/
  outlined and chipped STALE; unparseable `generated_at` is treated
  as stale (cannot be proven fresh). Fetch failure → the round-4
  LIVE DATA UNREACHABLE state (unchanged, re-verified by grep + test).
- **Zero is data**: formatters audited; `count()` renders 0 as "0"
  everywhere (the old `?? 0` fabrications and truthiness-swallowing
  `|| "—"` patterns were removed across Command Center, Scanner,
  Deployers, Graph, Strategies, Backtesting, Timing). Missing data
  renders as an explicit word (UNAVAILABLE / NOT MEASURED /
  "n/a (free data)") — never a blank cell, never a bare dash for a
  count.
- **State taxonomy**, one distinct chip class each: NO OPPORTUNITIES /
  INSUFFICIENT DATA / STRATEGY DISABLED / RISK BLOCKED / EXECUTION
  REJECTED / PROVIDER UNAVAILABLE / DATA SOURCE UNAVAILABLE /
  SYSTEM ERROR. Mapping from strategy status + counts
  (`strategyState()`): DSU statuses → DATA SOURCE UNAVAILABLE with
  `missing_data` reasons verbatim; 0 decisions → INSUFFICIENT DATA;
  evaluating with 0 buy decisions → NO OPPORTUNITIES. A strategy with
  0 trades shows "0" + its reason — never an empty performance row,
  never implied to be trading.
- **Error isolation**: each view renders inside try/catch; a malformed
  section renders a SYSTEM ERROR panel for that view only. A missing
  section renders "UNAVAILABLE — section not present in snapshot
  (generated <time>)".

## Analytics fix (Phase 8 finding B-7)

Daily/weekly reports counted OPEN trades as 0-PnL losses, deflating
win rates. Root: shared helper `backtesting/performance_metrics.py`.
Fix: win rate computed over **closed trades only** (UNSELLABLE counts
as closed/terminal), n = closed count; `Metrics` gains
`closed_trades`/`open_trades`; daily report and strategy comparison
show open trades as their own count/columns; weekly review states the
convention. Before: 1 closed win + 1 open → 50.00% (n=2). After:
**100.00% (n=1)**, open count 1. Regression-tested.

## Incidents during this phase (recorded, not hidden)

1. **VM reboot 21:01 UTC wiped the systemd units again** (they live
   outside the persistent home — the known Phase 3 hazard). The
   runner was down ~36 min; heartbeat went stale and the dashboard
   showed it truthfully. Units reinstalled from
   `scripts/systemd/`, timers re-enabled, runner ALIVE (heartbeat
   ~11 s at first check), 10 open positions intact.
2. **One coordinated runner restart (21:52 UTC)** — the only one this
   phase — so the running runner loaded the new snapshot builder.
   Verified after: heartbeat 2.7 s, 10 open positions, 105 closed
   trades.
3. A coordinator manual snapshot push (21:53 UTC) temporarily lacked
   `runner_status` (only the runner injects it); the runner's own
   21:57 UTC push restored it alongside all new sections — verified
   live. This is also the designed frontend fallback path
   (execution_assumptions) exercised in production once.

## Verification (coordinator, first-hand)

- Test suite: **312 passed (baseline) → 331 passed, 0 failed**
  (12 new in tests/test_phase9_snapshot.py, 7 new in
  tests/test_phase9_frontend.py; the round-4 cache-bust pin updated
  r4→r5 with the reason recorded in the test).
- Deploy: Pages deployment https://c4f3076c.pfterm.pages.dev;
  https://pfterm.pages.dev serves `app.js?v=r5-20261126` /
  `styles.css?v=r5-20261126`; deployed app.js byte-identical to source.
- Live API snapshot (runner-pushed, 21:57:24 UTC): all five new
  sections present with the values in the table above; `runner_status`
  present; `system_online` true; heartbeat_at fresh.
- Runner at close: ALIVE, heartbeat ~6 s, 3,053 tokens tracked,
  **10 open paper positions intact**.

## Honest omissions — could NOT be made truthful with available data

1. **`execution_assumptions` as live values from the DB**: the
   executor's status exists only in runner memory. The DB-built
   section is labelled NOT PERSISTED and carries code-verified
   constants; the *live* values reach the dashboard only via the
   runner-injected `runner_status`, which the frontend prefers.
   Persisting executor status to a table is the clean fix — proposed,
   not done (would touch runner code mid-flight).
2. **`price(null)` still renders "—"**: pinned by a round-2 regression
   test; a price is not a count. Left as-is deliberately; flagged for
   an owner decision.
3. **Data-quality "completeness"**: no single completeness scalar
   exists in the source data; the panel shows
   `provenance_completeness` (event_time/slot/processed_at %) rather
   than an invented combined number.
4. **Variant gate states** are cross-read from
   `experiment_results.per_strategy_gate_status` (no gate field exists
   inside `strategy_statuses`); if that section is absent, variants
   fall back to the Part 22 UNVALIDATED labelling.
5. **Provider reconnect counts / ingestion & processing latency**
   (spec display list): provider health rows record status +
   last-success, but no reconnect counter or latency percentiles are
   persisted per provider in a form the snapshot can truthfully
   publish; the Data Quality view shows what `ingestion_quality()`
   actually measures. Not fabricated.
