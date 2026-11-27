# Pump.fun AI Trading Intelligence Terminal

> **PAPER TRADING ONLY — NO REAL MONEY, EVER.**
> This is a research platform. It never creates or imports wallet private keys,
> never signs transactions, and has no live-trading mode. All balances, orders,
> fills and P&L are simulated. Simulated results are not real trading profits.

## AI agents: start with SETUP.md

If you are an AI agent asked to install or run this system, read
[`SETUP.md`](SETUP.md) first and follow it in order. It contains the
complete from-zero setup — environment variables, test suite, systemd
service, and Cloudflare dashboard publishing — written for an AI operator,
including which steps need the human. The scope rules at the top of
SETUP.md are binding: paper trading only, no wallet or real-funds code,
ever.

## Overview
A modular research terminal for Pump.fun meme-coin launches: launch detection,
deployer/wallet intelligence, bundle & insider detection, an eight-layer token
safety auditor, five independent paper-trading strategies, realistic paper
execution (landing-time re-pricing, fees, price impact, failed fills),
historical backtesting with Part 22 validation gates, a continuous
paper-trading runner, and a live dashboard — sharing one SQLite intelligence
database while keeping each strategy's logic and performance records
independent.

**Current status: Phases 0–9 complete** (see `BUILD_STATUS.md` for the
authoritative phase table). The paper-trading runner runs continuously
against the live feed, and the dashboard is deployed at
https://pfterm.pages.dev.

## Where to look
- `BUILD_STATUS.md` — authoritative phase-by-phase status.
- `RUNNER.md` — operating the continuous paper-trading runner
  (start/stop/health/backup, emergency halt, what the loop does).
- `DEPLOYMENT.md` — Cloudflare dashboard deployment and sync-token wiring.
- `ENVIRONMENT.md` — the Part 24 environment inspection: what is genuinely
  free/operational vs unavailable on this machine.
- `TEST_RESULTS.md` — full test-suite results and the Part 20 mapping.
- `KNOWN_ISSUES.md` — real known limitations (fee-tier anchors, free-data
  limits, state-reconstruction approximation, and more).
- `CHANGELOG.md` — what was built, phase by phase.
- `RESEARCH_NOTES.md` — design provenance: Document 1, Part 2B GitHub
  research, verified constants, threshold provenance, Part 22 gates.

## Structure
`config/` (settings, providers, strategies, risk limits), `ingestion/`
(listeners, parser, provider manager), `intelligence/` (deployer/wallet/
bundle analysis), `auditor/` (eight-layer token safety), `strategies/`
(five independent strategies), `execution/` (curve/PumpSwap simulators,
fill engine, paper executor), `backtesting/` + `analytics/` (research),
`runner/` (continuous paper trader), `monitoring/` (health/alerts),
`backend/` (FastAPI read API), `dashboard/` (Cloudflare frontend + sync),
`scripts/` (start/stop/health/backup/deploy), `tests/`.

## Run the runner (paper trading)
```bash
scripts/start.sh            # background runner (logs/runner.log, logs/runner.pid)
scripts/health_check.sh     # process alive? + DB heartbeat/provider status
scripts/backup.sh           # snapshot data/pumpfun.db -> data/backups/
scripts/stop.sh             # stop via pid file
```

## Run the backend
```bash
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
# then: GET /health, GET /api/system/health, GET /api/tokens,
# GET /api/strategies/status, and the 12 pages under /api/dashboard/*
```

## Run the tests
```bash
.venv/bin/python -m pytest tests/ -q
```
