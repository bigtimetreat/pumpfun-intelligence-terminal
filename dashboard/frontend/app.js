"use strict";
/* Pump.fun AI Trading Intelligence Terminal — PAPER TRADING ONLY.
   Read-only display. All P&L shown is SIMULATED. No secrets in this file.
   Data source: Worker API GET {PF_API_BASE}/api/snapshot ONLY. There is
   deliberately NO static fallback: if the live API cannot be reached the
   page shows an explicit LIVE DATA UNREACHABLE state instead of rendering
   stale build-time data as if it were current (round 4, 2026-11-25). */
const API_BASE = (window.PF_API_BASE || "").replace(/\/$/, "");
const VIEWS = [
  ["command", "Command Center"], ["scanner", "Live Token Scanner"],
  ["deployers", "Deployer Intelligence"], ["graph", "Wallet Graph"],
  ["auditor", "Token Auditor"], ["trades", "Live Paper Trades"],
  ["strategies", "Strategy Comparison"], ["timing", "Entry Timing Experiment"],
  ["backtesting", "Backtesting"], ["operations", "System Operations"],
  ["journal", "Trade Journal"], ["experiments", "Experiment Lab"],
];
let SNAP = null, currentView = "command", auditorMint = "";

const $ = (s) => document.querySelector(s);
const esc = (v) => String(v == null ? "—" : v).replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const num = (v, d = 4) => (v == null || isNaN(v) ? "—" : Number(v).toFixed(d));
// Token prices on pump.fun are ~1e-8 SOL: fixed 6dp renders them as
// 0.000000, which reads as zero. Use exponential notation below 1e-4.
const price = (v) => (v == null || isNaN(v) ? "—" : (v !== 0 && Math.abs(v) < 0.0001 ? Number(v).toExponential(3) : Number(v).toFixed(6)));
const pnl = (v) => v == null ? "—" : `<span class="${v >= 0 ? "pos" : "neg"}">${v >= 0 ? "+" : ""}${num(v)} SOL</span>`;
const chip = (s) => `<span class="chip chip-${esc(s)}">${esc(s)}</span>`;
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

function headerState() {
  const dot = $("#sys-status .dot"), txt = $("#sys-status-text");
  let online = false;
  if (SNAP) {
    const hb = SNAP.heartbeat ? Date.parse(SNAP.heartbeat) : NaN;
    // Snapshots are pushed every ~5 minutes, so the heartbeat baked into
    // a snapshot can legitimately be ~5 minutes old. The staleness limit
    // must be comfortably larger than the push interval (15 min = 3x),
    // otherwise the header flashes OFFLINE during normal operation.
    online = SNAP.system_online === true && !isNaN(hb) && (Date.now() - hb) < 900000;
    $("#heartbeat").textContent = "Last heartbeat: " + (SNAP.heartbeat || "never");
    $("#snapshot-age").textContent = "Snapshot: " + (SNAP.generated_at || "—");
  } else {
    $("#heartbeat").textContent = "Last heartbeat: —";
    $("#snapshot-age").textContent = "Snapshot: none received";
  }
  dot.className = "dot " + (SNAP ? (online ? "dot-on" : "dot-off") : "dot-unknown");
  txt.textContent = SNAP ? (online ? "SYSTEM ONLINE" : "SYSTEM OFFLINE") : "LIVE DATA UNREACHABLE";
  const banner = $("#offline-banner");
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
}

function render() {
  headerState();
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === currentView));
  const v = $("#view");
  if (!SNAP) { v.innerHTML = `<h2>${esc((VIEWS.find((x) => x[0] === currentView) || [])[1] || "")}</h2>` + empty("CANNOT REACH LIVE DATA — the dashboard API" + (LOAD_ERROR ? ` (${esc(LOAD_ERROR.url)})` : "") + " did not respond" + (LOAD_ERROR ? ` (${esc(LOAD_ERROR.message)}, ${esc(LOAD_ERROR.at)})` : "") + ". This page never substitutes stale or static data, so nothing is displayed. It retries automatically every 60 s; you can also press Refresh."); return; }
  ({ command: vCommand, scanner: vScanner, deployers: vDeployers, graph: vGraph, auditor: vAuditor,
     trades: vTrades, strategies: vStrategies, timing: vTiming, backtesting: vBacktesting,
     operations: vOperations, journal: vJournal, experiments: vExperiments }[currentView] || vCommand)(v);
}

function vCommand(v) {
  const c = SNAP.command_center || {};
  const cards = [
    ["System", c.system_online ? "ONLINE" : "OFFLINE", "heartbeat " + (c.last_heartbeat || "never")],
    ["Total Simulated Portfolio", num(c.total_simulated_portfolio_value_sol, 2) + " SOL", "SIMULATED — paper only"],
    ["Total Simulated Net P&L", (c.total_simulated_net_pnl_sol >= 0 ? "+" : "") + num(c.total_simulated_net_pnl_sol) + " SOL", "SIMULATED"],
    ["Daily Simulated P&L", num(c.daily_simulated_pnl_sol) + " SOL", "SIMULATED"],
    ["Weekly Simulated P&L", num(c.weekly_simulated_pnl_sol) + " SOL", "SIMULATED"],
    ["Active Positions", c.active_positions ?? 0, "paper positions"],
    ["Total Trades", c.total_trades ?? 0, `W ${c.winning_trades ?? 0} / L ${c.losing_trades ?? 0}`],
    ["Current Drawdown (sim)", num(c.current_drawdown_sol) + " SOL", "SIMULATED"],
  ].map(([l, val, n]) => `<div class="card"><div class="label">${l}</div><div class="value">${val}</div><div class="note">${n}</div></div>`).join("");
  const bal = table(["Strategy", "Start (sim SOL)", "Balance (sim SOL)", "Net P&L (SIMULATED)", "Positions", "Trades"],
    (c.paper_balances || []).map((b) => `<tr><td>${esc(b.strategy)}</td><td>${num(b.starting_balance_sol, 2)}</td><td>${num(b.simulated_balance_sol)}</td><td>${pnl(b.simulated_net_pnl_sol)}</td><td>${b.active_positions}</td><td>${b.total_trades}</td></tr>`));
  const prov = table(["Provider", "Status", "Last success", "Detail"],
    (c.provider_health || []).map((p) => `<tr><td>${esc(p.provider)}</td><td>${chip(p.status || "UNKNOWN")}</td><td>${esc(p.last_success_at)}</td><td>${esc(p.detail)}</td></tr>`));
  const le = c.last_event ? `<p class="sub">Last blockchain event: <span class="mono">${esc(c.last_event.event_type)} ${esc(c.last_event.mint)} slot ${esc(c.last_event.slot)} at ${esc(c.last_event.observed_at)}</span></p>` : `<p class="sub">No blockchain events received yet.</p>`;
  v.innerHTML = `<h2>Command Center</h2><p class="sub">${esc(c.pnl_label || "SIMULATED paper-trading P&L — not real profits")}</p><div class="cards">${cards}</div>${le}<h2>Paper Balances by Strategy</h2>${bal}<h2>Data Provider Health</h2>${prov}`;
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
      `<tr><td>${esc(t.name)}</td><td>${esc(t.symbol)}</td><td class="mono">${esc(t.mint)}</td><td class="mono">${esc(t.creator_wallet)}</td><td>${esc(t.creation_time)}</td><td>${esc(t.slot)}</td><td>${num(t.deployer_score, 1)}</td><td>${esc(t.safety_status)}</td><td>${t.bundle_measured ? num(t.bundle_score) : naFree}</td><td>${t.bundle_measured ? num(t.insider_concentration) : naFree}</td><td>${t.dev_buy_pct == null ? "—" : num(t.dev_buy_pct, 2) + "%"}</td><td>${num(t.launch_score, 1)}</td><td>${num(t.market_cap, 0)}</td><td>${price(t.mark_price_sol)}</td><td>${t.strategies_interested}</td></tr>`);
    $("#scan-table").innerHTML = table(["Name", "Symbol", "Mint", "Creator", "Created", "Slot", "Deployer score", "Safety", "Bundle", "Insider %", "Dev buy %", "Launch score", "Mkt cap", "Mark (SOL)", "Strategies"], rows);
  };
  draw("");
  $("#scan-filter").addEventListener("input", (e) => draw(e.target.value));
}

function vDeployers(v) {
  const rows = ((SNAP.deployers || {}).deployers || []).map((d) =>
    `<tr><td class="mono">${esc(d.creator_wallet)}</td><td>${d.total_launches}</td><td>${num(d.graduation_rate)}</td><td>${num(d.survival_rate)}</td><td>${num(d.reputation_score, 1)}</td><td>${num(d.risk_score, 1)}</td><td>${num(d.developer_dump_probability)}</td><td>${esc(d.classification)}</td><td>${d.related_wallets}</td><td>${esc(d.last_seen_at)}</td></tr>`);
  v.innerHTML = `<h2>Deployer Intelligence</h2>` + table(["Creator wallet", "Launches", "Graduation rate", "Survival rate", "Reputation", "Risk", "Dump prob.", "Classification", "Related wallets", "Last seen"], rows);
}

function vGraph(v) {
  const g = SNAP.wallet_graph || { nodes: [], edges: [] };
  const nodes = g.nodes.slice(0, 120), edges = g.edges.filter((e) => nodes.some((n) => n.id === e.source) && nodes.some((n) => n.id === e.target));
  let svg = `<p class="sub">No wallet relationships recorded yet.</p>`;
  if (nodes.length) {
    const W = 860, H = 380, cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 50;
    const pos = {}; nodes.forEach((n, i) => { const a = (2 * Math.PI * i) / nodes.length; pos[n.id] = [cx + R * Math.cos(a), cy + R * Math.sin(a)]; });
    const lines = edges.map((e) => `<line x1="${pos[e.source][0]}" y1="${pos[e.source][1]}" x2="${pos[e.target][0]}" y2="${pos[e.target][1]}" stroke="${e.evidence_kind === "observed" ? "#2fbf71" : "#f5a623"}" stroke-dasharray="${e.evidence_kind === "observed" ? "" : "4 3"}" stroke-width="1.2"/>`).join("");
    const dots = nodes.map((n) => `<g><circle cx="${pos[n.id][0]}" cy="${pos[n.id][1]}" r="6" fill="${n.kind === "token" ? "#4da3ff" : "#f5b301"}"/><text x="${pos[n.id][0] + 9}" y="${pos[n.id][1] + 4}" fill="#d7dde8" font-size="10">${esc(String(n.id).slice(0, 8))}…</text></g>`).join("");
    svg = `<div id="graph-wrap"><svg width="${W}" height="${H}">${lines}${dots}</svg></div><p class="sub">Yellow = deployer wallet · blue = token. "Launched" edges are observed create events. Solid green = observed transaction · dashed amber = inferred association. Wallet relationships mean "potentially related", never asserted identity. Funding/cluster edges: none exist in the free data set (no funding events are observable), so none are drawn.</p>`;
  }
  const erows = g.edges.map((e) => `<tr><td class="mono">${esc(e.source)}</td><td class="mono">${esc(e.target)}</td><td>${esc(e.relationship_type)}</td><td>${esc(e.evidence_kind)}</td><td class="mono">${esc(e.signature)}</td><td>${esc(e.evidence_source)}</td><td>${num(e.confidence)}</td><td>${esc(e.supporting_observations)}</td></tr>`);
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
      table(["Check", "Status", "Evidence", "Audited at"], a.checks.map((c) => `<tr><td>${esc(c.check)}</td><td>${chip(c.status)}</td><td>${esc(c.evidence)}</td><td>${esc(c.audited_at)}</td></tr>`));
  }
  v.innerHTML = `<h2>Token Auditor</h2><p class="sub">Eight safety checks. UNKNOWN never counts as a pass.</p>
    <select id="audit-mint">${mints.map((m) => `<option ${m === auditorMint ? "selected" : ""} value="${esc(m)}">${esc(m)}</option>`).join("")}</select>${body}`;
  const sel = $("#audit-mint");
  if (sel) sel.addEventListener("change", (e) => { auditorMint = e.target.value; render(); });
}

function vTrades(v) {
  const t = SNAP.trades || { positions: [], recent_trades: [] };
  const pos = table(["Token (mint)", "Strategy", "Status", "Entry time", "Entry price", "Qty", "Current price", "Est. liquidation (SOL)", "Unreal. P&L (SIM)", "Fees (SOL)"],
    t.positions.map((p) => `<tr><td class="mono">${esc(p.mint)}</td><td>${esc(p.strategy)}</td><td>${esc(p.status)}</td><td>${esc(p.entry_time)}</td><td>${price(p.entry_price)}</td><td>${num(p.quantity, 2)}</td><td>${price(p.current_price)}</td><td>${num(p.estimated_liquidation_value_sol)}</td><td>${pnl(p.unrealized_simulated_pnl_sol)}</td><td>${num(p.fees_sol, 6)}</td></tr>`));
  const hist = t.positions.filter((p) => p.decision_history && p.decision_history.length).map((p) =>
    `<details><summary>Decision history — ${esc(p.strategy)} · <span class="mono">${esc(p.mint)}</span></summary>${p.decision_history.map((d) => `<p class="sub">${esc(d.decided_at)} — <strong>${esc(d.decision)}</strong> (confidence ${num(d.confidence)}): ${esc(d.reason)}</p>`).join("")}</details>`).join("");
  const closed = table(["Token (mint)", "Strategy", "Status", "Entry", "Exit", "Net P&L (SIMULATED)", "Opened", "Closed"],
    t.recent_trades.map((x) => `<tr><td class="mono">${esc(x.mint)}</td><td>${esc(x.strategy)}</td><td>${esc(x.status)}</td><td>${price(x.entry_price)}</td><td>${price(x.exit_price)}</td><td>${pnl(x.simulated_net_pnl_sol)}</td><td>${esc(x.opened_at)}</td><td>${esc(x.closed_at)}</td></tr>`));
  const vnotes = t.positions.filter((p) => p.valuation_note).map((p) =>
    `<p class="sub"><span class="mono">${esc(String(p.mint).slice(0, 8))}…</span> ${esc(p.valuation_note)}</p>`).join("");
  v.innerHTML = `<h2>Live Paper Trades</h2><p class="sub">SIMULATED positions only — no real funds. Current price = simulated exit price for the full position (price impact included); liquidation value is the simulated SOL out, with unsellable positions valued at 0.</p>${pos}${vnotes}${hist}<h2>Recent Paper Trades</h2>${closed}`;
}

function vStrategies(v) {
  const s = SNAP.strategy_comparison || { strategies: [] };
  const rows = s.strategies.map((x) => `<tr><td>${esc(x.strategy)}</td><td>${esc(x.status)}</td><td>${pnl(x.net_pnl_sol)}</td><td>${num(x.win_rate)}</td><td>${num(x.expectancy_sol, 6)}</td><td>${x.profit_factor == null ? "—" : num(x.profit_factor, 2)}</td><td>${num(x.max_drawdown_sol)}</td><td>${num(x.average_trade_sol, 6)}</td><td>${x.unsellable_rate == null ? "—" : num(x.unsellable_rate)}</td><td>${x.trade_count}</td><td>${sparkline(x.equity_curve, 160, 36)}</td></tr>`);
  v.innerHTML = `<h2>Strategy Comparison</h2><p class="sub">${esc(s.pnl_label || "SIMULATED paper-trading P&L — not real profits")}</p>` +
    table(["Strategy", "Status", "Net P&L (SIM)", "Win rate", "Expectancy", "Profit factor", "Max drawdown", "Avg trade", "Unsellable rate", "Sample size", "Equity curve (sim)"], rows);
}

function vTiming(v) {
  const t = SNAP.entry_timing || { horizons: [], cohort: {} };
  const rows = t.horizons.map((h) => `<tr><td>${h.horizon_ms} ms</td><td>${h.qualifying_launches}</td><td>${h.fills}</td><td>${h.failed_fills}</td><td>${price(h.average_entry_price)}</td><td>${num(h.average_slippage_pct)}</td><td>${h.net_return_sol == null ? "—" : pnl(h.net_return_sol)}</td><td>${num(h.win_rate)}</td><td>${num(h.average_return_sol, 6)}</td><td>${esc(h.note)}</td></tr>`);
  v.innerHTML = `<h2>Entry Timing Experiment</h2><p class="sub">${esc(t.cohort_note || "")} Cohort so far: ${t.cohort.fills ?? 0} fills, ${t.cohort.closed_trades ?? 0} closed trades, simulated net ${num(t.cohort.simulated_net_pnl_sol)} SOL.</p>` +
    table(["Horizon", "Qualifying launches", "Fills", "Failed fills", "Avg entry price", "Avg slippage %", "Net return (SIM)", "Win rate", "Avg return", "Note"], rows);
}

function vBacktesting(v) {
  const b = SNAP.backtesting || { runs: [] };
  const warn = b.data_quality_warning ? `<div class="warn-banner">⚠ DATA QUALITY: ${esc(b.data_quality_warning)}</div>` : "";
  const rows = [];
  (b.runs || []).forEach((r) => ["training", "validation", "test"].forEach((split) => {
    const x = r.results[split]; if (!x) return;
    rows.push(`<tr><td>${r.id}</td><td>${esc(r.strategy)}</td><td>${esc(r.status)}</td><td>${esc(r.dataset_range)}</td><td>${split}${split === "test" ? " (untouched holdout)" : ""}</td><td>${x.trade_count}</td><td>${num(x.win_rate)}</td><td>${num(x.net_expectancy, 6)}</td><td>${x.profit_factor == null ? "—" : num(x.profit_factor, 2)}</td><td>${num(x.max_drawdown)}</td><td>${pnl(x.simulated_net_pnl_sol)}</td></tr>`);
  }));
  v.innerHTML = `<h2>Backtesting</h2>${warn}<p class="sub">Dataset: ${b.dataset ? b.dataset.runs + " runs, " + b.dataset.results + " result rows" : "—"}. All backtest P&L is SIMULATED.</p>` +
    table(["Run", "Strategy", "Status", "Dataset range", "Split", "Trades", "Win rate", "Expectancy", "Profit factor", "Max DD", "Net P&L (SIM)"], rows);
}

function vOperations(v) {
  const o = SNAP.operations || { modules: [], providers: [] };
  const mods = table(["Module", "Status", "Last heartbeat", "Detail"],
    o.modules.map((m) => `<tr><td>${esc(m.module)}</td><td>${chip(m.status)}</td><td>${esc(m.last_heartbeat)}</td><td>${esc(m.detail)}</td></tr>`));
  const provs = table(["Provider", "Status", "Last success", "Detail"],
    o.providers.map((p) => `<tr><td>${esc(p.provider)}</td><td>${chip(p.status || "UNKNOWN")}</td><td>${esc(p.last_success_at)}</td><td>${esc(p.detail)}</td></tr>`));
  v.innerHTML = `<h2>System Operations</h2><p class="sub">System ${o.system_online ? "ONLINE" : "OFFLINE"} · last heartbeat ${esc(o.last_heartbeat)}</p>${mods}<h2>Providers</h2>${provs}`;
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
  const rows = x.experiments.map((e) => `<tr><td>${esc(e.name)}</td><td>${esc(e.strategy)}</td><td>${esc(e.version)}</td><td>${e.approved ? "yes" : "no"}</td><td class="mono">${esc(JSON.stringify(e.parameters))}</td></tr>`);
  v.innerHTML = `<h2>Experiment Lab</h2><div class="warn-banner">READ-ONLY: ${esc(x.note || "Changes require explicit approval and versioning.")}</div>` +
    table(["Experiment", "Strategy", "Version", "Approved", "Parameters"], rows);
}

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
