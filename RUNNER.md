# RUNNER.md — Phase 7 Continuous Paper Trading

PAPER TRADING ONLY. No wallet, keypair, signing or submission code exists
in this project. All capital is fictional (per-strategy simulated SOL
bankrolls from `config/risk_limits.yaml` / `config/strategies.yaml`).

## Commands

```bash
cd ~/workspace/projects/pumpfun-intelligence

scripts/start.sh          # start in background (logs/runner.log, logs/runner.pid; refuses to double-start)
scripts/stop.sh           # SIGTERM via pid file, waits, reports
scripts/health_check.sh   # process alive? + DB heartbeat/provider status + active alerts
scripts/backup.sh         # copy data/pumpfun.db -> data/backups/pumpfun-<timestamp>.db
scripts/deploy_dashboard.sh   # redeploy Pages frontend + Worker (wrangler, credential-surrogate auth)

# Foreground / one-off runs:
.venv/bin/python -m runner.paper_trader                    # until SIGINT/SIGTERM
.venv/bin/python -m runner.paper_trader --duration 60      # timed smoke run
.venv/bin/python -m runner.paper_trader --solana-only      # skip PumpPortal, RPC fallback only
.venv/bin/python -m monitoring.health                      # health summary (exit 1 if runner not alive)
.venv/bin/python -m monitoring.alerts                      # active alerts (also writes audit_logs rows)
.venv/bin/python -m dashboard.sync --once                  # one dashboard snapshot push
```

Dashboard sync is configured by the gitignored `.env` in the project root
(`DASHBOARD_WORKER_URL` + `DASHBOARD_SYNC_TOKEN`, set 2026-11-24; the
token matches the `SYNC_TOKEN` secret on worker `pf-term-api` and must
never be printed or committed). `start.sh` and the runner both load it.

Emergency halt (blocks all new paper entries; positions still exit):
write `data/emergency_halt.json` via `risk.emergency_controls`
(`EmergencyControls().set_global_halt(True, "reason")`).

## What the loop does each cycle

One async process (`runner/paper_trader.py`). Ingestion runs as separate
tasks (PumpPortal primary via the provider manager — single connection —
Solana WS fallback automatic, PumpSwap/migration tracking, DexScreener
poller at 60s). The supervise loop wakes every ~1s and, in order:

1. **New tokens** (watchlist): seed the reconstructed curve state from the
   create event, run the token auditor once (`audit_results`), build
   point-in-time features + launch score (`feature_snapshots.launch_score`),
   register the mint for sniper-horizon evaluation.
2. **Sniper horizons**: for each pending mint, at
   `decision_time = create_time + horizon` for horizons
   [200…3000] ms × variants [balanced, strict, dev_buy_zero], build
   features as of that decision time (one snapshot per horizon) and let
   `launch_sniper` decide on slot-0-knowable features only.
3. **New migrations**: convert the tracked curve state to a PumpSwap pool
   state and evaluate the observation strategies immediately.
4. **New DexScreener observations**: fold the price into the reconstructed
   state (ratio mapping, below), run the exit manager over every open
   position in that mint, then evaluate graduation_dip /
   momentum_confirmation / hybrid_adaptive (throttled to one evaluation
   per strategy+mint per 60s).
5. **Wallet following** every ~5 min: with no followed-wallet activity in
   stored data it WAITs — the free data set has no per-trade stream, so
   there is nothing honest to follow yet.
6. **Alerts** every ~60s (provider outage > 5 min, emergency halt active,
   daily simulated-loss halt) — logged + written to `audit_logs`, deduped.
7. **Daily report**: if today's `data/exports/daily-<date>.md` is missing
   it is generated (checked at startup and every minute).

Background loops: heartbeat to `system_health` every ~15s (component
`paper_trader`; ingestion writes its own), dashboard snapshot push every
~5 min when configured. BUY decisions route through
`risk/portfolio_limits` + `risk/position_sizing` into the paper executor;
trades and rejections are written to `trade_journal`. Every per-mint unit
of work is try/except-wrapped — one bad mint never stops the process, and
strategy errors never stop ingestion. SIGINT/SIGTERM shut everything down
cleanly (bounded 15s teardown, final heartbeat + audit row).

## State reconstruction (the honest part)

There is no free per-trade stream, so curve/pool state is reconstructed
from what exists — full mapping in `runner/market_state.py`:

- **Create** → verified launch constants, or the create payload's own
  virtual-reserve fields when present.
- **Our fills** → the executor pushes post-fill state back.
- **DexScreener observations** → USD prices can't become absolute SOL
  prices without a SOL/USD rate we don't store, so only the *ratio*
  between consecutive observations moves the state along its
  constant-product curve (`virtual_sol × √ratio`, `k` preserved). The
  first observation only anchors the baseline.
- **Migration** → pool with `sol_reserve` = SOL actually raised on the
  tracked curve (conservative depth), spot price preserved.
- **Anything else** → no state. Strategies WAIT/REJECT with
  "no reconstructable market state" and the executor fails the order
  (`stale_or_missing_market_state`). State is never fabricated.

Known limitations: landing-time repricing captures intervening movement
only at observation granularity (no per-trade queue cost); positions
restored after a restart rebuild cost basis as entry_price × quantity.
