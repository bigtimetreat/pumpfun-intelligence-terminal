# TEST RESULTS — Pump.fun AI Trading Intelligence Terminal

Final full-suite run (coordinator-verified, 2026-11-24):

```
140 passed, 49 warnings in 50.71s
```

Warnings are deprecation-only (FastAPI `on_event`, starlette/anyio aliases) — harmless.

## Per-file breakdown (each file also run individually, all green)

| Test file | Passed | Covers |
|---|---|---|
| tests/test_foundation.py | 3 | Part 18 schema (all 27 tables), unique constraints, /health paper_only |
| tests/test_ingestion.py | 17 | Both parsers, dedupe, missing-field honesty, one-PumpPortal-connection rule, migrations, DexScreener parsing |
| tests/test_intelligence.py | 4 | Deployer metrics + point-in-time exclusion, funding/graph evidence, bundle observed-vs-inferred |
| tests/test_auditor.py | 4 | UNKNOWN-never-PASS, FAIL/REJECTED on active mint authority, liquidity observed-only → WARNING |
| tests/test_scoring.py | 5 | Deterministic score, point-in-time features, INSUFFICIENT_DATA probability model, calibration bins |
| tests/test_execution.py | 15 | Curve math hand-checked, price impact, landing-time repricing, duplicates, failed fills, unsellable = 0 |
| tests/test_strategies.py | 14 | All five strategies; sniper feature whitelist proven; UNKNOWN-liquidity rejection; volume-without-buyers rejection |
| tests/test_risk.py | 12 | Position/exposure/daily-loss limits, halts, exit variants, emergency controls |
| tests/test_backtesting.py | 21 | Deterministic replay, no look-ahead, chronological splits, untouchable test set, hand-checked metrics, percentages carry n |
| tests/test_analytics.py | 7 | Journal incl. missed opportunities, daily report SIMULATED labelling + zero-trade sections, weekly review |
| tests/test_dashboard_api.py | 19 | All 12 dashboard endpoints on a fresh DB, empty-safe, simulated flags |
| tests/test_runner.py | 2 | Full loop on fake sources: ingest→audit→decisions→heartbeat→report→clean stop; emergency halt |
| tests/test_acceptance.py | 12 | Part 20 acceptance mapping (see below) |
| tests/test_recovery.py | 5 | Backup/restore, restart-without-history-loss, position restoration |
| **Total** | **140** | |

## Part 20 acceptance coverage
Every Part 20 item is covered by an automated test, either in tests/test_acceptance.py (which names/docstrings each item) or by a referenced phase test: token detection/storage, duplicate rejection, creator profile retrieval, funding relationships with evidence, bundle fact-vs-inference separation, unknown-authority and missing-liquidity never passing, independent per-strategy decisions, no future-data access, costs in execution, price impact on large trades, failed sells staying unsold, duplicate order rejection, risk limits halting entries, reproducible backtests, dashboard serving real DB records, offline status on stale heartbeat, restart without history loss, P&L reconciling with fills+fees, and a static no-signing-code check (no keypair/sign/send-transaction code paths exist outside explicit test/doc allowlist mentions).

## Live verification (beyond unit tests)
- PumpPortal: keyless subscribe confirmed live; Solana WS fallback decoded 12/12 real creates in 60s.
- Production runner (started 2026-11-24 ~21:20 UTC): within its first ~10 minutes — 135 tokens tracked, 3,322 strategy decisions, 6 paper trades, 117 market observations, dashboard snapshots pushed to the Worker at 21:25 and 21:30 UTC (HTTP 200).
- Dashboard: Pages https://pfterm.pages.dev (HTTP 200 verified at deploy), Worker /health live {"status":"ok","paper_only":true,"simulated":true}, authenticated sync round-trip proven (401 without token, 200 with, snapshot served from D1).

## Known flake note
tests/test_ingestion.py::test_solana_transaction_undecodable_data_stays_none failed exactly once in an early full-suite run, then passed in isolation, in pairwise combinations, and in 4+ subsequent full-suite runs (including the final 140-pass run). It is a pure-function test with per-call fixtures and no shared state; no root cause was identifiable, so it was left unchanged rather than modified on a guess.
