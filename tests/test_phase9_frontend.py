"""Phase 9 (2026-11-26) — dashboard frontend truthfulness.

Covers, against the real deployed app.js executed under node:
- heartbeat age computed in the browser from the heartbeat TIMESTAMP
  (frozen clock), preferring heartbeat_at and falling back to a
  parseable heartbeat; no timestamp -> NO HEARTBEAT RECORDED path;
- zero-is-data: counts of 0 render "0", never swallowed by truthiness;
- stale marking when generated_at is older than 10 minutes;
- missing snapshot sections render the explicit UNAVAILABLE panel;
- the state taxonomy (NO OPPORTUNITIES / DATA SOURCE UNAVAILABLE /
  UNVALIDATED / FAILING / NO ACTIVE ALERTS);
- the round-4 unreachable behaviour is intact (no static fallback,
  no snapshot.json reference anywhere in the frontend);
- cache-bust bumped to r5 (Phase 9); r6 on 2026-11-27 for the Winning
  Trades panel — the pin test below was updated with the bump.
"""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest

PROJECT_ROOT = __file__.rsplit("/tests/", 1)[0]
FRONTEND = PROJECT_ROOT + "/dashboard/frontend"


def _app_js() -> str:
    with open(FRONTEND + "/app.js") as f:
        return f.read()


def _harness() -> str:
    """Extract the real formatters + the delimited pure-helper block
    from app.js so tests run the deployed code, not a copy."""
    src = _app_js()
    parts = []
    for name in ("esc", "num", "pnl", "chip"):
        m = re.search(rf"^const {name} = .*;$", src, flags=re.M)
        assert m, f"formatter {name} not found in app.js"
        parts.append(m.group(0))
    start = src.index("function count(v)")
    end = src.index("/* PURE-HELPERS-END */")
    parts.append(src[start:end])
    return "\n".join(parts)


_DRIVER = r"""
function assert(cond, msg) { if (!cond) { console.error("FAIL: " + msg); process.exit(1); } }
const NOW = Date.parse("2026-11-26T12:00:00Z");

// --- heartbeat age from timestamp, frozen clock ---
assert(heartbeatTs({heartbeat_at: "2026-11-26T11:58:00Z", heartbeat: "2026-11-26T10:00:00Z"}) === Date.parse("2026-11-26T11:58:00Z"), "heartbeat_at preferred");
assert(heartbeatAgeMs({heartbeat_at: "2026-11-26T11:58:00Z"}, NOW) === 120000, "age computed from timestamp");
assert(heartbeatTs({heartbeat: "2026-11-26T11:59:30Z"}) === Date.parse("2026-11-26T11:59:30Z"), "heartbeat fallback when parseable");
assert(heartbeatTs({heartbeat: "never"}) === null, "non-timestamp heartbeat rejected");
assert(heartbeatTs({}) === null, "no heartbeat -> null");
assert(heartbeatAgeMs({}, NOW) === null, "no heartbeat -> null age");
assert(fmtAge(120000) === "2m 00s" && fmtAge(5000) === "5s" && fmtAge(3661000) === "1h 01m", "fmtAge formats");

// --- zero is data ---
assert(count(0) === "0", "count(0) renders 0");
assert(count(7) === "7", "count(7)");
assert(count(null) === "UNAVAILABLE" && count(undefined) === "UNAVAILABLE", "missing count is explicit");
const stratHtml = strategyStatusHtml([
  {id: "s1", name: "launch_sniper", status: "EVALUATING", missing_data: [],
   decisions_total: 12, buy_decisions_total: 0, positions_total: 0, last_decision_at: "2026-11-26T11:00:00Z",
   variants: {
     balanced: {open_positions: 0, closed_trades: 0, wins: 0, net_pnl_sol: 0},
     dev_buy_zero: {open_positions: 0, closed_trades: 0, wins: 0, net_pnl_sol: null},
     strict: {open_positions: 0, closed_trades: 2, wins: 0, net_pnl_sol: -0.5, gate_status: "FAILING"}}},
  {id: "s2", name: "deployer_follow", status: "DATA_SOURCE_UNAVAILABLE",
   missing_data: ["bundle data unavailable (free data)", "holder snapshots missing"],
   decisions_total: 0, buy_decisions_total: 0, positions_total: 0, last_decision_at: null},
], "2026-11-26T11:59:00Z");
assert(stratHtml.includes(">0<"), "zero counts render as 0 in strategy table");
assert(stratHtml.includes("NO OPPORTUNITIES"), "EVALUATING + 0 buys -> NO OPPORTUNITIES");
assert(stratHtml.includes("DATA SOURCE UNAVAILABLE"), "data-source state chip");
assert(stratHtml.includes("bundle data unavailable (free data)"), "missing_data reasons verbatim");
assert(stratHtml.includes("holder snapshots missing"), "missing_data reasons verbatim 2");
assert(stratHtml.includes("UNVALIDATED"), "dev_buy_zero variant shows UNVALIDATED");
assert(stratHtml.includes("FAILING"), "strict variant shows its gate state");
assert(stratHtml.includes("NOT MEASURED"), "null variant PnL is NOT MEASURED, not blank/dash");
assert(strategyState({status: "DISABLED", decisions_total: 3, buy_decisions_total: 1}) === "STRATEGY DISABLED", "disabled state");
assert(strategyState({status: "EVALUATING", decisions_total: 0, buy_decisions_total: 0}) === "INSUFFICIENT DATA", "0 decisions -> INSUFFICIENT DATA");
assert(strategyState({status: "RISK_BLOCKED", decisions_total: 3, buy_decisions_total: 0}) === "RISK BLOCKED", "risk state");

// --- stale marking ---
assert(isSnapshotStale({generated_at: "2026-11-26T11:49:59Z"}, NOW) === true, "11 min old snapshot is stale");
assert(isSnapshotStale({generated_at: "2026-11-26T11:55:00Z"}, NOW) === false, "5 min old snapshot is fresh");
assert(isSnapshotStale({}, NOW) === true, "missing generated_at cannot be proven fresh");
assert(asOfHtml({generated_at: "2026-11-26T11:00:00Z"}, NOW).includes("STALE"), "as-of line marks STALE");
assert(!asOfHtml({generated_at: "2026-11-26T11:59:00Z"}, NOW).includes('chip-STALE stale-chip"'), "fresh as-of chip hidden");

// --- missing sections render UNAVAILABLE, never blank/crash ---
for (const [fn, name] of [[strategyStatusHtml, "strategy_statuses"], [executionAssumptionsHtml, "execution_assumptions"], [experimentResultsHtml, "experiment_results"], [dataQualityHtml, "data_quality"], [alertsSectionHtml, "alerts"]]) {
  const h = fn(undefined, "2026-11-26T11:59:00Z");
  assert(h.includes("UNAVAILABLE — section not present in snapshot (generated 2026-11-26T11:59:00Z)"), name + " missing-section panel");
  assert(fn(null, undefined).includes("UNAVAILABLE"), name + " missing generated_at still explicit");
}

// --- execution assumptions labelled as model, exits verbatim ---
const execHtml = executionAssumptionsHtml({failure_model: "30% of paper fills fail", landing_repricing: "repriced at landing slot",
  signal_exits: {time_exit: {status: "ACTIVE", reason: "modelled"}, bad_exit: {status: "REJECTED", reason: "no liquidity model"}}}, "t");
assert(execHtml.includes("MODEL ASSUMPTIONS — not live capabilities"), "assumptions banner");
assert(execHtml.includes("30% of paper fills fail"), "failure model verbatim");
assert(execHtml.includes("EXECUTION REJECTED"), "rejected exit uses taxonomy label");

// --- experiment results: FAILING stays FAILING, gates verbatim ---
const expHtml = experimentResultsHtml({configurations: [
    {name: "cfg-a", trade_count: 0, expectancy: null, profit_factor: null, net_pnl_sol: 0, win_rate: 0, gates_passed: 0, gate_status: "FAILING"}],
  deployer_rerun_verdict: "RERUN: deployer edge did not reproduce",
  strategy_gates: {launch_sniper: {status: "FAILING", reason: "PF below gate"}, dev_snipe: {status: "UNVALIDATED", reason: "no forward sample"}}}, "t");
assert(expHtml.includes("FAILING"), "config gate FAILING shown");
assert(expHtml.includes("UNVALIDATED"), "per-strategy UNVALIDATED shown");
assert(expHtml.includes("RERUN: deployer edge did not reproduce"), "deployer verdict verbatim");
assert(expHtml.includes(">0<"), "zero trades / zero gates render as 0");

// --- data quality: classification zeros are data ---
const dqHtml = dataQualityHtml({classifications: {CONFIRMED: 0, OBSERVED: 5, RECONSTRUCTED: 0, INFERRED: 2, UNKNOWN: 0},
  slot_coverage_pct: 87.5, completeness: 0.5, providers: [{provider: "helius", status: "DISABLED", detail: "no key configured"}]}, "t");
assert(dqHtml.includes(">0<"), "zero classification counts render 0");
assert(dqHtml.includes("87.5%"), "slot coverage percent");
assert(dqHtml.includes("50.0%"), "completeness fraction rendered as percent");
assert(dqHtml.includes("DISABLED") && dqHtml.includes("helius"), "helius DISABLED shown");

// --- Worker A real shapes (phase-9 snapshot sections) ---
// runner_status is PREFERRED over execution_assumptions and labelled live.
const runnerStatus = {
  execution: {simulated_failure_rate: 0, failure_model: "OFF", landing_repricing: "NO-OP (no intervening-trades source)", intervening_trades_source: false},
  exit_signals: {dev_selling: {status: "DATA UNAVAILABLE", note: "no sell/trade events are stored"},
                 insider_selling: {status: "DATA UNAVAILABLE", note: "no insider sell pressure data"},
                 liquidity_deterioration: {status: "DATA UNAVAILABLE", note: "no per-mint liquidity time series"}},
  exit_manager: {variant: "creator_baseline", stop_loss_pct: -25, take_profit_pct: 100, trailing_stop_pct: 40, time_exit_hours: 3, config_source: "config/risk_limits.yaml"},
  portfolios: {"launch_sniper:balanced": {balance_sol: 49.5, open_positions: 0}}};
const execSection = {availability: "NOT PERSISTED — runner-memory only", failure_model: "OFF",
  landing_repricing: "NO-OP (no intervening-trades source)",
  exit_signals: {dev_selling: {status: "DATA UNAVAILABLE", note: "fallback note"}}};
const liveHtml = executionPanelHtml(runnerStatus, execSection, "t");
assert(liveHtml.includes("LIVE RUNNER-REPORTED VALUES"), "runner_status labelled live");
assert(liveHtml.includes("NO-OP (no intervening-trades source)"), "live landing repricing verbatim");
assert(liveHtml.includes("no sell/trade events are stored"), "live exit note verbatim");
assert(liveHtml.includes("creator_baseline") && liveHtml.includes("time_exit_hours"), "exit manager settings shown");
assert(liveHtml.includes("launch_sniper:balanced") && liveHtml.includes(">0<"), "portfolio open count 0 renders");
assert(!liveHtml.includes("fallback note"), "fallback section NOT used when runner_status present");
const fbHtml = executionPanelHtml(null, execSection, "t");
assert(fbHtml.includes("NOT PERSISTED"), "fallback labelled NOT PERSISTED");
assert(fbHtml.includes("fallback note"), "fallback exit_signals key read");
assert(executionPanelHtml(null, null, "2026-11-26T11:59:00Z").includes("UNAVAILABLE — section not present in snapshot"), "both absent -> UNAVAILABLE panel");
assert(executionPanelHtml({}, execSection, "t").includes("NOT PERSISTED"), "empty runner_status falls back");

// Real experiment_results shape: closed_n / expectancy_pct / net_sol / gates_passed bool.
const realExp = experimentResultsHtml({
  source: "backtesting/PHASE8_RESULTS.json", as_of: "2026-11-26 19:59:49 UTC",
  configurations_split: "test", configurations_costs: "Phase 7 costs",
  configurations: [{config: "FULL", label: "FULL — current stack", closed_n: 379, win_pct: 2.37,
                    expectancy_pct: -14.74, profit_factor: 0.175, net_sol: -2.762, gates_passed: false}],
  corrected_deployer_rerun: {verdict: "STANDS — Phase 5's conclusion stands", cost_basis: "Phase-5-exact",
    full_population: {unfiltered: {expectancy_pct: -7.97, profit_factor: 0.342, closed_n: 1948},
                      corrected_asof_gate: {expectancy_pct: -9.45, profit_factor: 0.188, closed_n: 1869}},
    test_split: {unfiltered: {expectancy_pct: -9.49, profit_factor: 0.241, closed_n: 478},
                 corrected_asof_gate: {expectancy_pct: -8.83, profit_factor: 0.243, closed_n: 446}}},
  per_strategy_gate_status: [
    {strategy: "launch_sniper", variant: "balanced", status: "FAILING", reason: "fails the Part 22 gates"},
    {strategy: "launch_sniper", variant: "dev_buy_zero", status: "UNVALIDATED", reason: "0 closed trades at Phase 8"}]}, "t");
assert(realExp.includes("379"), "real closed_n rendered");
assert(realExp.includes("-14.74%"), "real expectancy_pct rendered");
assert(realExp.includes("FAILING"), "gates_passed false -> FAILING");
assert(realExp.includes("STANDS — Phase 5&#39;s conclusion stands"), "rerun verdict verbatim (apostrophe HTML-escaped by esc)");
assert(realExp.includes("1948") && realExp.includes("corrected_asof_gate"), "rerun arms rendered");
assert(realExp.includes("dev_buy_zero") && realExp.includes("UNVALIDATED"), "per-strategy gate list rendered");

// Real data_quality shape: classification_counts + token_slot_coverage_pct + helius {name, reason}.
const realDq = dataQualityHtml({classification_counts: {CONFIRMED: 10, OBSERVED: 0, RECONSTRUCTED: 3, INFERRED: 0, UNKNOWN: 1, UNCLASSIFIED_PRE_PHASE3: 7},
  token_slot_coverage_pct: 5.88, provenance_completeness: {event_time_pct: 99.1, slot_pct: 88.0, processed_at_pct: 100.0},
  events_total: 21, providers: [{provider: "solana_public_rpc", status: "ok", detail: "probe ok"},
                                {name: "helius", status: "DISABLED", reason: "no account/key — signup refused"}]}, "t");
assert(realDq.includes("5.9%") || realDq.includes("5.88%"), "token slot coverage rendered from data");
assert(realDq.includes("UNCLASSIFIED_PRE_PHASE3"), "extra classification class rendered");
assert(realDq.includes("helius") && realDq.includes("DISABLED") && realDq.includes("no account/key — signup refused"), "helius DISABLED with reason verbatim");

// Real strategy_statuses shape: {strategies, variants:{launch_sniper:{...variant_note}}}.
const realStrat = strategyStatusHtml({as_of: "t", strategies: [
    {id: "launch_sniper", name: "Launch Sniper", status: "EVALUATING", missing_data: [],
     decisions_total: 500, buy_decisions_total: 40, positions_total: 3, last_decision_at: "2026-11-26 11:00:00"}],
  variants: {launch_sniper: {balanced: {open_positions: 1, closed_trades: 104, wins: 3, net_pnl_sol: -1.25},
                             dev_buy_zero: {open_positions: 0, closed_trades: 1, wins: 0, net_pnl_sol: 0.5},
                             variant_note: "Rows with NULL variant are pre-Phase-7 rows"}}},
  "t", {balanced: "FAILING", dev_buy_zero: "UNVALIDATED"});
assert(realStrat.includes("104"), "variant closed count from data");
assert(realStrat.includes("FAILING"), "variant gate from experiment gate map");
assert(realStrat.includes("Rows with NULL variant are pre-Phase-7 rows"), "variant_note shown as note, not a row");
assert(!realStrat.includes("<td>launch_sniper — variant_note</td>"), "variant_note is not rendered as a variant row");

// Real alerts shape: {count: 0, alerts: []}.
assert(alertsSectionHtml({as_of: "t", count: 0, alerts: []}, "t").includes("NO ACTIVE ALERTS"), "real empty alerts shape");

// --- alerts: explicit empty state ---
assert(alertsSectionHtml([], "t").includes("NO ACTIVE ALERTS"), "empty alerts explicit");
assert(alertsSectionHtml({alerts: []}, "t").includes("NO ACTIVE ALERTS"), "wrapped empty alerts explicit");
assert(alertsSectionHtml([{severity: "CRITICAL", message: "runner down", at: "2026-11-26T11:00:00Z"}], "t").includes("runner down"), "alert message rendered");

console.log("ALL_OK");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_phase9_pure_helpers_under_node(tmp_path):
    script = tmp_path / "phase9.js"
    script.write_text(_harness() + "\n" + _DRIVER)
    out = subprocess.run(["node", str(script)], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert "ALL_OK" in out.stdout


def test_no_static_fallback_remains():
    src = _app_js()
    assert "snapshot.json" not in src
    assert "LIVE DATA UNREACHABLE" in src
    assert "CANNOT REACH LIVE DATA" in src
    with open(FRONTEND + "/index.html") as f:
        assert "snapshot.json" not in f.read()


def test_heartbeat_tick_and_no_heartbeat_wording():
    src = _app_js()
    assert "setInterval(tickHeader, 1000)" in src
    assert "NO HEARTBEAT RECORDED" in src
    assert "heartbeat_at" in src and "heartbeatAgeMs" in src
    # staleness bounds: 15 min heartbeat, 10 min snapshot
    assert "900000" in src and "600000" in src


def test_stale_banner_and_as_of_present():
    src = _app_js()
    assert "STALE" in src and "isSnapshotStale" in src and "asOfHtml" in src
    with open(FRONTEND + "/index.html") as f:
        html = f.read()
    assert 'id="stale-banner"' in html


def test_assets_cache_busted_r6():
    # r5 in Phase 9 (2026-11-26); bumped to r6 on 2026-11-27 for the
    # Winning Trades panel (owner-directed showcase) so browsers fetch
    # the new app.js instead of the cached r5 build.
    with open(FRONTEND + "/index.html") as f:
        html = f.read()
    assert "app.js?v=r6-20261127" in html
    assert "styles.css?v=r6-20261127" in html


def test_new_views_registered_and_per_view_error_isolation():
    src = _app_js()
    for view in ("execution", "dataquality", "alerts"):
        assert f'["{view}"' in src
    assert "SYSTEM ERROR" in src
    # per-view rendering is wrapped so one bad section cannot blank the page
    assert "try {" in src and "systemErrorHtml(currentView, e)" in src


def test_zero_swallowing_patterns_removed_from_counts():
    src = _app_js()
    # the old fabricated-zero defaults in the command center are gone
    assert "?? 0" not in src
    # count() is the formatter used for the audited count cells
    assert src.count("count(") >= 15
