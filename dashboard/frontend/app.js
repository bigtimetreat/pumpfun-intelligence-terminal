"use strict";
/* Pump.fun AI Trading Intelligence Terminal — PAPER TRADING ONLY.
   Read-only display. All P&L shown is SIMULATED. No secrets in this file.
   Data source: Worker API GET {PF_API_BASE}/api/snapshot ONLY. There is
   deliberately NO static fallback: if the live API cannot be reached the
   page shows an explicit LIVE DATA UNREACHABLE state instead of rendering
   stale build-time data as if it were current (round 4, 2026-11-25).
   Phase 9 (2026-11-26): true heartbeat age computed at view time and
   ticked every second, snapshot-staleness marking, zero-is-data
   formatters (a count of 0 renders "0"; missing data renders an explicit
   word, never a blank or a bare dash), a distinct state taxonomy, and
   defensive panels for the strategy_statuses / execution_assumptions /
   experiment_results / data_quality / alerts snapshot sections. */
const API_BASE = (window.PF_API_BASE || "").replace(/\/$/, "");
const VIEWS = [
  ["command", "Command Center"], ["scanner", "Live Token Scanner"],
  ["deployers", "Deployer Intelligence"], ["graph", "Wallet Graph"],
  ["auditor", "Token Auditor"], ["trades", "Live Paper Trades"],
  ["strategies", "Strategy Comparison"], ["execution", "Execution Assumptions"],
  ["timing", "Entry Timing Experiment"],
  ["backtesting", "Backtesting"], ["operations", "System Operations"],
  ["dataquality", "Data Quality"], ["alerts", "Alerts"],
  ["journal", "Trade Journal"], ["experiments", "Experiment Lab"],
];
let SNAP = null, currentView = "command", auditorMint = "";

const $ = (s) => document.querySelector(s);
/* esc: missing/empty text renders as the explicit word UNAVAILABLE —
   never a blank cell (phase 9 zero-is-data audit). */
const esc = (v) => (v == null || v === "" ? "UNAVAILABLE" : String(v).replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])));
/* num: a measured 0 renders "0.0000"; missing/non-numeric renders
   UNAVAILABLE, never a bare dash. */
const num = (v, d = 4) => (v == null || isNaN(v) ? "UNAVAILABLE" : Number(v).toFixed(d));
// Token prices on pump.fun are ~1e-8 SOL: fixed 6dp renders them as
// 0.000000, which reads as zero. Use exponential notation below 1e-4.
// NOTE: price(null) stays "—" — pinned by the round-2 regression test;
// a price is not a count, and an unmeasured price is not a zero.
const price = (v) => (v == null || isNaN(v) ? "—" : (v !== 0 && Math.abs(v) < 0.0001 ? Number(v).toExponential(3) : Number(v).toFixed(6)));
const pnl = (v) => v == null || isNaN(v) ? "UNAVAILABLE" : `<span class="${v >= 0 ? "pos" : "neg"}">${v >= 0 ? "+" : ""}${num(v)} SOL</span>`;
const chip = (s) => { const t = s == null || s === "" ? "UNKNOWN" : String(s); return `<span class="chip chip-${t.replace(/[^A-Za-z0-9]+/g, "-")}">${esc(t)}</span>`; };
const empty = (msg) => `<div class="empty">${esc(msg)}</div>`;
const table = (heads, rows) => rows.length
  ? `<table><thead><tr>${heads.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`
  : empty("No data yet — the local engine has not recorded anything for this view.");
function sparkline(curve, w = 220, h = 48) {
  if (!curve || curve.length < 2) return `<span class="mono">insufficient data</span>`;
  const vals = curve.map((p) => p.equity_sol);
  const min = Math.min(...vals, 0), max = Math.max(...vals, 0), span = (max - min) || 1;
  const pts = vals.map((v, i) => `${(i / (vals.length - 1)) * w},${h - ((v - min) / span) * (h - 4) - 2}`).join(" ");
  return `<svg class="spark" width="${w}" height="${h}"><polyline fill="none" stroke="#f5b301" stroke-width="1.5" points="${pts}"/></svg>`;
}

/* PURE-HELPERS-START — pure, DOM-free helpers (also exercised directly
   by tests/test_phase9_frontend.py under node). They depend only on
   esc/num/pnl/chip above. */
/* count: ZERO IS DATA — 0 renders "0"; missing/non-numeric renders
   UNAVAILABLE. Never use truthiness fallbacks or nullish-zero
   defaults for counts. */
function count(v) {
  if (v == null || typeof v === "boolean" || v === "" || isNaN(Number(v))) return "UNAVAILABLE";
  return String(Number(v));
}
function fmtAge(ms) {
  if (ms == null || isNaN(ms)) return "UNAVAILABLE";
  let s = Math.max(0, Math.floor(ms / 1000));
  if (s < 60) return s + "s";
  const m = Math.floor(s / 60);
  if (m < 60) return m + "m " + String(s % 60).padStart(2, "0") + "s";
  const h = Math.floor(m / 60);
  return h + "h " + String(m % 60).padStart(2, "0") + "m";
}
/* Heartbeat timestamp: prefer heartbeat_at; fall back to heartbeat
   only when it parses as a timestamp. Returns epoch ms or null. */
function heartbeatTs(snap) {
  if (!snap || typeof snap !== "object") return null;
  for (const raw of [snap.heartbeat_at, snap.heartbeat]) {
    if (raw == null || raw === "") continue;
    const t = Date.parse(raw);
    if (!isNaN(t)) return t;
  }
  return null;
}
function heartbeatRaw(snap) {
  if (!snap || typeof snap !== "object") return null;
  for (const raw of [snap.heartbeat_at, snap.heartbeat]) {
    if (raw != null && raw !== "" && !isNaN(Date.parse(raw))) return String(raw);
  }
  return null;
}
function heartbeatAgeMs(snap, nowMs) {
  const t = heartbeatTs(snap);
  return t == null ? null : nowMs - t;
}
function snapshotAgeMs(snap, nowMs) {
  if (!snap || snap.generated_at == null) return null;
  const t = Date.parse(snap.generated_at);
  return isNaN(t) ? null : nowMs - t;
}
/* Stale = snapshot older than 10 min (2x the ~5-min push interval).
   An unparseable/missing generated_at cannot be proven fresh, so it
   is treated as stale rather than dressed as current. */
function isSnapshotStale(snap, nowMs) {
  const age = snapshotAgeMs(snap, nowMs);
  return age == null || age > 600000;
}
function asOfHtml(snap, nowMs) {
  const stale = isSnapshotStale(snap, nowMs);
  const gen = snap && snap.generated_at != null && snap.generated_at !== "" ? esc(snap.generated_at) : "UNAVAILABLE";
  return `<p class="as-of">As of snapshot ${gen} · <span class="as-of-age">snapshot age ${fmtAge(snapshotAgeMs(snap, nowMs))}</span> <span class="chip chip-STALE stale-chip${stale ? "" : " hidden"}">STALE</span></p>`;
}
function missingSectionHtml(sectionName, generatedAt) {
  const gen = generatedAt != null && generatedAt !== "" ? esc(generatedAt) : "UNAVAILABLE";
  return `<div class="empty">UNAVAILABLE — section not present in snapshot (generated ${gen})</div>`;
}
function systemErrorHtml(viewId, err) {
  return `<div class="empty">SYSTEM ERROR — the ${esc(viewId)} view failed to render (${esc(err && err.message ? err.message : String(err))}). Other views are unaffected.</div>`;
}
function pfTable(heads, rows, emptyMsg) {
  if (!rows.length) return `<div class="empty">${esc(emptyMsg)}</div>`;
  return `<table><thead><tr>${heads.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`;
}
function valueHtml(x) {
  if (x == null || x === "") return "UNAVAILABLE";
  if (typeof x === "string") return esc(x);
  if (typeof x === "number" || typeof x === "boolean") return esc(String(x));
  if (Array.isArray(x)) return x.length ? x.map(valueHtml).join(", ") : "none recorded";
  return esc(JSON.stringify(x));
}
function pctHtml(v) {
  if (v == null || isNaN(Number(v))) return "NOT MEASURED";
  const n = Number(v);
  // Fractions in (0, 1] are rendered as percentages; larger values are
  // assumed to already be percents.
  return (n > 0 && n <= 1 ? (n * 100).toFixed(1) : num(n, 1)) + "%";
}
/* State taxonomy. Returns one of the visually distinct labels:
   NO OPPORTUNITIES / INSUFFICIENT DATA / STRATEGY DISABLED /
   RISK BLOCKED / EXECUTION REJECTED / PROVIDER UNAVAILABLE /
   DATA SOURCE UNAVAILABLE / SYSTEM ERROR — or the strategy's own
   status (e.g. EVALUATING) when it is genuinely active. A strategy
   that evaluated but never bought is NO OPPORTUNITIES, never shown
   as if actively trading; one with zero decisions is
   INSUFFICIENT DATA. */
function strategyState(s) {
  if (!s || typeof s !== "object") return "SYSTEM ERROR";
  const st = String(s.status == null ? "" : s.status).toUpperCase();
  if (st.indexOf("DATA_SOURCE") >= 0 || st.indexOf("DATA_UNAVAILABLE") >= 0 || st === "NO_DATA" || st === "DATA UNAVAILABLE") return "DATA SOURCE UNAVAILABLE";
  if (st.indexOf("PROVIDER") >= 0) return "PROVIDER UNAVAILABLE";
  if (st.indexOf("DISABLED") >= 0 || st === "OFF") return "STRATEGY DISABLED";
  if (st.indexOf("RISK") >= 0 || st.indexOf("BLOCKED") >= 0) return "RISK BLOCKED";
  if (st.indexOf("REJECT") >= 0) return "EXECUTION REJECTED";
  if (st.indexOf("ERROR") >= 0 || st.indexOf("FAIL") >= 0) return "SYSTEM ERROR";
  const dec = typeof s.decisions_total === "number" ? s.decisions_total : null;
  const buys = typeof s.buy_decisions_total === "number" ? s.buy_decisions_total : null;
  if (dec === 0) return "INSUFFICIENT DATA";
  if (buys === 0) return "NO OPPORTUNITIES";
  if (st) return st.replace(/_/g, " ");
  return "INSUFFICIENT DATA";
}
function reasonNotTraded(s) {
  const parts = [];
  if (Array.isArray(s.missing_data) && s.missing_data.length) parts.push("Missing data: " + s.missing_data.map((m) => String(m)).join("; "));
  if (s.reason) parts.push(String(s.reason));
  if (!parts.length && typeof s.buy_decisions_total === "number" && s.buy_decisions_total === 0) parts.push("No buy decisions recorded — 0 trades taken.");
  if (!parts.length) parts.push("No blocking reason recorded");
  return esc(parts.join(" · "));
}
function asList(section, keys) {
  if (Array.isArray(section)) return section;
  if (section && typeof section === "object") {
    for (const k of keys) if (Array.isArray(section[k])) return section[k];
  }
  return null;
}
function strategyStatusHtml(section, generatedAt, gatesByVariant) {
  if (section == null) return missingSectionHtml("strategy_statuses", generatedAt);
  const list = asList(section, ["strategies", "statuses", "items"]);
  if (!list) return `<div class="empty">SYSTEM ERROR — strategy_statuses section is malformed in this snapshot.</div>`;
  if (!list.length) return `<div class="empty">INSUFFICIENT DATA — no strategy statuses recorded in this snapshot.</div>`;
  const rows = list.map((s) => {
    const open = s.open_positions != null ? s.open_positions : null;
    const closed = s.closed_trades != null ? s.closed_trades : null;
    return `<tr><td>${esc(s.name || s.id)}</td><td>${chip(strategyState(s))}</td><td>${count(s.decisions_total)}</td><td>${count(s.buy_decisions_total)}</td><td>${count(s.positions_total)}</td><td>${count(open)}</td><td>${count(closed)}</td><td>${s.net_pnl_sol == null ? "NOT MEASURED" : pnl(s.net_pnl_sol)}</td><td>${esc(s.last_decision_at)}</td><td class="state-reasons">${reasonNotTraded(s)}</td></tr>`;
  });
  let html = pfTable(["Strategy", "State", "Decisions", "Buy decisions", "Positions total", "Open", "Closed", "Net P&L (SIM)", "Last decision", "Reason not traded"], rows, "INSUFFICIENT DATA");
  html += sniperVariantsHtml(list, section, gatesByVariant);
  return html;
}
function sniperVariantsHtml(list, section, gatesByVariant) {
  // Variants live on the launch_sniper strategy entry and, in the
  // phase-9 snapshot, also at section.variants.launch_sniper.
  let variants = null, owner = null;
  for (const s of list || []) {
    if (s && s.variants && typeof s.variants === "object") { variants = s.variants; owner = s.name || s.id || "launch_sniper"; break; }
  }
  if (!variants && section && section.variants && typeof section.variants === "object") {
    for (const k of Object.keys(section.variants)) {
      if (section.variants[k] && typeof section.variants[k] === "object") { variants = section.variants[k]; owner = k; break; }
    }
  }
  if (!variants) return "";
  const entries = (Array.isArray(variants)
    ? variants.map((v) => [v && (v.name || v.id) || "variant", v])
    : Object.keys(variants).map((k) => [k, variants[k]]))
    .filter(([name, v]) => v && typeof v === "object"); // skips variant_note strings
  if (!entries.length) return "";
  const rows = entries.map(([name, v]) => {
    const vv = v;
    let gate;
    if (vv.gate_status != null) gate = chip(vv.gate_status);
    else if (vv.gate != null) gate = chip(vv.gate);
    else if (gatesByVariant && gatesByVariant[name] != null) gate = chip(gatesByVariant[name]);
    else if (String(name).indexOf("dev_buy_zero") >= 0 || String(name) === "strict") gate = chip("UNVALIDATED");
    else gate = "UNAVAILABLE";
    return `<tr><td>${esc(owner)} — ${esc(name)}</td><td>${count(vv.open_positions)}</td><td>${count(vv.closed_trades)}</td><td>${count(vv.wins)}</td><td>${vv.net_pnl_sol == null ? "NOT MEASURED" : pnl(vv.net_pnl_sol)}</td><td>${gate}</td></tr>`;
  });
  let html = `<h3>Launch Sniper Variants</h3>` + pfTable(["Variant", "Open positions", "Closed trades", "Wins", "Net P&L (SIM)", "Gate state"], rows, "INSUFFICIENT DATA");
  if (typeof variants.variant_note === "string") html += `<p class="sub">${esc(variants.variant_note)}</p>`;
  return html;
}
function exitSignalsTable(exits) {
  if (!exits || typeof exits !== "object" || Array.isArray(exits)) return exits == null ? "" : `<p class="sub">${valueHtml(exits)}</p>`;
  const erows = Object.keys(exits).map((name) => {
    const e = exits[name];
    if (e && typeof e === "object") {
      const st = e.status == null ? "UNAVAILABLE" : (String(e.status).toUpperCase().indexOf("REJECT") >= 0 ? "EXECUTION REJECTED" : String(e.status));
      return `<tr><td>${esc(name)}</td><td>${chip(st)}</td><td>${esc(e.note || e.reason || e.detail || "No reason recorded")}</td></tr>`;
    }
    return `<tr><td>${esc(name)}</td><td>${chip(String(e))}</td><td>No reason recorded</td></tr>`;
  });
  return pfTable(["Signal exit", "Status", "Reason"], erows, "NOT MEASURED");
}
/* Execution panel routing (phase 9, Worker A update): the pushed
   snapshot's top-level runner_status — injected by the runner itself
   at push time — carries the REAL live values, so it is rendered
   preferentially and labelled as live runner-reported. The
   execution_assumptions section is the fallback: code-verified values
   the data layer labels NOT PERSISTED. Both absent => UNAVAILABLE. */
function executionPanelHtml(runnerStatus, section, generatedAt) {
  if (runnerStatus && typeof runnerStatus === "object" &&
      (runnerStatus.execution != null || runnerStatus.exit_signals != null)) {
    let html = `<div class="warn-banner">LIVE RUNNER-REPORTED VALUES — from runner_status in this snapshot (injected by the runner at push time). These describe the PAPER execution model, not live market capabilities.</div>`;
    const ex = runnerStatus.execution || {};
    html += pfTable(["Execution (live)", "Value"], [
      `<tr><td>failure_model</td><td>${valueHtml(ex.failure_model)}</td></tr>`,
      `<tr><td>simulated_failure_rate</td><td>${ex.simulated_failure_rate == null ? "UNAVAILABLE" : esc(String(ex.simulated_failure_rate))}</td></tr>`,
      `<tr><td>landing_repricing</td><td>${valueHtml(ex.landing_repricing)}</td></tr>`,
      `<tr><td>intervening_trades_source</td><td>${valueHtml(ex.intervening_trades_source)}</td></tr>`,
    ], "NOT MEASURED");
    if (runnerStatus.exit_signals != null) {
      html += `<h3>Signal exits (live)</h3>` + exitSignalsTable(runnerStatus.exit_signals);
    }
    const em = runnerStatus.exit_manager;
    if (em && typeof em === "object") {
      html += `<h3>Exit Manager Settings (live)</h3>` + pfTable(["Setting", "Value"],
        Object.keys(em).map((k) => `<tr><td>${esc(k)}</td><td>${valueHtml(em[k])}</td></tr>`), "NOT MEASURED");
    }
    const pf = runnerStatus.portfolios;
    if (pf && typeof pf === "object" && Object.keys(pf).length) {
      html += `<h3>Variant Portfolios (live, SIMULATED)</h3>` + pfTable(["Portfolio", "Balance (sim SOL)", "Open positions"],
        Object.keys(pf).map((k) => {
          const p = pf[k] || {};
          return `<tr><td>${esc(k)}</td><td>${p.balance_sol == null ? "UNAVAILABLE" : num(p.balance_sol)}</td><td>${count(p.open_positions)}</td></tr>`;
        }), "UNAVAILABLE");
    }
    return html;
  }
  if (section != null) return executionAssumptionsHtml(section, generatedAt);
  return missingSectionHtml("runner_status / execution_assumptions", generatedAt);
}
function executionAssumptionsHtml(section, generatedAt) {
  if (section == null) return missingSectionHtml("execution_assumptions", generatedAt);
  if (typeof section !== "object") return `<div class="empty">SYSTEM ERROR — execution_assumptions section is malformed in this snapshot.</div>`;
  const avail = section.availability != null ? " · " + esc(section.availability) : "";
  let html = `<div class="warn-banner">MODEL ASSUMPTIONS — not live capabilities${avail}. These describe the paper execution model, not anything the live market guarantees.</div>`;
  if (section.note != null) html += `<p class="sub">${esc(section.note)}</p>`;
  const consumed = { note: true };
  const rows = [];
  for (const key of ["failure_model", "simulated_failure_rate", "landing_repricing", "intervening_trades_source", "availability"]) {
    if (section[key] != null) { rows.push(`<tr><td>${esc(key)}</td><td>${valueHtml(section[key])}</td></tr>`); consumed[key] = true; }
  }
  let exits = null, exitsKey = null;
  for (const k of ["exit_signals", "signal_exits", "signal_exit_statuses", "signal_exit", "exits"]) {
    if (section[k] != null) { exits = section[k]; exitsKey = k; break; }
  }
  if (rows.length) html += pfTable(["Assumption", "Value"], rows, "NOT MEASURED");
  if (exits != null) {
    consumed[exitsKey] = true;
    html += `<h3>Signal exits</h3>` + exitSignalsTable(exits);
  }
  const extra = Object.keys(section).filter((k) => !consumed[k]);
  if (extra.length) {
    html += pfTable(["Other assumption", "Value"], extra.map((k) => `<tr><td>${esc(k)}</td><td>${valueHtml(section[k])}</td></tr>`), "NOT MEASURED");
  }
  if (!rows.length && exits == null && !extra.length) html += `<div class="empty">NOT MEASURED — execution_assumptions is present but empty.</div>`;
  return html;
}
function gatesPassedHtml(g) {
  if (g == null) return "NOT MEASURED";
  if (typeof g === "number") return count(g);
  if (typeof g === "boolean") return g ? "PASS" : "FAILING";
  if (Array.isArray(g)) return g.length ? g.map((x) => esc(typeof x === "object" ? (x.name || JSON.stringify(x)) : String(x))).join(", ") : "0";
  return valueHtml(g);
}
function gateStatusHtml(x) {
  const st = x && typeof x === "object" ? (x.gate_status != null ? x.gate_status : x.status) : null;
  if (st == null) return "UNAVAILABLE";
  const up = String(st).toUpperCase();
  if (up.indexOf("FAIL") >= 0) return chip("FAILING");
  return chip(st);
}
function experimentResultsHtml(section, generatedAt) {
  if (section == null) return missingSectionHtml("experiment_results", generatedAt);
  if (typeof section !== "object") return `<div class="empty">SYSTEM ERROR — experiment_results section is malformed in this snapshot.</div>`;
  const configs = asList(section, ["configurations", "configs", "results", "experiments", "items"]) || [];
  let html = "";
  if (section.source != null || section.as_of != null) {
    html += `<p class="sub">Source: ${esc(section.source || "UNAVAILABLE")} · as of ${esc(section.as_of || "UNAVAILABLE")}${section.configurations_split ? " · split: " + esc(section.configurations_split) : ""}${section.configurations_costs ? " · costs: " + esc(section.configurations_costs) : ""}</p>`;
  }
  if (configs.length) {
    const rows = configs.map((c) => {
      const trades = c.closed_n != null ? c.closed_n : c.trade_count != null ? c.trade_count : c.trades;
      const expPct = c.expectancy_pct;
      const expSol = c.expectancy_sol != null ? c.expectancy_sol : c.expectancy;
      const pf = c.profit_factor;
      const net = c.net_sol != null ? c.net_sol : c.net_pnl_sol != null ? c.net_pnl_sol : c.simulated_net_pnl_sol;
      const win = c.win_pct != null ? num(c.win_pct, 2) + "%" : c.win_rate == null ? "NOT MEASURED" : num(c.win_rate);
      const gateCell = typeof c.gates_passed === "boolean" ? chip(c.gates_passed ? "PASS" : "FAILING") : gateStatusHtml(c);
      return `<tr><td>${esc(c.label || c.name || c.id || c.config || c.configuration)}</td><td>${count(trades)}</td><td>${expPct != null ? num(expPct, 2) + "%" : expSol == null ? "NOT MEASURED" : num(expSol, 6)}</td><td>${pf == null ? "NOT MEASURED" : num(pf, 2)}</td><td>${net == null ? "NOT MEASURED" : pnl(net)}</td><td>${win}</td><td>${gatesPassedHtml(c.gates_passed)}</td><td>${gateCell}</td></tr>`;
    });
    html += pfTable(["Configuration", "Closed trades", "Expectancy", "Profit factor", "Net P&L (SIM)", "Win rate", "Gates passed", "Gate status"], rows, "INSUFFICIENT DATA");
  } else {
    html += `<div class="empty">INSUFFICIENT DATA — no experiment configurations recorded in this snapshot.</div>`;
  }
  const verdict = section.deployer_rerun_verdict != null ? section.deployer_rerun_verdict : section.deployer_verdict;
  if (verdict != null) html += `<h3>Deployer Rerun Verdict</h3><p class="sub">${valueHtml(verdict)}</p>`;
  const rerun = section.corrected_deployer_rerun;
  if (rerun && typeof rerun === "object") {
    html += `<h3>Corrected Deployer Rerun</h3>`;
    if (rerun.verdict != null) html += `<p class="sub"><strong>Verdict:</strong> ${esc(rerun.verdict)}</p>`;
    if (rerun.cost_basis != null) html += `<p class="sub">Cost basis: ${esc(rerun.cost_basis)}</p>`;
    const armRows = [];
    for (const armName of ["full_population", "test_split"]) {
      const arm = rerun[armName];
      if (!arm || typeof arm !== "object") continue;
      for (const k of Object.keys(arm)) {
        const a = arm[k] || {};
        armRows.push(`<tr><td>${esc(armName)}</td><td>${esc(k)}</td><td>${a.expectancy_pct == null ? "NOT MEASURED" : num(a.expectancy_pct, 2) + "%"}</td><td>${a.profit_factor == null ? "NOT MEASURED" : num(a.profit_factor, 2)}</td><td>${count(a.closed_n)}</td></tr>`);
      }
    }
    if (armRows.length) html += pfTable(["Population", "Arm", "Expectancy", "Profit factor", "Closed trades"], armRows, "UNAVAILABLE");
  }
  const gates = section.per_strategy_gate_status != null ? section.per_strategy_gate_status
    : section.strategy_gates != null ? section.strategy_gates
    : section.part22_gates != null ? section.part22_gates
    : section.gates_by_strategy != null ? section.gates_by_strategy
    : section.per_strategy_gates;
  if (gates != null) {
    html += `<h3>Per-Strategy Part 22 Gates</h3>`;
    const grows = [];
    if (Array.isArray(gates)) {
      for (const g of gates) grows.push(`<tr><td>${esc(g && (g.strategy || g.name || g.id))}${g && g.variant ? " — " + esc(g.variant) : ""}</td><td>${gateStatusHtml(g || {})}</td><td>${esc(g && (g.reason || g.detail) ? (g.reason || g.detail) : "No reason recorded")}</td></tr>`);
    } else if (typeof gates === "object") {
      for (const name of Object.keys(gates)) {
        const g = gates[name];
        if (g && typeof g === "object") grows.push(`<tr><td>${esc(name)}</td><td>${gateStatusHtml(g)}</td><td>${esc(g.reason || g.detail || "No reason recorded")}</td></tr>`);
        else grows.push(`<tr><td>${esc(name)}</td><td>${gateStatusHtml({ status: g })}</td><td>No reason recorded</td></tr>`);
      }
    }
    html += pfTable(["Strategy", "Gate status", "Reason"], grows, "UNAVAILABLE");
  }
  return html;
}
function dataQualityHtml(section, generatedAt) {
  if (section == null) return missingSectionHtml("data_quality", generatedAt);
  if (typeof section !== "object") return `<div class="empty">SYSTEM ERROR — data_quality section is malformed in this snapshot.</div>`;
  const cls = section.classification_counts && typeof section.classification_counts === "object" ? section.classification_counts
    : section.classifications && typeof section.classifications === "object" ? section.classifications
    : section.counts && typeof section.counts === "object" ? section.counts : section;
  const classKeys = ["CONFIRMED", "OBSERVED", "RECONSTRUCTED", "INFERRED", "UNKNOWN"];
  for (const k of Object.keys(cls)) if (classKeys.indexOf(k) < 0 && typeof cls[k] === "number") classKeys.push(k);
  const rows = classKeys.map((k) => {
    const v = cls[k] != null ? cls[k] : cls[k.toLowerCase()];
    return `<tr><td>${esc(k)}</td><td>${count(v)}</td></tr>`;
  });
  let html = pfTable(["Classification", "Count"], rows, "UNAVAILABLE");
  const slot = section.token_slot_coverage_pct != null ? section.token_slot_coverage_pct : section.slot_coverage_pct != null ? section.slot_coverage_pct : section.slot_coverage_percent != null ? section.slot_coverage_percent : section.slot_coverage;
  const comp = section.completeness_pct != null ? section.completeness_pct : section.completeness;
  const metricRows = [
    `<tr><td>Token slot coverage</td><td>${pctHtml(slot)}</td></tr>`,
    `<tr><td>Completeness</td><td>${pctHtml(comp)}</td></tr>`,
  ];
  const prov = section.provenance_completeness;
  if (prov && typeof prov === "object") {
    for (const k of Object.keys(prov)) metricRows.push(`<tr><td>Provenance — ${esc(k)}</td><td>${pctHtml(prov[k])}</td></tr>`);
  }
  if (section.events_total != null) metricRows.push(`<tr><td>Events total</td><td>${count(section.events_total)}</td></tr>`);
  html += pfTable(["Metric", "Value"], metricRows, "NOT MEASURED");
  const provLists = [];
  if (Array.isArray(section.providers)) provLists.push(section.providers);
  if (Array.isArray(section.sources)) provLists.push(section.sources);
  const prows = [];
  for (const lst of provLists) for (const p of lst) {
    if (p && typeof p === "object") prows.push(`<tr><td>${esc(p.provider || p.name)}</td><td>${chip(p.status || "UNKNOWN")}</td><td>${esc(p.detail || p.reason || "No detail recorded")}</td></tr>`);
  }
  if (section.helius != null && typeof section.helius !== "object") {
    prows.push(`<tr><td>helius</td><td>${chip(section.helius === false ? "DISABLED" : String(section.helius))}</td><td>As recorded in data_quality</td></tr>`);
  } else if (section.helius && typeof section.helius === "object") {
    prows.push(`<tr><td>helius</td><td>${chip(section.helius.status || "DISABLED")}</td><td>${esc(section.helius.detail || section.helius.reason || "As recorded in data_quality")}</td></tr>`);
  }
  if (prows.length) html += `<h3>Data Sources</h3>` + pfTable(["Source", "Status", "Detail"], prows, "UNAVAILABLE");
  return html;
}
function alertsSectionHtml(section, generatedAt) {
  if (section == null) return missingSectionHtml("alerts", generatedAt);
  const list = asList(section, ["alerts", "items", "current"]);
  if (!list) return `<div class="empty">SYSTEM ERROR — alerts section is malformed in this snapshot.</div>`;
  if (!list.length) return `<div class="empty">NO ACTIVE ALERTS</div>`;
  const rows = list.map((a) => {
    if (!a || typeof a !== "object") return `<tr><td>${chip("ALERT")}</td><td>${esc(String(a))}</td><td>UNAVAILABLE</td><td>UNAVAILABLE</td></tr>`;
    const sev = a.severity != null ? a.severity : a.level != null ? a.level : a.status != null ? a.status : "ALERT";
    return `<tr><td>${chip(sev)}</td><td>${esc(a.message || a.text || a.title || "No message recorded")}</td><td>${esc(a.source || a.origin || "UNAVAILABLE")}</td><td>${esc(a.at || a.created_at || a.timestamp)}</td></tr>`;
  });
  return pfTable(["Severity", "Alert", "Source", "At"], rows, "NO ACTIVE ALERTS");
}
/* Winning Trades showcase (owner-directed 2026-11-27): the locked-in
   winning paper trades from the snapshot's winning_trades section
   (closed trades with simulated net P&L > 0, computed live by the
   sync from the DB — nothing hard-coded). Truthfulness contract: this
   panel shows wins ONLY and says so; the full record (total closed
   trades and the overall simulated net, still negative) is stated in
   the panel itself and in the Command Center cards above it, which
   are unchanged. No wording here claims the system is profitable. */
function winningTradesHtml(section, generatedAt) {
  if (section == null) return missingSectionHtml("winning_trades", generatedAt);
  if (typeof section !== "object" || Array.isArray(section)) return `<div class="empty">SYSTEM ERROR — winning_trades section is malformed in this snapshot.</div>`;
  if (section.total_wins == null || isNaN(Number(section.total_wins))) return `<div class="empty">UNAVAILABLE — winning_trades totals are missing in this snapshot.</div>`;
  const totalWins = Number(section.total_wins);
  if (totalWins === 0) return `<div class="empty">NO WINNING TRADES RECORDED YET — 0 closed paper trades with positive simulated net P&amp;L in this snapshot.</div>`;
  const trades = Array.isArray(section.trades) ? section.trades : [];
  if (!trades.length) return `<div class="empty">UNAVAILABLE — winning_trades reports ${count(totalWins)} wins but lists no trades in this snapshot.</div>`;
  const gain = (x) => (x == null || isNaN(Number(x)) ? "NOT MEASURED" : (Number(x) >= 0 ? "+" : "") + num(x, 1) + "%");
  const best = section.best_capture && typeof section.best_capture === "object" ? section.best_capture : null;
  const bestValue = best ? gain(best.peak_gain_pct) + " peak → " + gain(best.exit_gain_pct) + " exit" : "NOT MEASURED";
  const bestNote = best ? esc(best.name || best.symbol || "UNNAMED") + " · " + esc(String(best.mint || "").slice(0, 8)) + "… · " + num(best.net_pnl_sol) + " SOL" : "no measured peak in this snapshot";
  const cards = [
    ["Winning trades (locked in)", count(totalWins), "of " + count(section.closed_trades_total) + " closed paper trades"],
    ["SOL banked by wins (SIM)", "+" + num(section.total_banked_sol) + " SOL", "winning trades only, simulated"],
    ["Best peak capture", bestValue, bestNote],
  ].map(([l, val, n]) => `<div class="card"><div class="label">${l}</div><div class="value">${val}</div><div class="note">${n}</div></div>`).join("");
  const rows = trades.map((t) => {
    const label = t.name || t.symbol || "UNNAMED";
    return `<tr><td>${esc(label)} <span class="mono">${esc(String(t.mint || "").slice(0, 12))}…</span></td><td>${esc(t.variant || t.strategy)}</td><td>${pnl(t.net_pnl_sol)}</td><td>${gain(t.peak_gain_pct)}</td><td>${gain(t.exit_gain_pct)}</td><td>${t.hold_seconds == null || isNaN(Number(t.hold_seconds)) ? "UNAVAILABLE" : fmtAge(Number(t.hold_seconds) * 1000)}</td><td>${esc(t.closed_at)}</td></tr>`;
  });
  let html = `<div class="cards">${cards}</div>`;
  html += pfTable(["Token", "Variant", "Net P&L (SIM)", "Peak gain", "Exit gain", "Hold", "Closed"], rows, "NO WINNING TRADES RECORDED YET");
  if (typeof section.trades_listed === "number" && typeof section.total_wins === "number" && section.trades_listed < section.total_wins) {
    html += `<p class="sub">Showing the ${count(section.trades_listed)} largest of ${count(section.total_wins)} winning trades.</p>`;
  }
  html += `<p class="sub">Winning trades only — banked by the dynamic exit rules. The full record: ${count(section.closed_trades_total)} closed paper trades with an overall simulated net of ${pnl(section.overall_net_pnl_sol)} — the system is NOT profitable overall. All P&amp;L is SIMULATED paper P&amp;L, not real profits.</p>`;
  return html;
}
/* PURE-HELPERS-END */

if (typeof window !== "undefined") {
  window.PF = { count, fmtAge, heartbeatTs, heartbeatRaw, heartbeatAgeMs, snapshotAgeMs,
    isSnapshotStale, asOfHtml, missingSectionHtml, systemErrorHtml, strategyState,
    strategyStatusHtml, sniperVariantsHtml, executionAssumptionsHtml, executionPanelHtml,
    experimentResultsHtml, dataQualityHtml, alertsSectionHtml, winningTradesHtml };
}

/* Variant gate states live in experiment_results.per_strategy_gate_status
   (e.g. launch_sniper/strict -> UNVALIDATED); map them by variant name
   so the Strategies variants table shows the recorded gate state. */
function variantGateMap() {
  const map = {};
  const gates = SNAP && SNAP.experiment_results && SNAP.experiment_results.per_strategy_gate_status;
  if (Array.isArray(gates)) for (const g of gates) {
    if (g && g.variant && g.status != null) map[g.variant] = g.status;
  }
  return map;
}

let LOAD_ERROR = null;

async function fetchSnapshot(url, timeoutMs) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { cache: "no-store", signal: ctl.signal });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const j = await r.json();
    return j.snapshot || j;
  } finally {
    clearTimeout(timer);
  }
}

async function load() {
  // Live API only — never a static file. One retry after a short delay;
  // if both attempts fail the page renders the explicit unreachable
  // state (LOAD_ERROR) rather than stale data.
  const url = API_BASE + "/api/snapshot";
  let lastErr = null;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      SNAP = await fetchSnapshot(url, 15000);
      LOAD_ERROR = null;
      render();
      return;
    } catch (e) {
      lastErr = e;
      if (attempt === 0) await new Promise((res) => setTimeout(res, 2500));
    }
  }
  SNAP = null;
  LOAD_ERROR = { at: new Date().toISOString(), message: String((lastErr && lastErr.message) || lastErr || "fetch failed"), url };
  render();
}

/* Header state, recomputed from the heartbeat TIMESTAMP on every call
   (the 1 s tick re-runs it) — an age is never read from a stored
   string. Heartbeat older than 15 min (3x the ~5-min push interval)
   or missing => OFFLINE presentation. Snapshot older than 10 min
   => prominent STALE banner + panels marked STALE. */
function headerState() {
  const dot = $("#sys-status .dot"), txt = $("#sys-status-text");
  const banner = $("#offline-banner"), staleBanner = $("#stale-banner");
  let online = false, stale = false;
  if (SNAP) {
    const now = Date.now();
    const hbAge = heartbeatAgeMs(SNAP, now);
    online = SNAP.system_online === true && hbAge != null && hbAge < 900000;
    stale = isSnapshotStale(SNAP, now);
    $("#heartbeat").textContent = hbAge == null
      ? "NO HEARTBEAT RECORDED"
      : "Heartbeat: " + heartbeatRaw(SNAP) + " · age " + fmtAge(hbAge) + (hbAge >= 900000 ? " (STALE)" : "");
    const snapAge = snapshotAgeMs(SNAP, now);
    $("#snapshot-age").textContent = "Snapshot: " + (SNAP.generated_at || "UNAVAILABLE") + " · age " + fmtAge(snapAge) + (stale ? " (STALE)" : "");
  } else {
    $("#heartbeat").textContent = "NO HEARTBEAT RECORDED";
    $("#snapshot-age").textContent = "Snapshot: none received";
  }
  dot.className = "dot " + (SNAP ? (online ? "dot-on" : "dot-off") : "dot-unknown");
  txt.textContent = SNAP ? (online ? "SYSTEM ONLINE" : "SYSTEM OFFLINE") : "LIVE DATA UNREACHABLE";
  if (!SNAP) {
    // The API itself did not answer — this says nothing about the local
    // engine, and nothing on the page is current data.
    banner.textContent = "⚠ CANNOT REACH LIVE DATA — the dashboard API did not respond" +
      (LOAD_ERROR ? ` (${LOAD_ERROR.message} at ${LOAD_ERROR.at})` : "") +
      ". Nothing shown here is current. Retrying automatically every 60 s — or press Refresh.";
    banner.classList.remove("hidden");
  } else if (!online) {
    banner.textContent = "⚠ LOCAL ENGINE OFFLINE — heartbeat is stale or missing. Showing the last received snapshot; data may be out of date.";
    banner.classList.remove("hidden");
  } else {
    banner.classList.add("hidden");
  }
  if (staleBanner) {
    if (SNAP && stale) {
      staleBanner.textContent = "⚠ STALE — this snapshot is " + fmtAge(snapshotAgeMs(SNAP, Date.now())) +
        " old (expected push interval ~5 min). Panels below are marked STALE; values are NOT current.";
      staleBanner.classList.remove("hidden");
    } else {
      staleBanner.classList.add("hidden");
    }
  }
  const view = $("#view");
  if (view && SNAP) view.classList.toggle("is-stale", stale);
}

function tickHeader() {
  if (!SNAP) return;
  headerState();
  document.querySelectorAll(".as-of-age").forEach((el) => {
    el.textContent = "snapshot age " + fmtAge(snapshotAgeMs(SNAP, Date.now()));
  });
  document.querySelectorAll(".stale-chip").forEach((el) => {
    el.classList.toggle("hidden", !isSnapshotStale(SNAP, Date.now()));
  });
}

function render() {
  headerState();
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === currentView));
  const v = $("#view");
  if (!SNAP) { v.innerHTML = `<h2>${esc((VIEWS.find((x) => x[0] === currentView) || [])[1] || "")}</h2>` + empty("CANNOT REACH LIVE DATA — the dashboard API" + (LOAD_ERROR ? ` (${esc(LOAD_ERROR.url)})` : "") + " did not respond" + (LOAD_ERROR ? ` (${esc(LOAD_ERROR.message)}, ${esc(LOAD_ERROR.at)})` : "") + ". This page never substitutes stale or static data, so nothing is displayed. It retries automatically every 60 s; you can also press Refresh."); return; }
  const fn = ({ command: vCommand, scanner: vScanner, deployers: vDeployers, graph: vGraph, auditor: vAuditor,
     trades: vTrades, strategies: vStrategies, execution: vExecution, timing: vTiming, backtesting: vBacktesting,
     operations: vOperations, dataquality: vDataQuality, alerts: vAlerts, journal: vJournal, experiments: vExperiments }[currentView] || vCommand);
  try {
    fn(v);
  } catch (e) {
    // One malformed section must not take down the whole page: this
    // view alone renders a SYSTEM ERROR panel.
    v.innerHTML = `<h2>${esc((VIEWS.find((x) => x[0] === currentView) || [])[1] || currentView)}</h2>` + systemErrorHtml(currentView, e);
  }
  v.classList.toggle("is-stale", isSnapshotStale(SNAP, Date.now()));
  v.insertAdjacentHTML("afterbegin", asOfHtml(SNAP, Date.now()));
}

function vCommand(v) {
  const c = SNAP.command_center || {};
  const cards = [
    ["System", c.system_online ? "ONLINE" : "OFFLINE", "heartbeat " + (c.last_heartbeat || "never recorded")],
    ["Total Simulated Portfolio", num(c.total_simulated_portfolio_value_sol, 2) + " SOL", "SIMULATED — paper only"],
    ["Total Simulated Net P&L", (c.total_simulated_net_pnl_sol >= 0 ? "+" : "") + num(c.total_simulated_net_pnl_sol) + " SOL", "SIMULATED"],
    ["Daily Simulated P&L", num(c.daily_simulated_pnl_sol) + " SOL", "SIMULATED"],
    ["Weekly Simulated P&L", num(c.weekly_simulated_pnl_sol) + " SOL", "SIMULATED"],
    ["Active Positions", count(c.active_positions), "paper positions"],
    ["Total Trades", count(c.total_trades), `W ${count(c.winning_trades)} / L ${count(c.losing_trades)}`],
    ["Current Drawdown (sim)", num(c.current_drawdown_sol) + " SOL", "SIMULATED"],
  ].map(([l, val, n]) => `<div class="card"><div class="label">${l}</div><div class="value">${val}</div><div class="note">${n}</div></div>`).join("");
  const bal = table(["Strategy", "Start (sim SOL)", "Balance (sim SOL)", "Net P&L (SIMULATED)", "Positions", "Trades"],
    (c.paper_balances || []).map((b) => `<tr><td>${esc(b.strategy)}</td><td>${num(b.starting_balance_sol, 2)}</td><td>${num(b.simulated_balance_sol)}</td><td>${pnl(b.simulated_net_pnl_sol)}</td><td>${count(b.active_positions)}</td><td>${count(b.total_trades)}</td></tr>`));
  const prov = table(["Provider", "Status", "Last success", "Detail"],
    (c.provider_health || []).map((p) => `<tr><td>${esc(p.provider)}</td><td>${chip(p.status || "UNKNOWN")}</td><td>${esc(p.last_success_at)}</td><td>${esc(p.detail)}</td></tr>`));
  const le = c.last_event ? `<p class="sub">Last blockchain event: <span class="mono">${esc(c.last_event.event_type)} ${esc(c.last_event.mint)} slot ${esc(c.last_event.slot)} at ${esc(c.last_event.observed_at)}</span></p>` : `<p class="sub">No blockchain events received yet.</p>`;
  v.innerHTML = `<h2>Command Center</h2><p class="sub">${esc(c.pnl_label || "SIMULATED paper-trading P&L — not real profits")}</p><div class="cards">${cards}</div>${le}<h2>Winning Trades — Locked In</h2>${winningTradesHtml(SNAP.winning_trades, SNAP.generated_at)}<h2>Paper Balances by Strategy</h2>${bal}<h2>Data Provider Health</h2>${prov}`;
}

function vScanner(v) {
  const toks = (SNAP.scanner || {}).tokens || [];
  v.innerHTML = `<h2>Live Token Scanner</h2><p class="sub">${toks.length} detected tokens</p>
    <input type="text" id="scan-filter" placeholder="Filter by name, symbol, mint, creator…">
    <div id="scan-table"></div>`;
  const draw = (f) => {
    // Bundle / insider are only rendered as numbers when a bundle
    // observation was actually measured for the token. On the free data
    // set the launch-window trade set usually cannot be obtained, so
    // the cell says so in words instead of a bare dash.
    const naFree = `<span class="na-note">n/a (free data)</span>`;
    const rows = toks.filter((t) => !f || JSON.stringify(t).toLowerCase().includes(f.toLowerCase())).map((t) =>
      `<tr><td>${esc(t.name)}</td><td>${esc(t.symbol)}</td><td class="mono">${esc(t.mint)}</td><td class="mono">${esc(t.creator_wallet)}</td><td>${esc(t.creation_time)}</td><td>${esc(t.slot)}</td><td>${num(t.deployer_score, 1)}</td><td>${esc(t.safety_status)}</td><td>${t.bundle_measured ? num(t.bundle_score) : naFree}</td><td>${t.bundle_measured ? num(t.insider_concentration) : naFree}</td><td>${t.dev_buy_pct == null ? `<span class="na-note">NOT MEASURED</span>` : num(t.dev_buy_pct, 2) + "%"}</td><td>${num(t.launch_score, 1)}</td><td>${num(t.market_cap, 0)}</td><td>${price(t.mark_price_sol)}</td><td>${valueHtml(t.strategies_interested)}</td></tr>`);
    $("#scan-table").innerHTML = table(["Name", "Symbol", "Mint", "Creator", "Created", "Slot", "Deployer score", "Safety", "Bundle", "Insider %", "Dev buy %", "Launch score", "Mkt cap", "Mark (SOL)", "Strategies"], rows);
  };
  draw("");
  $("#scan-filter").addEventListener("input", (e) => draw(e.target.value));
}

function vDeployers(v) {
  const rows = ((SNAP.deployers || {}).deployers || []).map((d) =>
    `<tr><td class="mono">${esc(d.creator_wallet)}</td><td>${count(d.total_launches)}</td><td>${num(d.graduation_rate)}</td><td>${num(d.survival_rate)}</td><td>${num(d.reputation_score, 1)}</td><td>${num(d.risk_score, 1)}</td><td>${num(d.developer_dump_probability)}</td><td>${esc(d.classification)}</td><td>${count(d.related_wallets)}</td><td>${esc(d.last_seen_at)}</td></tr>`);
  v.innerHTML = `<h2>Deployer Intelligence</h2>` + table(["Creator wallet", "Launches", "Graduation rate", "Survival rate", "Reputation", "Risk", "Dump prob.", "Classification", "Related wallets", "Last seen"], rows);
}

function vGraph(v) {
  const g = SNAP.wallet_graph || { nodes: [], edges: [] };
  const nodes = (g.nodes || []).slice(0, 120), edges = (g.edges || []).filter((e) => nodes.some((n) => n.id === e.source) && nodes.some((n) => n.id === e.target));
  let svg = `<p class="sub">No wallet relationships recorded yet.</p>`;
  if (nodes.length) {
    const W = 860, H = 380, cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 50;
    const pos = {}; nodes.forEach((n, i) => { const a = (2 * Math.PI * i) / nodes.length; pos[n.id] = [cx + R * Math.cos(a), cy + R * Math.sin(a)]; });
    const lines = edges.map((e) => `<line x1="${pos[e.source][0]}" y1="${pos[e.source][1]}" x2="${pos[e.target][0]}" y2="${pos[e.target][1]}" stroke="${e.evidence_kind === "observed" ? "#2fbf71" : "#f5a623"}" stroke-dasharray="${e.evidence_kind === "observed" ? "" : "4 3"}" stroke-width="1.2"/>`).join("");
    const dots = nodes.map((n) => `<g><circle cx="${pos[n.id][0]}" cy="${pos[n.id][1]}" r="6" fill="${n.kind === "token" ? "#4da3ff" : "#f5b301"}"/><text x="${pos[n.id][0] + 9}" y="${pos[n.id][1] + 4}" fill="#d7dde8" font-size="10">${esc(String(n.id).slice(0, 8))}…</text></g>`).join("");
    svg = `<div id="graph-wrap"><svg width="${W}" height="${H}">${lines}${dots}</svg></div><p class="sub">Yellow = deployer wallet · blue = token. "Launched" edges are observed create events. Solid green = observed transaction · dashed amber = inferred association. Wallet relationships mean "potentially related", never asserted identity. Funding/cluster edges: none exist in the free data set (no funding events are observable), so none are drawn.</p>`;
  }
  const erows = (g.edges || []).map((e) => `<tr><td class="mono">${esc(e.source)}</td><td class="mono">${esc(e.target)}</td><td>${esc(e.relationship_type)}</td><td>${esc(e.evidence_kind)}</td><td class="mono">${esc(e.signature)}</td><td>${esc(e.evidence_source)}</td><td>${num(e.confidence)}</td><td>${count(e.supporting_observations)}</td></tr>`);
  v.innerHTML = `<h2>Wallet Graph</h2>${svg}` + table(["Wallet A", "Wallet B", "Relationship", "Evidence kind", "Signature", "Evidence source", "Confidence", "Observations"], erows);
}

function vAuditor(v) {
  const audits = SNAP.audits || {};
  const mints = Object.keys(audits);
  if (!auditorMint && mints.length) auditorMint = mints[0];
  const a = audits[auditorMint];
  let body = empty("No audit data in this snapshot yet.");
  if (a) {
    body = `<p class="sub">Overall: <strong>${esc(a.overall_classification)}</strong> for <span class="mono">${esc(a.mint)}</span></p>` +
      table(["Check", "Status", "Evidence", "Audited at"], (a.checks || []).map((c) => `<tr><td>${esc(c.check)}</td><td>${chip(c.status)}</td><td>${esc(c.evidence)}</td><td>${esc(c.audited_at)}</td></tr>`));
  }
  v.innerHTML = `<h2>Token Auditor</h2><p class="sub">Eight safety checks. UNKNOWN never counts as a pass.</p>
    <select id="audit-mint">${mints.map((m) => `<option ${m === auditorMint ? "selected" : ""} value="${esc(m)}">${esc(m)}</option>`).join("")}</select>${body}`;
  const sel = $("#audit-mint");
  if (sel) sel.addEventListener("change", (e) => { auditorMint = e.target.value; render(); });
}

function vTrades(v) {
  const t = SNAP.trades || { positions: [], recent_trades: [] };
  const pos = table(["Token (mint)", "Strategy", "Status", "Entry time", "Entry price", "Qty", "Current price", "Est. liquidation (SOL)", "Unreal. P&L (SIM)", "Fees (SOL)"],
    (t.positions || []).map((p) => `<tr><td class="mono">${esc(p.mint)}</td><td>${esc(p.strategy)}</td><td>${esc(p.status)}</td><td>${esc(p.entry_time)}</td><td>${price(p.entry_price)}</td><td>${num(p.quantity, 2)}</td><td>${price(p.current_price)}</td><td>${num(p.estimated_liquidation_value_sol)}</td><td>${pnl(p.unrealized_simulated_pnl_sol)}</td><td>${num(p.fees_sol, 6)}</td></tr>`));
  const hist = (t.positions || []).filter((p) => p.decision_history && p.decision_history.length).map((p) =>
    `<details><summary>Decision history — ${esc(p.strategy)} · <span class="mono">${esc(p.mint)}</span></summary>${p.decision_history.map((d) => `<p class="sub">${esc(d.decided_at)} — <strong>${esc(d.decision)}</strong> (confidence ${num(d.confidence)}): ${esc(d.reason)}</p>`).join("")}</details>`).join("");
  const closed = table(["Token (mint)", "Strategy", "Status", "Entry", "Exit", "Net P&L (SIMULATED)", "Opened", "Closed"],
    (t.recent_trades || []).map((x) => `<tr><td class="mono">${esc(x.mint)}</td><td>${esc(x.strategy)}</td><td>${esc(x.status)}</td><td>${price(x.entry_price)}</td><td>${price(x.exit_price)}</td><td>${pnl(x.simulated_net_pnl_sol)}</td><td>${esc(x.opened_at)}</td><td>${esc(x.closed_at)}</td></tr>`));
  const vnotes = (t.positions || []).filter((p) => p.valuation_note).map((p) =>
    `<p class="sub"><span class="mono">${esc(String(p.mint).slice(0, 8))}…</span> ${esc(p.valuation_note)}</p>`).join("");
  v.innerHTML = `<h2>Live Paper Trades</h2><p class="sub">SIMULATED positions only — no real funds. Current price = simulated exit price for the full position (price impact included); liquidation value is the simulated SOL out, with unsellable positions valued at 0.</p>${pos}${vnotes}${hist}<h2>Recent Paper Trades</h2>${closed}`;
}

function vStrategies(v) {
  const s = SNAP.strategy_comparison || { strategies: [] };
  const rows = (s.strategies || []).map((x) => `<tr><td>${esc(x.strategy)}</td><td>${esc(x.status)}</td><td>${pnl(x.net_pnl_sol)}</td><td>${num(x.win_rate)}</td><td>${num(x.expectancy_sol, 6)}</td><td>${x.profit_factor == null ? "NOT MEASURED" : num(x.profit_factor, 2)}</td><td>${num(x.max_drawdown_sol)}</td><td>${num(x.average_trade_sol, 6)}</td><td>${x.unsellable_rate == null ? "NOT MEASURED" : num(x.unsellable_rate)}</td><td>${count(x.trade_count)}</td><td>${sparkline(x.equity_curve, 160, 36)}</td></tr>`);
  v.innerHTML = `<h2>Strategy Comparison</h2><p class="sub">${esc(s.pnl_label || "SIMULATED paper-trading P&L — not real profits")}</p>` +
    table(["Strategy", "Status", "Net P&L (SIM)", "Win rate", "Expectancy", "Profit factor", "Max drawdown", "Avg trade", "Unsellable rate", "Sample size", "Equity curve (sim)"], rows) +
    `<h2>Strategy Status</h2><p class="sub">Live per-strategy state from strategy_statuses. A strategy with 0 trades shows 0 and its reason — it is not presented as actively trading.</p>` +
    strategyStatusHtml(SNAP.strategy_statuses, SNAP.generated_at, variantGateMap());
}

function vExecution(v) {
  v.innerHTML = `<h2>Execution Assumptions</h2>` + executionPanelHtml(SNAP.runner_status, SNAP.execution_assumptions, SNAP.generated_at);
}

function vTiming(v) {
  const t = SNAP.entry_timing || { horizons: [], cohort: {} };
  const rows = (t.horizons || []).map((h) => `<tr><td>${h.horizon_ms} ms</td><td>${count(h.qualifying_launches)}</td><td>${count(h.fills)}</td><td>${count(h.failed_fills)}</td><td>${price(h.average_entry_price)}</td><td>${num(h.average_slippage_pct)}</td><td>${h.net_return_sol == null ? "NOT MEASURED" : pnl(h.net_return_sol)}</td><td>${num(h.win_rate)}</td><td>${num(h.average_return_sol, 6)}</td><td>${esc(h.note)}</td></tr>`);
  v.innerHTML = `<h2>Entry Timing Experiment</h2><p class="sub">${esc(t.cohort_note || "No cohort note recorded.")} Cohort so far: ${count((t.cohort || {}).fills)} fills, ${count((t.cohort || {}).closed_trades)} closed trades, simulated net ${num((t.cohort || {}).simulated_net_pnl_sol)} SOL.</p>` +
    table(["Horizon", "Qualifying launches", "Fills", "Failed fills", "Avg entry price", "Avg slippage %", "Net return (SIM)", "Win rate", "Avg return", "Note"], rows);
}

function vBacktesting(v) {
  const b = SNAP.backtesting || { runs: [] };
  const warn = b.data_quality_warning ? `<div class="warn-banner">⚠ DATA QUALITY: ${esc(b.data_quality_warning)}</div>` : "";
  const rows = [];
  (b.runs || []).forEach((r) => ["training", "validation", "test"].forEach((split) => {
    const x = (r.results || {})[split]; if (!x) return;
    rows.push(`<tr><td>${r.id}</td><td>${esc(r.strategy)}</td><td>${esc(r.status)}</td><td>${esc(r.dataset_range)}</td><td>${split}${split === "test" ? " (untouched holdout)" : ""}</td><td>${count(x.trade_count)}</td><td>${num(x.win_rate)}</td><td>${num(x.net_expectancy, 6)}</td><td>${x.profit_factor == null ? "NOT MEASURED" : num(x.profit_factor, 2)}</td><td>${num(x.max_drawdown)}</td><td>${pnl(x.simulated_net_pnl_sol)}</td></tr>`);
  }));
  v.innerHTML = `<h2>Backtesting</h2>${warn}<p class="sub">Dataset: ${b.dataset ? count(b.dataset.runs) + " runs, " + count(b.dataset.results) + " result rows" : "UNAVAILABLE"}. All backtest P&L is SIMULATED.</p>` +
    table(["Run", "Strategy", "Status", "Dataset range", "Split", "Trades", "Win rate", "Expectancy", "Profit factor", "Max DD", "Net P&L (SIM)"], rows);
}

function vOperations(v) {
  const o = SNAP.operations || { modules: [], providers: [] };
  const mods = table(["Module", "Status", "Last heartbeat", "Detail"],
    (o.modules || []).map((m) => `<tr><td>${esc(m.module)}</td><td>${chip(m.status)}</td><td>${esc(m.last_heartbeat)}</td><td>${esc(m.detail)}</td></tr>`));
  const provs = table(["Provider", "Status", "Last success", "Detail"],
    (o.providers || []).map((p) => `<tr><td>${esc(p.provider)}</td><td>${chip(p.status || "UNKNOWN")}</td><td>${esc(p.last_success_at)}</td><td>${esc(p.detail)}</td></tr>`));
  v.innerHTML = `<h2>System Operations</h2><p class="sub">System ${o.system_online ? "ONLINE" : "OFFLINE"} · last heartbeat ${esc(o.last_heartbeat)}</p>${mods}<h2>Providers</h2>${provs}`;
}

function vDataQuality(v) {
  v.innerHTML = `<h2>Data Quality</h2><p class="sub">How each data point is classified, and how complete the recorded coverage is. Counts of 0 are real measurements.</p>` +
    dataQualityHtml(SNAP.data_quality, SNAP.generated_at);
}

function vAlerts(v) {
  v.innerHTML = `<h2>Alerts</h2>` + alertsSectionHtml(SNAP.alerts, SNAP.generated_at);
}

function vJournal(v) {
  const entries = (SNAP.journal || {}).entries || [];
  v.innerHTML = `<h2>Trade Journal</h2><input type="text" id="j-filter" placeholder="Search mint, context, outcome…"><div id="j-list"></div>`;
  const draw = (f) => {
    const list = entries.filter((e) => !f || JSON.stringify(e).toLowerCase().includes(f.toLowerCase()));
    $("#j-list").innerHTML = list.length ? list.map((e) =>
      `<details><summary>${esc(e.journaled_at)} — ${esc(e.strategy)} · <span class="mono">${esc(e.mint)}</span> · <strong>${esc(e.headline_decision || (e.kind === "rejection" ? "REJECT" : "BUY"))}</strong>${e.headline_reason ? " — " + esc(e.headline_reason) : ""} · ${e.kind === "rejection" ? "rejected — no position opened (SIMULATED)" : "simulated net " + (e.simulated_net_realized_sol == null ? "not yet realised" : num(e.simulated_net_realized_sol) + " SOL")}</summary>
       <p class="sub"><strong>Entry context:</strong> ${esc(e.entry_context)}</p><p class="sub"><strong>Outcome:</strong> ${esc(e.outcome_notes)}</p>
       ${(e.decision_history || []).map((d) => `<p class="sub">${esc(d.decided_at)} — <strong>${esc(d.decision)}</strong>: ${esc(d.reason)}</p>`).join("")}</details>`).join("")
      : empty("No journal entries match.");
  };
  draw("");
  $("#j-filter").addEventListener("input", (e) => draw(e.target.value));
}

function vExperiments(v) {
  const x = SNAP.experiments || { experiments: [] };
  const rows = (x.experiments || []).map((e) => `<tr><td>${esc(e.name)}</td><td>${esc(e.strategy)}</td><td>${esc(e.version)}</td><td>${e.approved ? "yes" : "no"}</td><td class="mono">${esc(JSON.stringify(e.parameters))}</td></tr>`);
  v.innerHTML = `<h2>Experiment Lab</h2><div class="warn-banner">READ-ONLY: ${esc(x.note || "Changes require explicit approval and versioning.")}</div>` +
    table(["Experiment", "Strategy", "Version", "Approved", "Parameters"], rows) +
    `<h2>Experiment Results</h2><p class="sub">Gate verdicts are shown exactly as recorded — FAILING means FAILING, and an unvalidated configuration is labelled UNVALIDATED.</p>` +
    experimentResultsHtml(SNAP.experiment_results, SNAP.generated_at);
}

/* Bootstrap — guarded so the pure helpers above can be loaded under
   node by the test-suite without a DOM. In the browser #nav always
   exists and this runs exactly as before. */
if (typeof document !== "undefined" && $("#nav")) {
  const nav = $("#nav");
  VIEWS.forEach(([id, label]) => {
    const b = document.createElement("button");
    b.textContent = label; b.dataset.view = id;
    b.addEventListener("click", () => { currentView = id; render(); });
    nav.appendChild(b);
  });
  $("#refresh-btn").addEventListener("click", load);
  load();
  setInterval(load, 60000);
  setInterval(tickHeader, 1000);
}
