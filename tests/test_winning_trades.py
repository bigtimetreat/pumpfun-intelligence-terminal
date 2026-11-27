"""Winning Trades panel (owner-directed, 2026-11-27) — data + frontend.

Covers:
* dashboard.sync._winning_trades_section on a seeded fixture DB (never
  the live DB): win definition matches the project's single counting
  (CLOSED PaperTrade rows with net_pnl_sol > 0), totals are computed
  over ALL wins, peak gain is joined from paper_positions, token names
  resolve, rows are largest-first;
* an empty DB yields honest zeros (0 wins, 0.0 banked, best None);
* build_snapshot() carries the section end-to-end;
* the frontend pure helper winningTradesHtml, executed under node
  against the real app.js: headline stats, a rendered win row, the
  explicit zero state, the missing-section UNAVAILABLE panel, the
  malformed-section SYSTEM ERROR, and the truthful full-record line
  (overall net shown, "NOT profitable overall");
* static wiring: the Command Center renders the panel and index.html
  is cache-busted at r6.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.schema import (
    Base, PaperPosition, PaperTrade, SystemHealth, Token,
)
from dashboard.sync import _winning_trades_section, build_snapshot

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
PROJECT_ROOT = __file__.rsplit("/tests/", 1)[0]
FRONTEND = PROJECT_ROOT + "/dashboard/frontend"


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'wt.db'}")
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def _seed(session):
    session.add(SystemHealth(component="paper_trader", status="Running",
                             last_heartbeat=T0, detail="ok"))
    # Win A (biggest banked, biggest peak): +296% peak, +290% exit.
    session.add(PaperTrade(strategy="launch_sniper", mint="WINA",
                           status="CLOSED", variant="balanced",
                           entry_price=1.0, exit_price=3.9,
                           net_pnl_sol=0.1354, opened_at=T0,
                           closed_at=T0 + timedelta(seconds=76)))
    session.add(PaperPosition(strategy="launch_sniper", mint="WINA",
                              status="CLOSED", variant="balanced",
                              quantity=1.0, entry_price=1.0, peak_price=3.96,
                              opened_at=T0,
                              closed_at=T0 + timedelta(seconds=76)))
    session.add(Token(mint="WINA", name="Gigacat", symbol="GIGA"))
    # Win B (smaller): +50% peak, +40% exit.
    session.add(PaperTrade(strategy="launch_sniper", mint="WINB",
                           status="CLOSED", variant="dev_buy_zero",
                           entry_price=2.0, exit_price=2.8,
                           net_pnl_sol=0.0275, opened_at=T0,
                           closed_at=T0 + timedelta(hours=1)))
    session.add(PaperPosition(strategy="launch_sniper", mint="WINB",
                              status="CLOSED", variant="dev_buy_zero",
                              quantity=1.0, entry_price=2.0, peak_price=3.0,
                              opened_at=T0,
                              closed_at=T0 + timedelta(hours=1)))
    # A loss and an open trade: neither is a win; the loss counts in
    # the overall net, the open trade counts nowhere.
    session.add(PaperTrade(strategy="launch_sniper", mint="LOSE",
                           status="CLOSED", variant="balanced",
                           entry_price=1.0, exit_price=0.7,
                           net_pnl_sol=-0.30, opened_at=T0,
                           closed_at=T0 + timedelta(hours=2)))
    session.add(PaperTrade(strategy="launch_sniper", mint="OPEN1",
                           status="OPEN", variant="balanced",
                           entry_price=1.0, exit_price=None,
                           net_pnl_sol=None, opened_at=T0, closed_at=None))
    session.commit()


# ---- sync section ------------------------------------------------------------

def test_winning_trades_section_math(session):
    _seed(session)
    sec = _winning_trades_section(session)
    assert sec["total_wins"] == 2
    assert sec["total_banked_sol"] == pytest.approx(0.1354 + 0.0275)
    assert sec["closed_trades_total"] == 3  # open trade excluded
    assert sec["overall_net_pnl_sol"] == pytest.approx(0.1354 + 0.0275 - 0.30)
    assert sec["trades_listed"] == 2
    # Largest first.
    assert [r["mint"] for r in sec["trades"]] == ["WINA", "WINB"]
    a, b = sec["trades"]
    assert a["name"] == "Gigacat" and a["symbol"] == "GIGA"
    assert a["peak_gain_pct"] == pytest.approx(296.0)
    assert a["exit_gain_pct"] == pytest.approx(290.0)
    assert a["hold_seconds"] == pytest.approx(76.0)
    assert a["closed_at"].startswith("2026-01-01T12:01:16")
    assert b["peak_gain_pct"] == pytest.approx(50.0)
    assert b["exit_gain_pct"] == pytest.approx(40.0)
    assert b["name"] is None  # no Token row -> None, never invented
    # Best capture = highest measured peak gain.
    assert sec["best_capture"]["mint"] == "WINA"
    assert sec["best_capture"]["peak_gain_pct"] == pytest.approx(296.0)


def test_winning_trades_section_empty_db(session):
    sec = _winning_trades_section(session)
    assert sec["total_wins"] == 0
    assert sec["total_banked_sol"] == 0.0
    assert sec["closed_trades_total"] == 0
    assert sec["overall_net_pnl_sol"] == 0.0
    assert sec["best_capture"] is None
    assert sec["trades"] == []


def test_winning_trades_section_missing_peak_is_none(session):
    session.add(PaperTrade(strategy="launch_sniper", mint="NOPEAK",
                           status="CLOSED", variant="balanced",
                           entry_price=1.0, exit_price=1.5,
                           net_pnl_sol=0.02, opened_at=T0,
                           closed_at=T0 + timedelta(minutes=5)))
    session.commit()
    sec = _winning_trades_section(session)
    assert sec["total_wins"] == 1
    assert sec["trades"][0]["peak_gain_pct"] is None  # NOT MEASURED path
    assert sec["best_capture"] is None


def test_snapshot_carries_winning_trades(session):
    _seed(session)
    snap = build_snapshot(db=session)
    assert snap["winning_trades"]["total_wins"] == 2
    assert snap["winning_trades"]["total_banked_sol"] == pytest.approx(0.1629)


# ---- frontend (real app.js under node) ---------------------------------------

def _app_js() -> str:
    with open(FRONTEND + "/app.js") as f:
        return f.read()


def _harness() -> str:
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

const sec = {
  total_wins: 2, total_banked_sol: 0.1629, closed_trades_total: 187,
  overall_net_pnl_sol: -0.7052, trades_listed: 2,
  best_capture: { mint: "EW6ZzDx1E5sLxxxxxxxx", name: "GIGACAT", symbol: "GIGA",
                  variant: "balanced", net_pnl_sol: 0.1354,
                  peak_gain_pct: 296.4, exit_gain_pct: 296.0 },
  trades: [
    { mint: "EW6ZzDx1E5sLxxxxxxxx", name: "GIGACAT", symbol: "GIGA",
      variant: "balanced", net_pnl_sol: 0.1354, peak_gain_pct: 296.4,
      exit_gain_pct: 296.0, hold_seconds: 76,
      closed_at: "2026-11-27T06:17:54+00:00" },
    { mint: "7tJfwB4GHuB64rxxxxxxxx", name: null, symbol: "ORC",
      variant: "dev_buy_zero", net_pnl_sol: 0.0275, peak_gain_pct: null,
      exit_gain_pct: 25.2, hold_seconds: 1089,
      closed_at: "2026-11-27T06:39:35+00:00" },
  ],
};
const html = winningTradesHtml(sec, "2026-11-27T07:00:00Z");
assert(html.includes("Winning trades (locked in)"), "headline label");
assert(html.includes(">2<") || html.includes("value\">2<"), "win count rendered");
assert(html.includes("+0.1629 SOL"), "banked total rendered");
assert(html.includes("+296.4% peak"), "best peak rendered");
assert(html.includes("+296.0% exit"), "best exit rendered");
assert(html.includes("GIGACAT"), "token name rendered");
assert(html.includes("EW6ZzDx1E5sL"), "short mint rendered");
assert(html.includes("+0.1354 SOL"), "row net pnl rendered");
assert(html.includes("1m 16s"), "hold duration formatted");
assert(html.includes("NOT MEASURED"), "missing peak is NOT MEASURED, not a number");
assert(html.includes("187"), "full closed-trade context present");
assert(html.includes("NOT profitable overall"), "truthful overall framing present");
assert(!html.includes("profitable overall.") || html.includes("NOT profitable overall"), "no profitability claim");

// Zero wins: explicit zero state, zeros as data.
const zero = winningTradesHtml({ total_wins: 0, total_banked_sol: 0,
  closed_trades_total: 12, overall_net_pnl_sol: -0.1, trades: [],
  best_capture: null, trades_listed: 0 }, "t");
assert(zero.includes("NO WINNING TRADES RECORDED YET"), "explicit zero state");

// Missing section -> UNAVAILABLE panel (phase 9 convention).
assert(winningTradesHtml(null, "2026-11-27T07:00:00Z").includes("UNAVAILABLE"), "missing section UNAVAILABLE");
// Malformed section -> SYSTEM ERROR panel only.
assert(winningTradesHtml(42, "t").includes("SYSTEM ERROR"), "malformed SYSTEM ERROR");
// Positive count but no listed trades -> UNAVAILABLE, never a bare panel.
assert(winningTradesHtml({ total_wins: 3, trades: [] }, "t").includes("UNAVAILABLE"), "inconsistent section UNAVAILABLE");

console.log("ALL_OK");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_winning_trades_frontend_under_node(tmp_path):
    script = tmp_path / "wt.js"
    script.write_text(_harness() + "\n" + _DRIVER)
    out = subprocess.run(["node", str(script)], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert "ALL_OK" in out.stdout


def test_winning_trades_wiring_and_cache_bust():
    src = _app_js()
    assert "winningTradesHtml(SNAP.winning_trades, SNAP.generated_at)" in src
    assert "Winning Trades — Locked In" in src
    assert "winningTradesHtml }" in src  # exported on window.PF
    with open(FRONTEND + "/index.html") as f:
        html = f.read()
    assert "app.js?v=r6-20261127" in html
    assert "styles.css?v=r6-20261127" in html
