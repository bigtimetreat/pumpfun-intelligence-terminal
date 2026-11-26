# Review Brief — for an external reviewer (written 2026-11-26)

This repository is a **paper-trading only** Pump.fun intelligence terminal built
2026-11-24 from a written spec (see `README.md`, `BUILD_STATUS.md`,
`KNOWN_ISSUES.md`). It contains **no wallet, no private keys, and no signing
code** — that is enforced in the config loader and by tests. All P&L is
simulated. The owner (Garret) asked for this code to be published so an
external reviewer can audit the work and identify where it went wrong.

## What the owner is unhappy about (his words, 2026-11-26)

> "the system sucks it's always down and it has not made a good trade and it
> has only made one type of trade so far it's not working"

## Verified state of the system at the time of publication

- **Uptime failure (real):** the runner was started with a shell script
  (`scripts/start.sh`, nohup), not a managed service. It died at
  ~2026-11-25 02:58 UTC — most likely a VM replacement — and nothing restarted
  it. It was **down ~38 hours** until 2026-11-26 17:03 UTC. It now runs under
  systemd (`scripts/systemd/pumpfun-terminal.service`, `Restart=always`,
  enabled on boot) with a 5-minute heartbeat watchdog timer
  (`scripts/watchdog.sh`). Auto-restart was tested by killing the process;
  systemd revived it and the heartbeat resumed.
- **Trading record (real, from the live DB):** 17 paper trades total,
  **12 closed, 0 wins, net −0.0911 SOL** on a 50 SOL simulated portfolio.
  **Every trade came from one strategy (`launch_sniper`).** The other four
  strategies (graduation dip, momentum confirmation, hybrid adaptive, wallet
  following) have taken **zero** trades.
- **Position-path analysis:** for 10 of 11 measurable sniper trades, the
  recorded price path never rose above entry (peak ≈ −1.1%); one open position
  flashed +11.3% at ~41 min and faded. The entries appear to be the problem,
  not only the exits. A proposed quick-exit variant (+10% take-profit, 30-min
  time exit) is **awaiting the owner's approval** and has not been implemented.
- **Parameter flaw:** the sniper's `strict` variant requires creator
  reputation ≥ 60, but observed reputation scores top out around 56, so that
  variant can never trade as configured. Untouched, awaiting owner approval.
- **Data pipeline:** the free Solana public RPC rate-limited the enrichment
  pipeline (HTTP 429s), leaving most auditor checks UNKNOWN /
  INSUFFICIENT_DATA for long stretches. A free Shyft account (10 RPC req/s,
  HTTP only, no websocket) was wired in as the primary enrichment source on
  2026-11-25; enrichment counts were climbing (authority snapshots 843,
  holder snapshots 10, slot backfills 76/1128 tokens) when the runner died.
  PumpPortal websocket went into outage 2026-11-25 01:22 UTC and had not
  recovered before the outage.
- **Dashboard trust issues (fixed, see KNOWN_ISSUES #22–#26):** prices once
  rendered as 0.000000 (formatting); open positions were starved of price
  observations by a newest-30-tokens scheduler window, freezing marks and
  blocking exits for hours; the web dashboard silently fell back to a
  build-time static `snapshot.json` (empty, offline) whenever its live API
  fetch failed — that fallback has been deleted and the page now shows an
  explicit LIVE DATA UNREACHABLE state instead.

## Not in this repository

- `.env` (contains the Shyft RPC URL with its API key, and the dashboard sync
  token) — excluded on purpose; `.env.example` shows the shape.
- `data/pumpfun.db` (146 MB live SQLite database) and `logs/` — runtime data,
  excluded by `.gitignore`. The numbers quoted above come from that database.
- `.venv/` — Python virtual environment.

## Where a reviewer should start

1. `KNOWN_ISSUES.md` — every defect found so far, in order.
2. `BUILD_STATUS.md` — what was built, round by round, including the repairs.
3. `ingestion/historical_collector.py` — the observation scheduler that
   starved open positions.
4. `strategies/` — why only `launch_sniper` ever fires; whether the other
   strategies' entry conditions can ever be met on free data.
5. `runner/paper_trader.py` + `scripts/systemd/` — the runtime and its
   supervision story.
6. `dashboard/frontend/app.js` — the (now removed) stale-snapshot fallback.

Questions the owner wants answered: Why does only one strategy trade? Why do
the sniper's entries never see a profit? What would you change first?
