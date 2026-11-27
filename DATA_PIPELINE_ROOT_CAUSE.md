# DATA PIPELINE ROOT CAUSE — the ~90-second market-data delay

**Phase 1 deliverable (data-pipeline programme, 2026-11-26).**
**Verdict in one sentence:** the delay is our own polling architecture —
market state is updated by exactly one component, a DexScreener HTTP
poller that sleeps 60 s between cycles and then spends ~14 s fetching
mints one at a time; no streaming trade/curve feed is connected to the
state engine at all. It is **not** the provider, **not** the database,
and **not** the queue — those were measured and are fast (see §3).

All measurements below were taken from the live database on
2026-11-26 ~22:33 UTC ("BEFORE" state, pre-fix). File/line references
are to the code as of this audit.

---

## 1. Measured BEFORE state (live DB, 2026-11-26 22:33 UTC)

| Metric | Measured value |
|---|---|
| Observation gap per open-position mint, last 3 h (696 gaps, 10 positions) | **median 74.1 s, p90 81.1 s, max 2,254.8 s** |
| Same, all mints with ≥4 observations (1,073 gaps) | median 73.7 s, p90 79.9 s |
| First observation after a position opens | 30–94 s for positions opened 19:41–20:03 UTC; **166–179 s** for the five opened 21:38 UTC; one outlier 2,854 s spanning the 21:52 UTC runner restart |
| Distinct mints observed in 3 h / with ≥4 observations | 1,205 / **17** (only open positions + a handful of newest tokens are observed repeatedly) |
| Observations written, last 30 min | 584 rows over 280 mints (~19.5/min — one 30-mint cycle ≈ every 75–90 s plus rotation) |
| Create events, last 2 h: receipt → persisted (queue + DB write) | **median 0.000 s, p90 0.001 s, max 0.43 s** |
| Create events, last 2 h: `event_time` → `observed_at` | median 2.62 s, p90 8.8 s |
| Published `market_state_snapshots`: export time minus the state's last absorbed observation | median 38.9 s, p90 59.9 s (dashboard inherits the poll cadence plus the 60 s publish tick) |

The owner's "~90 seconds" is confirmed and, if anything, generous:
74 s is the *median for open positions*, the best-served mints in the
system. Everything else is observed rarely or never.

## 2. The path, traced end to end

### 2.1 New-token detection — real-time, NOT the bottleneck

`ingestion/pumpfun_listener.py::PumpFunListener._run_pumpportal_once`
opens the single PumpPortal websocket and sends exactly two
subscriptions:

```python
await ws.send(json.dumps({"method": "subscribeNewToken"}))
await ws.send(json.dumps({"method": "subscribeMigration"}))
```

Creates and migrations arrive push-based, are stamped with receipt
time, and go through a bounded priority queue
(`PumpFunListener._queue_worker`) to
`transaction_parser.persist_token_created`. Measured queue+persist
latency is ~0 ms median (§1). The runner's supervise loop
(`runner/paper_trader.py::_supervise_loop`, `poll_interval = 1.0` s)
then processes new tokens (`_process_new_tokens`, capped at
`max_tokens_per_cycle = 25`/cycle) — seconds, not minutes.

**Secondary defect on this path (contributes variance, not the 90 s):**
the F-03 idle watchdog, `idle_timeout_seconds = 60.0`
(`PumpFunListener.__init__`), tears the PumpPortal connection down
after 60 s without a create/migration message and engages the slower
Solana `logsSubscribe` + per-create `getTransaction` fallback.
Pump.fun launch flow is bursty; 60 s of silence is normal in a lull.
Live evidence: `provider_health` at 2026-11-26 22:31:48 UTC —
`pumpportal: outage — "PumpPortal idle: no data for 60.0s"`, and 57 of
the last 400 creates arrived via the fallback source. The websocket
layer already has `ping_interval=20` liveness; a 60 s *data*-idle
limit misfires on healthy-but-quiet connections. (Fix applied in this
programme: raised to 180 s — see §5.)

### 2.2 Buy/sell ingestion — DOES NOT EXIST (the actual root cause, part 1)

No component receives trade data into the state engine:

* PumpPortal `subscribeTokenTrade` / `subscribeAccountTrade` are
  **not** subscribed — correctly so: since 2026-05-01 they require an
  API key linked to a wallet funded with ≥ 0.02 SOL and are metered
  at 0.01 SOL per 10,000 trades (verified on the official fees page,
  https://www.pumpportal.fun/fees/, re-checked 2026-11-26; see
  PROVIDER_COMPARISON.md). Excluded by the paper-only / $0 rules.
* A codebase-wide search finds **no** `accountSubscribe`,
  `programSubscribe`, or any other Solana websocket subscription
  outside the fallback's `logsSubscribe`.
* The fallback's `logsSubscribe` stream *does* see every pump.fun
  trade as a log notification — and deliberately only **counts** them
  (`PumpFunListener.run_solana_fallback` →
  `transaction_parser.is_pump_trade_logs`, `stats["trade_logs_seen"]`),
  because a log notification names no mint and attribution would need
  one `getTransaction` per trade. It also only runs while PumpPortal
  is down.

So between a token's creation and its DexScreener polls, **trades move
the real bonding curve and nothing in this system hears about it.**

### 2.3 Market-data updates — a 60 s HTTP polling loop (the actual root cause, part 2)

The *only* writer of `market_observations`, and therefore the only
input to `runner/market_state.py::ReconstructedStateProvider.
apply_observation`, is the DexScreener poller:

* `ingestion/historical_collector.py::HistoricalCollector.run` —
  `enrich_once()` then `await wait_for(stop_event.wait(),
  timeout=self.poll_interval_seconds)` with
  `poll_interval_seconds = 60.0`. The runner passes
  `dexscreener_interval = 60.0` (`runner/paper_trader.py::PaperTrader.
  __init__`; CLI `--dexscreener-interval` default also 60.0).
* `HistoricalCollector.enrich_once` fetches mints **sequentially, one
  HTTP request per mint**, capped at `max_mints_per_cycle = 30`, with
  `await asyncio.sleep(0.25)` after every mint plus the process-wide
  `_DexScreenerGate` minimum interval of 0.25 s (F-39). A 30-mint
  cycle therefore takes ~14 s of fetching on top of the 60 s sleep.
* **60 s sleep + ~14 s cycle ≈ 74 s** — this arithmetic reproduces the
  measured 74.1 s median gap for open positions exactly. The delay is
  not an emergent mystery; it is the configured period of this loop.
* Open positions are the poller's priority set
  (`HistoricalCollector.priority_mints` — polled first every cycle),
  which is why positions get the 74 s median while the rotation
  behind them (newest tokens filling the remaining budget of 30)
  leaves the other ~3,200 tracked mints effectively unobserved
  (17 mints with ≥4 observations in 3 h, §1).
* `apply_observation` additionally treats the **first** observation
  for a mint as a baseline anchor that does not move the state
  (ratio mapping needs two points), so a position's first *real* mark
  can lag a full extra cycle behind its first observation.

### 2.4 Strategy evaluation and exit monitoring — downstream of the poller

* `runner/paper_trader.py::_process_new_observations` consumes new
  `market_observations` rows by watermark on the 1 s supervise loop —
  fast once a row exists. The rows are what is slow.
* Observation-driven strategy evaluation is throttled per
  (strategy, mint) by `obs_eval_interval = 60.0`
  (`PaperTrader.__init__`, applied in
  `_evaluate_observation_strategies`): graduation_dip /
  momentum_confirmation / hybrid_adaptive can re-evaluate a mint at
  most once a minute even when data arrives.
* Exit management (`_manage_exits`) is called on every observation
  and is **not** throttled — but it can only react when an observation
  lands, i.e. every ~74 s for an open position. The scheduled
  time-exit sweep (`exit_sweep_interval = 30.0`, `_sweep_time_exits`)
  re-evaluates on the same stale state.
* The launch sniper's decision horizons (200–3,000 ms from create)
  are evaluated from stored point-in-time features, but the curve
  state they price against is the launch-constant seed until the
  first DexScreener observations rescale it — minutes later, if ever
  (consistent with FIRST_BLOCK_RESEARCH.md: no sub-second horizon is
  real in this environment; median first post-entry market state
  ~150 s, Phases 5/7).

### 2.5 Database and queues — measured, NOT a bottleneck

* PumpPortal queue → DB persist: median 0.000 s (§1).
* SQLite runs WAL + `busy_timeout=30000` (`provider_manager.
  build_session_factory`); no lock-wait signature in the latency data.
* The DexScreener cycle's ~14 s is HTTP fetch time through the egress
  proxy (0.25 s pacing sleeps included), not database time:
  `store_observation` is a single-row commit per mint.

### 2.6 Provider/API — NOT the bottleneck

* PumpPortal delivers creates push-based; receipt-side latency is in
  the 2.6 s median `event_time → observed_at` figure (proxy + node
  delivery), two orders of magnitude below the poll cadence.
* DexScreener's documented budget (~300 req/min) is nowhere near
  binding: the poller issues ~30 requests per ~75 s ≈ 24/min. The
  0.25 s self-pacing and the 60 s inter-cycle sleep are **our**
  settings, not the API's limits.
* Solana public RPC websocket is already connected (fallback) and
  its documented limits (100 req/10 s/IP, 40 concurrent connections —
  solana.com cluster docs) leave ample room for a subscription feed;
  it was simply never used for market state.

## 3. Complete interval / throttle inventory (grep-verified)

| Setting | Value | Where | Effect |
|---|---|---|---|
| DexScreener poll interval | **60 s** | `runner/paper_trader.py` `dexscreener_interval`; `ingestion/historical_collector.py` `poll_interval_seconds` | **The 90 s delay: inter-cycle sleep** |
| DexScreener per-mint pacing | 0.25 s sleep + 0.25 s shared gate | `historical_collector.enrich_once`, `_DexScreenerGate` | ~14 s cycle fetch time on top of the sleep |
| Mints per DexScreener cycle | 30 cap | `HistoricalCollector.max_mints_per_cycle` | Starves everything except positions + newest |
| Observation-strategy eval throttle | 60 s per (strategy, mint) | `paper_trader.py` `obs_eval_interval` | Caps dip/momentum/hybrid re-evaluation |
| PumpSwap graduation poll | 120 s | `paper_trader.py` `pumpswap_interval`; `ingestion/pumpswap_listener.py` | Migration detection fallback cadence |
| PumpPortal idle watchdog | 60 s → **180 s (fixed, §5)** | `ingestion/pumpfun_listener.py` `idle_timeout_seconds` | Tore down quiet-but-healthy create feed |
| Exit sweep | 30 s | `paper_trader.py` `exit_sweep_interval` | Time-exit granularity (on stale state) |
| Supervise loop poll | 1 s | `paper_trader.py` `poll_interval` | Not a factor |
| Heartbeat | 15 s | `paper_trader.py` `heartbeat_interval` | Not a factor |
| Dashboard sync | 300 s | `paper_trader.py` `sync_interval` | Dashboard only |
| State publish tick | 60 s | `_supervise_loop` report check → `_publish_market_states` | Dashboard staleness, not trading |
| Wallet-following eval | 300 s | `paper_trader.py` `wallet_interval` | Strategy has no data source regardless (Phase 4) |
| Alerts check | 60 s | `paper_trader.py` `alerts_interval` | Not a factor |
| Availability probe cache | 60 s TTL | `paper_trader.py::_current_data_availability` | Not a factor |
| PumpPortal re-probe (fallback mode) | 120 s / 20 s probation | `pumpfun_listener.py` | Recovery only |
| Solana health probe | 60 s | `provider_manager.solana_probe_loop` | Health rows only |
| Enrichment RPC pacing | 2 s → 30 s adaptive | `ingestion/enrichment_collector.py` | Enrichment only |

## 4. Determination

**Scheduler/polling design (ours), in two parts:**

1. **No streaming market-data path exists.** The one real-time feed
   we run (PumpPortal) is subscribed only to creates/migrations; its
   trade streams are paid/key-gated and excluded; no Solana
   websocket subscription feeds market state.
2. **The substitute is a 60 s-interval HTTP poller** whose configured
   period (60 s sleep + ~14 s sequential fetch, 30-mint cap) *is* the
   measured ~74–90 s cadence, and which can only ever keep ~30 mints
   fresh.

Provider: exonerated by measurement. API limits: not binding.
Database/queue: exonerated by measurement (~0 ms persist).

## 5. The smallest fix (implemented in this programme)

**Add a standard Solana websocket `accountSubscribe` stream over the
bonding-curve accounts of the mints that matter, and drive market
state from it.** The bonding-curve account *is* the market state:
every buy/sell rewrites it, and a notification delivers the exact
post-trade reserves — no per-trade RPC calls, no polling.

* New `ingestion/curve_stream.py`: one websocket to the Solana
  public RPC endpoint we already use (`wss://api.mainnet-beta.
  solana.com`, via the existing proxy-aware `connect_websocket`),
  `accountSubscribe` (commitment `processed`, per-mint slot-ordering
  guard) on bonding-curve accounts; Anchor account decode
  (discriminator + five u64 reserves + `complete` flag) **verified
  against live chain data before deployment** (decoded
  `token_total_supply` = 10¹⁵ exactly; virtual − real token reserves
  = 279,900,000 = the known constant offset; virtual SOL ≥ the
  create-payload value).
* Subscription set, priority-ordered: open positions first, then the
  newest launches (bonding-curve key is carried in 90% of stored
  create payloads — 2,977/3,315), capped at 150 concurrent
  subscriptions — far inside the public endpoint's documented limits.
* Each notification → exact `CurveState` →
  `ReconstructedStateProvider.apply_chain_state` → persisted to the
  new `curve_state_updates` table with Phase 3 provenance (source
  `solana_rpc_ws`, class CONFIRMED, slot, receipt time) → exit
  management runs immediately (unthrottled, as with observations);
  observation-strategy evaluation follows under its existing
  throttle. DexScreener ratio-rescaling yields to fresh chain state
  and resumes automatically if the stream goes stale (>120 s), so
  the poller remains the fallback, not a competitor.
* Reconnect with the existing backoff helper; full resubscription on
  reconnect; health rows recorded like every other provider path.
* Secondary fix: PumpPortal idle watchdog 60 s → 180 s (§2.1).

**What this does not change:** any strategy, threshold, sizing, or
exit rule; the paper executor's accounting (chain state replaces the
reconstruction as the mark — a paper fill never moved the real curve,
and the streamed state now says so honestly); graduated (PumpSwap)
positions, which keep DexScreener marks (pool reserves live in vault
accounts; streaming them is a documented follow-up, not needed for
the current all-curve open book).

**Expected result (to be replaced by AFTER measurements in §6):**
open-position state updates on every trade, with chain→receipt
latency of roughly 1–a few seconds through the public endpoint and
proxy — the polling delay eliminated for subscribed mints, per the
calibration in PROVIDER_COMPARISON.md. This is a real-time feed, not
first-block/shred infrastructure.

## 6. AFTER measurements

**Cutover: 2026-11-26 22:57:38 UTC** (systemd units reinstalled
after a VM replacement had wiped them; `pumpfun-terminal` started
on the new code; "restored 10 open paper positions from DB" logged
22:57:40 UTC). History before cutover is unchanged and remains
poller-based; everything below is post-cutover production data.

### Stream-fed state freshness (the direct BEFORE/AFTER comparison)

Measured over the first ~9 minutes of production operation
(22:57:38–23:06:40 UTC) from `curve_state_updates`:

- 535 applied updates across 27 tracked mints.
- **Inter-update gap for stream-fed mints: median 0.612 s,
  p90 6.1 s** (n = 508 consecutive pairs); 77% of gaps ≤ 2 s.
  BEFORE (DexScreener poller, open positions, §2): **median 74.1 s,
  p90 81.1 s**. The polling delay is eliminated for every mint the
  stream covers: state now moves when the token trades (the most
  active tracked mint received 464 updates in 531 s, including
  bursts of 4 updates inside one second), not when a 60 s timer
  fires. The largest observed gap (230.6 s) is a mint that simply
  did not trade in that span — silence means no trades, not
  latency. This matches the calibrated expectation for a free
  standard websocket (~1 to a few seconds); no sub-second claim is
  made.

### Open-position coverage at cutover

- Initial sync installed exact chain marks for the open positions
  ~16 s after service start (22:57:54 UTC).
- 5 of the 10 positions at cutover hold sane launch state and are
  stream-covered. The other 5 are the anomaly class below: their
  decoded states were **rejected by the plausibility gate** and
  they remain on DexScreener-poller coverage — which itself has no
  usable price for them (their stored observations carry NULL
  marks). These are dead tokens: their curve accounts show 2–3
  lifetime signatures and token reserves at pristine launch state.
- The position set kept trading normally on the new pipeline:
  one position closed by the system's own exit rules at 23:03:56
  UTC and a new one opened at 23:03:57 UTC; 10 open at the end of
  the window.

### Pre-deployment anomaly investigation (why the gate exists)

Standalone initial-sync smoke tests surfaced decoded virtual-SOL
values that are impossible for a classic curve (138,619 SOL;
identical 137,401.2515 SOL shared by two unrelated mints).
Probing 60+ live accounts via both Shyft and the public RPC
(identical results — not a provider misalignment) resolved the
anomaly into two classes:

1. **Mayhem-mode curves are real and decode correctly.** Every
   sub-30 SOL virtual-SOL sample (0.05–15 SOL) was a mayhem token:
   the mayhem agent's second billion tokens sell into the curve,
   pushing virtual token reserves above the classic 1.073B launch
   figure (1.152B observed) and draining virtual SOL toward zero.
   The gate therefore applies a per-class envelope, keyed on the
   create payload's `is_mayhem_mode`.
2. **A minority of never-traded classic accounts carry an
   out-of-band virtual-SOL value from creation** (73,872–144,198
   SOL observed; token reserves at pristine launch state; the same
   value appearing on unrelated accounts). The mechanism is
   unresolved (KNOWN_ISSUES F-64), but the values are not curve
   state and must never reach exit pricing.

`plausible_curve_state` (ingestion/curve_stream.py) enforces the
envelope at the stream's single offer gate — total supply exactly
1B, virtual−real token offset exactly 279,900,000, virtual SOL
≤ 130 SOL, plus the per-class bands — before the slot guard, so a
rejected state consumes nothing. Rejections are counted in the
stream stats (`rejected_implausible`). In the pre-deploy smoke
test the gate accepted the 5 sane position marks and rejected all
5 anomaly-class marks, including the 75,806 SOL value that would
otherwise have priced a dead token ~2,500× above its launch price.
