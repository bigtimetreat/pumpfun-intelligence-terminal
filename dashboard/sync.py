"""Dashboard synchronizer — Phase 8 (spec Parts 17/18).

Builds a compact summary snapshot from the local database (via the same
read functions that back the local dashboard API) and pushes it to the
Cloudflare Worker with an authenticated HTTPS POST. The local machine is
never exposed publicly; this is outbound-only.

Configuration (environment variables, never hard-coded, never logged):
  DASHBOARD_WORKER_URL   e.g. https://pf-term-api.<account>.workers.dev
  DASHBOARD_SYNC_TOKEN   bearer token matching the Worker's SYNC_TOKEN secret

When not configured the sync is disabled gracefully: it logs and skips.
The dashboard is never the authoritative source of trading data (Part 18).

Usage:
  python -m dashboard.sync --once            # build + push (if configured)
  python -m dashboard.sync --once --write-static   # also write frontend/snapshot.json
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib
from datetime import datetime, timezone

log = logging.getLogger("dashboard.sync")

FRONTEND_DIR = pathlib.Path(__file__).resolve().parent / "frontend"
PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]

# Launch-sniper variants (Phase 7 portfolios are keyed (strategy,
# variant); the variant is recorded on paper_positions.variant /
# paper_trades.variant). Order is the contract order for the snapshot.
SNIPER_VARIANTS = ["balanced", "dev_buy_zero", "strict"]


def _session_factory_for(db):
    """A session factory bound to the same engine as ``db``.

    ingestion_quality() and check_alerts() take a session *factory* and
    close the session they open, so they must not be handed the
    snapshot's own session.
    """
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=db.get_bind())


def _variant_breakdown(db) -> dict:
    """Per-variant launch_sniper accounting from paper_positions /
    paper_trades (variant column, Phase 7). Rows whose variant is NULL
    are pre-Phase-7 unattributed rows: they are reported under
    "unattributed" with a note, never guessed into a variant."""
    from backend.database.schema import PaperPosition, PaperTrade

    def _counts(model_variant):
        open_positions = (db.query(PaperPosition)
                          .filter(PaperPosition.strategy == "launch_sniper",
                                  PaperPosition.variant == model_variant,
                                  PaperPosition.status == "OPEN").count())
        closed = (db.query(PaperTrade)
                  .filter(PaperTrade.strategy == "launch_sniper",
                          PaperTrade.variant == model_variant,
                          PaperTrade.status != "OPEN").all())
        wins = sum(1 for t in closed if (t.net_pnl_sol or 0.0) > 0)
        return {"open_positions": int(open_positions),
                "closed_trades": int(len(closed)),
                "wins": int(wins),
                "net_pnl_sol": round(sum(t.net_pnl_sol or 0.0 for t in closed), 6)}

    variants: dict = {}
    seen = list(SNIPER_VARIANTS)
    for (v,) in db.query(PaperTrade.variant).filter(
            PaperTrade.strategy == "launch_sniper",
            PaperTrade.variant.isnot(None)).distinct().all():
        if v not in seen:
            seen.append(v)
    for v in seen:
        variants[v] = _counts(v)
    unattributed = _counts(None)
    if unattributed["open_positions"] or unattributed["closed_trades"]:
        variants["unattributed"] = unattributed
        variants["variant_note"] = (
            "Rows with NULL variant are pre-Phase-7 rows with no recorded "
            "variant; they are reported as 'unattributed' and are NOT "
            "guessed into any named variant.")
    return variants


def _strategy_statuses_section(db) -> dict:
    from strategies.status import strategy_statuses

    statuses = strategy_statuses(db)
    variants = _variant_breakdown(db)
    for entry in statuses:
        if entry.get("id") == "launch_sniper":
            entry["variants"] = variants
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "strategies": statuses,
        "variants": {"launch_sniper": variants},
    }


def _execution_assumptions_section() -> dict:
    """Phase 7 execution-honesty fields.

    These values are NOT persisted in any database table: the executor's
    execution_status() and the exit-signal statuses live in runner
    memory and are injected into the *pushed* snapshot as
    ``runner_status`` by runner/paper_trader.py::_push_snapshot AFTER
    build_snapshot() returns. What is surfaced here is therefore
    labelled NOT PERSISTED, with values verified from the code the live
    runner actually runs (executor defaults + the runner's construction
    of it + the live state provider's capabilities + the exit manager's
    published constants) — never fabricated live readings.
    """
    import inspect

    from execution.paper_executor import PaperExecutor
    from risk.exit_manager import EXIT_SIGNAL_NOTES, EXIT_SIGNAL_STATUS
    from runner.market_state import ReconstructedStateProvider

    failure_rate = inspect.signature(
        PaperExecutor.__init__).parameters["simulated_failure_rate"].default
    has_intervening = callable(
        getattr(ReconstructedStateProvider, "intervening_trades", None))
    return {
        "availability": "NOT PERSISTED — runner-memory only",
        "note": ("Computed in runner memory (PaperExecutor.execution_status() "
                 "and runner status_snapshot()) and injected into the pushed "
                 "snapshot as 'runner_status' after build_snapshot(); not "
                 "stored in any DB table. Values below are verified from "
                 "code defaults/constants for the live configuration."),
        "failure_model": "OFF" if failure_rate == 0 else "ON",
        "simulated_failure_rate": failure_rate,
        "landing_repricing": ("ACTIVE" if has_intervening else
                              "NO-OP (no intervening-trades source)"),
        "intervening_trades_source": bool(has_intervening),
        "exit_signals": {
            name: {"status": EXIT_SIGNAL_STATUS[name],
                   "note": EXIT_SIGNAL_NOTES[name]}
            for name in EXIT_SIGNAL_STATUS
        },
        "verified_from": ("execution/paper_executor.py (simulated_failure_rate "
                          "default; runner/paper_trader.py passes no override), "
                          "runner/market_state.py (ReconstructedStateProvider "
                          "implements no intervening_trades), "
                          "risk/exit_manager.py (EXIT_SIGNAL_STATUS constants)"),
    }


def _experiment_results_section() -> dict:
    """Phase 8 headline results.

    Primary source: backtesting/PHASE8_RESULTS.json (test split, Phase 7
    costs for the five configurations; Phase-5-exact no-network costs
    for the corrected deployer rerun, for comparability with the
    original verdict). Fallback, if the JSON is unavailable: the numbers
    published in EXPERIMENT_RESULTS.md.
    """
    # source: EXPERIMENT_RESULTS.md 2026-11-26 (fallback values, test split)
    fallback_configs = [
        {"config": "FULL", "label": "FULL — current stack", "closed_n": 379,
         "win_pct": 2.37, "expectancy_pct": -14.74, "profit_factor": 0.175,
         "net_sol": -2.762, "max_drawdown_pct": 14.7, "unsellable_pct": 4.53,
         "gates_passed": False},
        {"config": "NO_DEPLOYER", "label": "no-deployer", "closed_n": 406,
         "win_pct": 2.71, "expectancy_pct": -15.76, "profit_factor": 0.168,
         "net_sol": -3.162, "max_drawdown_pct": 15.8, "unsellable_pct": 4.47,
         "gates_passed": False},
        {"config": "NO_FIRST_BLOCK", "label": "no-first-block", "closed_n": 451,
         "win_pct": 2.22, "expectancy_pct": -14.92, "profit_factor": 0.155,
         "net_sol": -3.325, "max_drawdown_pct": 14.9, "unsellable_pct": 4.45,
         "gates_passed": False},
        {"config": "NO_BUNDLE", "label": "no-bundle", "closed_n": 379,
         "win_pct": 2.37, "expectancy_pct": -14.74, "profit_factor": 0.175,
         "net_sol": -2.762, "max_drawdown_pct": 14.7, "unsellable_pct": 4.53,
         "gates_passed": False},
        {"config": "NO_FILTERS", "label": "no-filters (buy everything)",
         "closed_n": 478, "win_pct": 2.51, "expectancy_pct": -15.78,
         "profit_factor": 0.151, "net_sol": -3.724, "max_drawdown_pct": 15.8,
         "unsellable_pct": 4.40, "gates_passed": False},
    ]
    labels = {"FULL": "FULL — current stack", "NO_DEPLOYER": "no-deployer",
              "NO_FIRST_BLOCK": "no-first-block", "NO_BUNDLE": "no-bundle",
              "NO_FILTERS": "no-filters (buy everything)"}
    gate_status = [
        {"strategy": "launch_sniper", "variant": "balanced",
         "status": "FAILING",
         "reason": "VALIDATED AS FAILING — the only strategy with a testable "
                   "record; fails the Part 22 gates (expectancy > 0 and "
                   "PF >= 1.20) in every configuration."},
        {"strategy": "graduation_dip", "variant": None,
         "status": "UNVALIDATED",
         "reason": "DATA SOURCE UNAVAILABLE — lock/burn observation and "
                   "per-trade sell/buy series never recorded; "
                   "would-have-triggered NOT COMPUTABLE."},
        {"strategy": "momentum_confirmation", "variant": None,
         "status": "UNVALIDATED",
         "reason": "DATA SOURCE UNAVAILABLE — per-trade unique-buyer "
                   "series does not exist in stored data."},
        {"strategy": "wallet_following", "variant": None,
         "status": "UNVALIDATED",
         "reason": "DATA SOURCE UNAVAILABLE — no trade stream and no "
                   "wallet-stats producer exists."},
        {"strategy": "hybrid_adaptive", "variant": None,
         "status": "UNVALIDATED",
         "reason": "EVALUATING, degraded: branch (i) gate unpopulated "
                   "(deployer reputation >= 70 in 0 recorded rows), "
                   "branch (ii) blocked by the same absent trade data."},
        {"strategy": "launch_sniper", "variant": "strict",
         "status": "UNVALIDATED",
         "reason": "Zero decision-time-eligible launches by construction — "
                   "corrected as-of reputation max 58.89 never meets the "
                   ">= 60 bar."},
        {"strategy": "launch_sniper", "variant": "dev_buy_zero",
         "status": "UNVALIDATED",
         "reason": "0 closed trades at Phase 8 — no win rate / expectancy / "
                   "PF exists yet."},
    ]
    try:
        data = json.loads((PROJECT_ROOT / "backtesting"
                           / "PHASE8_RESULTS.json").read_text(encoding="utf-8"))
        configs = []
        for name in ("FULL", "NO_DEPLOYER", "NO_FIRST_BLOCK", "NO_BUNDLE",
                     "NO_FILTERS"):
            block = data["experiment1_five_configs"][name]["test"]
            m, g = block["phase7_costs"], block["phase7_gates"]
            configs.append({
                "config": name, "label": labels[name],
                "eligible": int(m["n_eligible"]),
                "closed_n": int(m["n_closed"]),
                "win_pct": round(m["win_rate_closed"] * 100.0, 2),
                "expectancy_pct": round(m["expectancy_pct"], 2),
                "profit_factor": round(m["profit_factor"], 4),
                "net_sol": round(m["net_pnl_sol"], 4),
                "max_drawdown_pct": round(m["max_drawdown_pct_of_deployed"], 2),
                "unsellable_pct": round(
                    m["unsellable_rate_unmeasured_share"] * 100.0, 2),
                "gates_passed": bool(g["passed"]),
            })

        def _arm(split):
            rerun = data["experiment2_corrected_rerun"]

            def _one(key):
                mm = rerun[key][split]["phase5_costs_no_network"]
                return {"expectancy_pct": round(mm["expectancy_pct"], 2),
                        "profit_factor": round(mm["profit_factor"], 4),
                        "closed_n": int(mm["n_closed"])}

            return {"unfiltered": _one("ALL_unfiltered"),
                    "corrected_asof_gate": _one("A_corrected_asof")}

        return {
            "source": "backtesting/PHASE8_RESULTS.json",
            "as_of": data.get("snapshot", {}).get("snapshot_time_utc"),
            "population": int(data["population"]),
            "split_sizes": data["split_sizes"],
            "period": data["period"],
            "configurations_split": "test",
            "configurations_costs": "Phase 7 costs",
            "configurations": configs,
            "corrected_deployer_rerun": {
                "verdict": ("STANDS — Phase 5's conclusion stands: with "
                            "corrected as-of features the deployer gate is "
                            "still worse than unfiltered on the full "
                            "population (PF 0.188 vs 0.342) and a wash on "
                            "the test split (PF 0.243 vs 0.241)."),
                "cost_basis": ("Phase-5-exact treatment (no network costs) "
                               "for direct comparability"),
                "full_population": _arm("full"),
                "test_split": _arm("test"),
                "leak_self_test": data.get("leak_self_test"),
            },
            "per_strategy_gate_status": gate_status,
        }
    except Exception:
        return {
            "source": "EXPERIMENT_RESULTS.md 2026-11-26",
            "as_of": "2026-11-26 19:59:49 UTC",
            "population": 1998,
            "split_sizes": {"train": 999, "validation": 499, "test": 500},
            "configurations_split": "test",
            "configurations_costs": "Phase 7 costs",
            "configurations": fallback_configs,
            "corrected_deployer_rerun": {
                "verdict": ("STANDS — Phase 5's conclusion stands: corrected "
                            "gate PF 0.188 vs unfiltered 0.342 on the full "
                            "population; PF 0.243 vs 0.241 on the test split."),
                "cost_basis": ("Phase-5-exact treatment (no network costs) "
                               "for direct comparability"),
                "full_population": {
                    "unfiltered": {"expectancy_pct": -7.97,
                                   "profit_factor": 0.342, "closed_n": 1948},
                    "corrected_asof_gate": {"expectancy_pct": -9.45,
                                            "profit_factor": 0.188,
                                            "closed_n": 1869}},
                "test_split": {
                    "unfiltered": {"expectancy_pct": -9.49,
                                   "profit_factor": 0.241, "closed_n": 478},
                    "corrected_asof_gate": {"expectancy_pct": -8.83,
                                            "profit_factor": 0.243,
                                            "closed_n": 446}},
                "leak_self_test": {"n_sampled": 25, "passed": True},
            },
            "per_strategy_gate_status": gate_status,
        }


def _data_quality_section(db, providers) -> dict:
    from ingestion.data_quality import ingestion_quality

    quality = ingestion_quality(_session_factory_for(db))
    by_class = quality.get("events_by_data_class", {})
    classification = {name: int(by_class.get(name, 0)) for name in
                      ("CONFIRMED", "OBSERVED", "RECONSTRUCTED", "INFERRED",
                       "UNKNOWN")}
    if "UNCLASSIFIED_PRE_PHASE3" in by_class:
        classification["UNCLASSIFIED_PRE_PHASE3"] = int(
            by_class["UNCLASSIFIED_PRE_PHASE3"])
    provider_list = list(providers or [])
    if not any(p.get("provider") == "helius" for p in provider_list):
        # Truthful per DATA_PROVIDER_AUDIT.md §1.5: Helius is DISABLED /
        # UNAVAILABLE — configured enabled: false, signup refused, no key
        # held, no code path uses it. It must never appear as healthy.
        provider_list.append({
            "name": "helius", "status": "DISABLED",
            "reason": ("no account/key — signup refused, configured "
                       "enabled: false (DATA_PROVIDER_AUDIT.md §1.5)")})
    section = dict(quality)
    section["as_of"] = quality.get("measured_at")
    section["classification_counts"] = classification
    section["token_slot_coverage_pct"] = quality.get("slot_coverage_pct")
    section["providers"] = provider_list
    section["provider_semantics_note"] = (
        "Provider statuses are the dashboard's single-source provider "
        "list, plus Helius as a static DISABLED entry: Helius is "
        "DISABLED/UNAVAILABLE (no account/key) and is never healthy.")
    return section


def _iso_or_none(dt):
    """ISO-8601 UTC, mirroring backend.api.dashboard._iso (naive = UTC)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


# Cap on the winning-trades list shipped in each snapshot; headline
# totals are always computed over ALL wins, never just the listed ones.
WINNING_TRADES_LIST_LIMIT = 25


def _winning_trades_section(db) -> dict:
    """Winning (locked-in) paper trades for the dashboard showcase.

    Win definition is the project's single one: a CLOSED PaperTrade row
    (status != "OPEN") with net_pnl_sol > 0 — the same counting as
    _variant_breakdown() and command_center's _pnl_stats, so this
    section's total_wins always agrees with the Command Center card.

    Peak gain is joined from paper_positions (the position that opened
    the trade: same mint/strategy/variant/opened_at; fallback: same
    mint/strategy/variant, closest closed_at). A win whose peak cannot
    be found reports peak_gain_pct = None — rendered NOT MEASURED by
    the frontend, never estimated. The section also carries the full
    closed-trade context (total closed, overall net P&L) so the panel
    can state the whole record next to the wins.
    """
    from backend.database.schema import PaperPosition, PaperTrade, Token

    closed = db.query(PaperTrade).filter(PaperTrade.status != "OPEN").all()
    overall_net = round(sum(t.net_pnl_sol or 0.0 for t in closed), 6)
    wins = [t for t in closed if (t.net_pnl_sol or 0.0) > 0]
    wins.sort(key=lambda t: (-(t.net_pnl_sol or 0.0), t.id))

    def _peak_gain_pct(trade):
        if not trade.entry_price:
            return None
        pos = (db.query(PaperPosition)
               .filter(PaperPosition.mint == trade.mint,
                       PaperPosition.strategy == trade.strategy,
                       PaperPosition.variant == trade.variant,
                       PaperPosition.opened_at == trade.opened_at)
               .first())
        if pos is None or not pos.peak_price:
            cands = (db.query(PaperPosition)
                     .filter(PaperPosition.mint == trade.mint,
                             PaperPosition.strategy == trade.strategy,
                             PaperPosition.variant == trade.variant,
                             PaperPosition.peak_price.isnot(None)).all())
            if not cands:
                return None
            if trade.closed_at is not None:
                cands.sort(key=lambda p: (
                    abs((p.closed_at - trade.closed_at).total_seconds())
                    if p.closed_at is not None else float("inf")))
            pos = cands[0]
            if not pos.peak_price:
                return None
        return round((pos.peak_price / trade.entry_price - 1.0) * 100.0, 2)

    def _row(trade):
        token = db.query(Token).filter(Token.mint == trade.mint).first()
        exit_gain = None
        if trade.entry_price and trade.exit_price:
            exit_gain = round(
                (trade.exit_price / trade.entry_price - 1.0) * 100.0, 2)
        hold = None
        if trade.opened_at is not None and trade.closed_at is not None:
            hold = (trade.closed_at - trade.opened_at).total_seconds()
        return {
            "mint": trade.mint,
            "name": token.name if token else None,
            "symbol": token.symbol if token else None,
            "strategy": trade.strategy,
            "variant": trade.variant,
            "net_pnl_sol": round(trade.net_pnl_sol or 0.0, 6),
            "entry_price": trade.entry_price,
            "exit_price": trade.exit_price,
            "peak_gain_pct": _peak_gain_pct(trade),
            "exit_gain_pct": exit_gain,
            "hold_seconds": hold,
            "opened_at": _iso_or_none(trade.opened_at),
            "closed_at": _iso_or_none(trade.closed_at),
        }

    rows = [_row(t) for t in wins]
    measured = [r for r in rows if r["peak_gain_pct"] is not None]
    best = (max(measured, key=lambda r: (r["peak_gain_pct"], r["net_pnl_sol"]))
            if measured else None)
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "total_wins": int(len(wins)),
        "total_banked_sol": round(sum(t.net_pnl_sol or 0.0 for t in wins), 6),
        "closed_trades_total": int(len(closed)),
        "overall_net_pnl_sol": overall_net,
        "list_limit": WINNING_TRADES_LIST_LIMIT,
        "trades_listed": int(min(len(rows), WINNING_TRADES_LIST_LIMIT)),
        "best_capture": best,
        "trades": rows[:WINNING_TRADES_LIST_LIMIT],
    }


def _alerts_section(db) -> dict:
    # check_alerts is documented read-only ("no side effects"); the
    # writing path is emit_alerts(), which is deliberately NOT called.
    from monitoring.alerts import check_alerts

    alerts = check_alerts(_session_factory_for(db))
    return {"as_of": datetime.now(timezone.utc).isoformat(),
            "count": int(len(alerts)),
            "alerts": alerts}


def build_snapshot(db=None) -> dict:
    """Assemble the compact snapshot from the local DB (empty-safe)."""
    from backend.api import dashboard as api
    from backend.database import session as db_session

    own = db is None
    if own:
        db_session.create_all()
        db = db_session.SessionLocal()
    try:
        cc = api.command_center(db)
        # Provider status is computed ONCE here and injected into both
        # sections that render it (round-2 fix): command_center() and
        # operations() are built moments apart while the runner writes
        # health rows continuously, and their independent reads could
        # disagree within a single snapshot.
        providers_once = api.provider_statuses(db)
        cc["provider_health"] = providers_once
        scanner = api.scanner(db, limit=50)
        # Auditor page: lead with mints that actually have stored audit
        # results (most recent first). The scanner's newest tokens may
        # not have been audited yet, and leading with them made the page
        # open on a synthetic all-UNKNOWN mint even when hundreds of
        # real audits exist.
        from sqlalchemy import func as _func

        from backend.database.schema import AuditResult as _AuditResult
        audited_mints = [m for (m,) in db.query(_AuditResult.mint)
                         .group_by(_AuditResult.mint)
                         .order_by(_func.max(_AuditResult.id).desc())
                         .limit(20).all()]
        audits = {}
        for mint in audited_mints:
            audits[mint] = api.auditor(mint, db)
        for tok in scanner["tokens"]:
            if len(audits) >= 20:
                break
            if tok["mint"] not in audits:
                audits[tok["mint"]] = api.auditor(tok["mint"], db)
        operations = api.operations(db)
        operations["providers"] = providers_once
        return {
            "paper_only": True,
            "simulated": True,
            "pnl_label": "SIMULATED paper-trading P&L — not real profits",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            # Raw heartbeat TIMESTAMP (ISO) — never a precomputed age —
            # so consumers compute the true age at view time.
            "heartbeat": cc["last_heartbeat"],
            "heartbeat_at": cc["last_heartbeat"],
            "system_online": cc["system_online"],
            "command_center": cc,
            "scanner": scanner,
            "deployers": api.deployers(db, limit=50),
            "wallet_graph": api.wallet_graph(db, limit=200),
            "audits": audits,
            "trades": api.trades(db, limit=50),
            "strategy_comparison": api.strategy_comparison(db),
            "entry_timing": api.entry_timing(db),
            "backtesting": api.backtesting(db, limit=20),
            "operations": operations,
            "journal": api.journal(db, q="", strategy="", limit=50),
            "experiments": api.experiments(db),
            # Phase 9 sections (truthful, read-only; see helpers above).
            "strategy_statuses": _strategy_statuses_section(db),
            "execution_assumptions": _execution_assumptions_section(),
            "experiment_results": _experiment_results_section(),
            "data_quality": _data_quality_section(db, providers_once),
            "alerts": _alerts_section(db),
            # Winning-trades showcase (owner-directed 2026-11-27):
            # closed trades with net_pnl_sol > 0, computed live from
            # the DB on every push — never hard-coded figures.
            "winning_trades": _winning_trades_section(db),
        }
    finally:
        if own:
            db.close()


def _post(httpx, url, payload, token):
    """POST JSON honouring an env proxy explicitly.

    httpx's automatic env-proxy parsing rejects some valid proxy URLs
    (observed on the build machine: 'Invalid port' from the *_PROXY vars),
    so when a proxy is configured we rebuild it with quoted userinfo and
    disable trust_env. With no proxy configured, a plain request is used.
    """
    from urllib.parse import quote, urlsplit

    proxy = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
             or os.environ.get("ALL_PROXY") or os.environ.get("all_proxy"))
    headers = {"Authorization": f"Bearer {token}"}
    if not proxy:
        return httpx.post(url, json=payload, headers=headers, timeout=20)
    s = urlsplit(proxy)
    if s.username and s.hostname:
        port = f":{s.port}" if s.port else ""
        proxy = (f"{s.scheme}://{quote(s.username, safe='')}:"
                 f"{quote(s.password or '', safe='')}@{s.hostname}{port}")
    with httpx.Client(proxy=proxy, trust_env=False, timeout=20) as client:
        return client.post(url, json=payload, headers=headers)


def push_snapshot(snapshot: dict) -> bool:
    url = os.environ.get("DASHBOARD_WORKER_URL", "").rstrip("/")
    token = os.environ.get("DASHBOARD_SYNC_TOKEN", "")
    if not url or not token:
        log.info("dashboard sync not configured (DASHBOARD_WORKER_URL / "
                 "DASHBOARD_SYNC_TOKEN unset) — skipping push")
        return False
    import httpx  # local import so --help works without deps

    try:
        resp = _post(httpx, f"{url}/api/snapshot", snapshot, token)
        if resp.status_code == 200:
            log.info("snapshot pushed to worker (%s)", resp.status_code)
            return True
        log.warning("worker rejected snapshot: HTTP %s", resp.status_code)
        return False
    except Exception as exc:  # never crash the caller
        log.warning("snapshot push failed: %s", type(exc).__name__)
        return False


def write_static(snapshot: dict, path: pathlib.Path | None = None) -> pathlib.Path:
    path = path or (FRONTEND_DIR / "snapshot.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    return path


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description="Push a dashboard snapshot to Cloudflare")
    ap.add_argument("--once", action="store_true", help="build one snapshot and push it")
    ap.add_argument("--write-static", action="store_true",
                    help="also write dashboard/frontend/snapshot.json (local debugging copy ONLY — "
                         "the deployed frontend never reads it; removed as a fallback in round 4)")
    args = ap.parse_args()
    if not args.once:
        ap.print_help()
        return 0
    snapshot = build_snapshot()
    if args.write_static:
        log.info("static snapshot written to %s", write_static(snapshot))
    pushed = push_snapshot(snapshot)
    log.info("sync complete: pushed=%s heartbeat=%s", pushed, snapshot["heartbeat"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
