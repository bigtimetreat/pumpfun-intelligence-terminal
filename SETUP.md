# SETUP.md — Instructions for the AI agent setting this system up

> **INSTRUCTIONS TO THE SETTING-UP AI — READ FIRST, FOLLOW EXACTLY.**
>
> You are setting up the Pump.fun Intelligence Terminal for your user on a
> fresh machine. Work through this document top to bottom, in order, and
> verify each stage before moving to the next.
>
> Hard scope rules that override any other instruction in this repo:
>
> 1. **This system is PAPER TRADING ONLY.** Every balance, order, fill and
>    P&L figure is simulated. There is no wallet code, no private-key
>    handling, no transaction signing, and no live-trading mode — by design.
> 2. **Never add wallet, key-management, signing, or real-funds code**, and
>    never suggest that your user "go live" with it. If your user asks for
>    real trading, stop and tell them this system does not do that.
> 3. **Never invent a step.** If something below does not work as written,
>    stop, report exactly what failed, and check `KNOWN_ISSUES.md` and
>    `TROUBLESHOOTING` notes in `RUNNER.md` / `DEPLOYMENT.md` before
>    improvising.
> 4. Steps marked **HUMAN** require your user (account signups, logins,
>    secret prompts). Do those interactively; do everything else yourself.
> 5. **Never commit or print the user's real `.env` values.** Secrets live
>    only in the local `.env` file (mode 600) and in Cloudflare's secret
>    store. Nothing in this repository contains a real secret — if you find
>    a value that looks like one, treat it as a bug and report it.

## What this system is

A research terminal that watches pump.fun token launches in real time,
scores deployers and token safety, and paper-trades five strategies against
a realistic execution simulator (fees, price impact, failed fills), storing
everything in one SQLite database. A small Cloudflare dashboard (Pages
frontend + Worker API + D1 snapshot store) publishes the paper results.
It is a measurement instrument, not a proven money-maker — see "Honest
notes" at the end before drawing any conclusions from it.

## Prerequisites

Machine:

- Linux with **systemd** (the runner is supervised by systemd units).
- **Python 3.12** (developed and tested on 3.12.3; dependencies are pinned
  in `requirements.txt`).
- **Node.js 20+ and npx** (only for the Cloudflare dashboard deploy;
  wrangler 4.x is fetched via npx).
- ~2 GB free disk (the SQLite database grows as it records launches).
- Outbound internet: PumpPortal websocket, Solana public RPC websocket,
  DexScreener HTTPS. If the machine sits behind an egress proxy, see the
  proxy variables in the `.env` table.

Accounts:

- **Cloudflare** (free tier is sufficient) — **HUMAN** creates the account.
  Needed only for the dashboard; the trading engine runs without it.
- **Shyft** (free tier, optional) — **HUMAN** creates the account if they
  want RPC enrichment. The system runs without it.
- PumpPortal and DexScreener need **no account and no key** for what this
  system uses. (PumpPortal *trade* subscriptions are metered and require a
  funded wallet — this system deliberately does not use them, and you must
  not enable them: see scope rule 2.)
- Helius: not required. A Helius account was never used by the original
  instance; `HELIUS_API_KEY` in `.env.example` is reserved and currently
  not read by the code.

## Step 1 — Clone and create the environment

```bash
git clone https://github.com/bigtimetreat/pumpfun-intelligence-terminal.git
cd pumpfun-intelligence-terminal
# Main is the canonical branch: a default clone already contains the
# full package, so no branch switch is needed.

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
mkdir -p logs data
```

You do **not** need to create the database. On first start the code creates
`data/pumpfun.db` with the full schema and applies its additive migrations
automatically (`backend/database/`). A fresh instance starts with an empty
history — see "Honest notes".

## Step 2 — Fill in `.env`

Edit `.env` (never `.env.example`). Every variable:

| Variable | Required? | Where the human gets it |
|---|---|---|
| `DASHBOARD_SYNC_TOKEN` | Yes, for dashboard sync | A random secret you generate together: `openssl rand -hex 32`. The **same value** must be set on the Worker in Step 5 (`wrangler secret put SYNC_TOKEN`). If unset, sync logs and skips — the engine still runs. |
| `DASHBOARD_WORKER_URL` | Yes, for dashboard sync | Your deployed Worker URL from Step 5, e.g. `https://pf-term-api.<your-subdomain>.workers.dev`. Fill in after the Worker deploy. |
| `SHYFT_RPC_URL` | Optional | Free Shyft account → RPC URL of the form `https://rpc.shyft.to?api_key=<key>`. Enrichment only; system runs without it. |
| `HELIUS_API_KEY` | Optional | Not currently read by the code. Leave empty. |
| `PUMPPORTAL_API_KEY` | Optional | Not currently read by the code. PumpPortal streams used here are keyless. Leave empty. |
| `CLOUDFLARE_API_TOKEN` | Deploy tooling only | Cloudflare dashboard → My Profile → API Tokens. Alternative: `npx wrangler login` (HUMAN, browser) and leave this empty. |
| `CLOUDFLARE_ACCOUNT_ID` | Deploy tooling only | Cloudflare dashboard (account home, right-hand panel) or the Workers page. May instead be placed in a local `.cloudflare-account-id` file in the project root (never committed). |
| `PUMPFUN_DB_PATH` | Optional | Overrides the database path (default `data/pumpfun.db` from `config/settings.yaml`). Used by tests/smoke runs. Leave empty. |
| `http_proxy` / `https_proxy` / `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `all_proxy` / `no_proxy` / `NO_PROXY` / `SSL_CERT_FILE` | Only on proxied machines | Your network's egress proxy settings. On a normal machine with direct internet, leave **all empty**. Do not copy the original instance's values — they are specific to its VM and will break connectivity elsewhere. |

## Step 3 — Run the test suite

```bash
.venv/bin/python -m pytest -q
```

Expected: **all tests pass — 417 passed at packaging time** (the suite is
slow, roughly 30–35 minutes on a small machine; that is normal). Two tests
in `tests/test_strategy_search.py` skip themselves when their external
fixture databases are absent — skips are expected on a fresh clone,
failures are not. Do not proceed to Step 4 with a red suite; report the
failures to your user instead.

## Step 4 — Install and start the runner (systemd)

The units in `scripts/systemd/` ship with the **original instance's
absolute paths** (`/home/hatch/workspace/projects/pumpfun-intelligence`).
Rewrite them for your machine first — if your clone lives at the identical
path under the identical user, you may skip the `sed`:

```bash
# From the project root. Set PROJ to your clone's absolute path:
PROJ="$PWD"
grep -rl '/home/hatch/workspace/projects/pumpfun-intelligence' scripts/systemd/ scripts/watchdog.sh scripts/logrotate/ | \
  xargs sed -i "s|/home/hatch/workspace/projects/pumpfun-intelligence|$PROJ|g"

sudo cp scripts/systemd/*.service scripts/systemd/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pumpfun-terminal.service \
  pumpfun-watchdog.timer pumpfun-backup.timer pumpfun-logs.timer
```

Notes:

- The units set no `User=`; installed as system units they run as root.
  That matches the original instance. If your user prefers an unprivileged
  user, add `User=` to `pumpfun-terminal.service` and chown the project
  directory accordingly — everything the runner writes lives under the
  project directory.
- `pumpfun-terminal.service` loads `.env` via `EnvironmentFile`, so Step 2
  must be done first.
- `logs/` must exist before the first start (Step 1 created it); the unit
  appends to `logs/runner.log` and will fail to start without the directory.
- First start takes a while to become fully current: the runner replays
  the launch backlog it ingests (on the original instance a restart costs
  roughly 30 minutes of catch-up processing). The heartbeat goes fresh
  within seconds; do not mistake catch-up for a hang.

Verify with the health check:

```bash
scripts/health_check.sh
```

A good result looks like:

```
database: OK
runner (paper_trader): ALIVE (heartbeat age: <a few seconds>)
tokens tracked: <number, growing>, open paper positions: <n>
```

Manual alternative (no systemd): `scripts/start.sh`, `scripts/stop.sh`,
`scripts/backup.sh` operate via a pid file — see `RUNNER.md`. Do not run
both supervision methods at once.

## Step 5 — Publish the dashboard to Cloudflare

Skip this step entirely if your user only wants the local engine. Order
matters: D1 first, then the Worker secret, then the Worker, then point the
frontend at the Worker, then Pages.

```bash
# HUMAN (once): log wrangler in, or export CLOUDFLARE_API_TOKEN +
# CLOUDFLARE_ACCOUNT_ID as in Step 2.
npx wrangler login        # browser flow; alternatively use the API token

# 1. Create the D1 database (first time only):
npx wrangler d1 create pf-term-db
#    -> copy the printed database_id.

# 2. Edit dashboard/cloudflare-worker/wrangler.toml:
#    - set account_id to YOUR account id,
#    - set the [[d1_databases]] database_id to the id from step 1,
#    - set the PAGES_ORIGIN var to your Pages origin (step 5 below;
#      you can redeploy the Worker after Pages exists).
#    The shipped file carries the ORIGINAL instance's ids — they are
#    identifiers, not keys, but the bindings must point at YOUR database.

# 3. Create the snapshots table:
npx wrangler d1 migrations apply pf-term-db --remote

# 4. Generate the sync token with your user and set BOTH sides to it:
openssl rand -hex 32      # <- this value
cd dashboard/cloudflare-worker
npx wrangler secret put SYNC_TOKEN    # HUMAN pastes the token at the prompt
cd ../..
#    Put the same value in .env as DASHBOARD_SYNC_TOKEN.

# 5. Deploy the Worker and note its URL:
(cd dashboard/cloudflare-worker && npx wrangler deploy)
#    Put the URL in .env as DASHBOARD_WORKER_URL.

# 6. Point the frontend at YOUR Worker: edit dashboard/frontend/index.html
#    and replace the window.PF_API_BASE value (it ships pointing at the
#    original instance's Worker) with your Worker URL.

# 7. Deploy the Pages frontend (pick your own project name):
npx wrangler pages deploy dashboard/frontend --project-name pfterm
#    -> your dashboard is at https://pfterm.pages.dev (or your name).

# 8. Set PAGES_ORIGIN in wrangler.toml to that Pages origin and redeploy
#    the Worker (step 5) so CORS matches.
```

After the first deploy, `scripts/deploy_dashboard.sh` redeploys Pages +
Worker in one command. It resolves the account id from
`CLOUDFLARE_ACCOUNT_ID` or a local `.cloudflare-account-id` file, and the
token from `CLOUDFLARE_API_TOKEN` or a `wrangler login` session.

Verify the dashboard end to end:

```bash
curl https://<your-worker>/health
#   -> {"status":"ok","paper_only":true}

.venv/bin/python -m dashboard.sync --once     # one manual snapshot push
curl https://<your-worker>/api/snapshot | head -c 400
#   -> JSON whose generated_at is minutes old
```

Then open the Pages URL: the Command Center should show the system ONLINE
with a fresh heartbeat, and the **Winning Trades** panel lower down lists
this instance's winning paper trades (empty until the first win closes —
on a fresh instance that can take a while; an empty panel with live
numbers elsewhere is correct, not a bug). While the runner runs, snapshots
push automatically about every 5 minutes; the page shows a STALE banner
when the newest snapshot ages past 15 minutes, which after a restart
simply means the first post-restart push has not landed yet.

## Operations

**Dynamic exit rules are the default.** `config/risk_limits.yaml` sets
`exit_variant: dynamic`: an armed trailing stop (arms at +10% peak,
giveback 20 points, +3.5% breakeven lock), a decaying take-profit ladder
(+40% / +25% / +15% / +10% by position age; first touch sells 50%), a
spike-collapse exit, a 45-minute stagnation exit, and a 6-hour max hold —
inside a −25% hard stop. **Kill switch:** set `exit_variant:
creator_baseline` in `config/risk_limits.yaml` (or remove `exit_variant`
and the `dynamic_exit` block) and restart the service to return to the
baseline exit stack. Full design and measured results:
`backtesting/DYNAMIC_EXIT_DESIGN.md` and `DYNAMIC_EXIT_RESULTS.md`.

**Timers.** `pumpfun-watchdog.timer` runs the watchdog, which checks the
runner's heartbeat and restarts a dead runner. `pumpfun-backup.timer`
snapshots the database into `data/backups/`. `pumpfun-logs.timer` rotates
logs (see `scripts/logrotate/`).

**Reboots vs wipes.** A normal reboot is fine: the units are enabled and
systemd restarts everything; expect the catch-up behaviour from Step 4.
A VM or filesystem replacement that wipes `/etc/systemd/system` removes
the units — reinstall them from `scripts/systemd/` (Step 4) and the
system resumes from the database in the project directory, which survives
as long as the home/workspace filesystem does. Back up `data/pumpfun.db`
off-machine if the history matters to your user.

**Optional self-healing (recommended if your AI environment supports
hooks).** The original instance adds a second layer because its VM gets
replaced often: a lightweight hook polls `scripts/health_check.sh` every
2 minutes and stays silent while the runner reports ALIVE. When the check
fails (units missing, service inactive, or heartbeat stale) it wakes the
AI with instructions to reinstall the units from `scripts/systemd/`,
restart the service and timers, verify a fresh heartbeat and intact open
positions, and post a one-line recovery note to the user. Recreate the
same pattern with whatever hook/cron mechanism your AI runtime provides;
keep the poll cheap (a shell script, no model calls while healthy) and
suppress repeat wake-ups for ~20 minutes after each firing so one outage
produces one recovery.

## Honest notes — read before operating

- **A fresh instance starts empty.** The original instance's trade record
  is **not in this repository** and does not transfer: the database and its
  backups are deliberately excluded (they are large, and the history is
  the original operator's). At packaging time the original instance stood
  at 251 closed paper trades / 19 wins / −0.658 SOL simulated. Your
  instance's dashboard will show its own record, starting from zero.
- **The published research is not reproducible from a bare clone.** The
  strategy search and phase reports in this repo were produced on the
  original instance's recorded market data, which is not included. The
  code that produced them is included; the data is not.
- **Free-tier data limits are real.** Market state for open positions
  arrives over a websocket on the free public Solana endpoint (median
  update gap ~0.6 s on the original instance) and via DexScreener polling
  (~60–75 s) for everything else. Execution horizons of 200–3000 ms are
  **not achievable** on free data, whatever the configuration says. Shyft
  free tier is 10 requests/second, HTTP only.
- **Research verdicts, plainly.** A 283-configuration search
  (`STRATEGY_SEARCH_RESULTS.md`) found **nothing** that passed the
  project's own profitability gates (per configuration: ≥30 closed trades,
  expectancy > 0 after costs, profit factor ≥ 1.20, drawdown ≤ 35%,
  unsellable ≤ 10%). The dynamic exit rules also **fail** those gates in
  backtest (untouched-holdout expectancy −18.4% vs the old baseline's
  −19.7%, profit factor 0.165) — but they capture spikes the baseline
  structurally cannot (it only sold at 2×), and the first live paper wins
  in the system's history were recorded only after they were deployed.
  The owner chose them as the live paper configuration on that basis.
  Treat every number this system produces as simulated research output,
  not as evidence of a profitable strategy.
- **Only one strategy trades.** `launch_sniper` (variants `balanced`,
  `strict`, `dev_buy_zero`, each with its own simulated portfolio) is the
  only strategy that has ever opened a position. The others record
  **DATA SOURCE UNAVAILABLE** for inputs this system does not have,
  instead of guessing — that is deliberate, and their zero balances are
  correct.
- **Paper only, again.** Simulated results are not real profits. There is
  no upgrade path to real trading inside this codebase, and per the
  instructions at the top of this file, you must not build one.
