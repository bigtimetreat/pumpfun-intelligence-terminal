# DATA PROVIDER AUDIT — Phase 3 (Data Ingestion)

Scope: `ingestion/`, `runner/market_state.py`, `backend/`,
`config/providers.yaml`, provider connection managers.
System state at audit time: runner LIVE under systemd since the
Phase 2 proxy fix (2026-11-26 18:02 UTC), all three active providers
connected. Paper-only throughout; total spend $0.

Method: every capability below was verified against (a) the provider's
own documentation (URLs cited), and (b) the code paths that actually
use it in this repository. Claims from the Phase 1 audit (F-51…F-59)
were re-checked against current code, not repeated on faith.

---

## 1. Per-provider capability matrix

### 1.1 PumpPortal — `wss://pumpportal.fun/api/data`

| Field | Finding |
|---|---|
| Transport | WebSocket only. **One connection maximum** — the FAQ warns against multiple connections; exceeding subscription limits (≤200 subscribe msgs/s, ≤5,000 addresses/message) draws a temporary ban (bans expire hourly). Enforced in code by the process-wide slot in `ProviderManager` (`open_pumpportal` refuses a second connection). |
| Free subscriptions | `subscribeNewToken`, `subscribeMigration` — free, no API key, no charge (official Fees page). These are the only two subscriptions this system uses. |
| Paid subscriptions | `subscribeTokenTrade`, `subscribeAccountTrade` — API key required, metered **0.01 SOL per 10,000 trades streamed**, charged to the key's wallet (effective 2026-05-01, official Fees page). **Not used**: would break the $0 / paper-only constraint. |
| Rate limits | Subscription-message limits above; data itself is unmetered on the free methods. Data is at "processed" commitment, typically <100 ms behind gRPC (provider claim). |
| Historical data | None. "We only provide live trading data at this time." (FAQ) |
| Create payload fields | `signature, mint, traderPublicKey, txType, name, symbol, uri, initialBuy, solAmount, bondingCurveKey, vTokensInBondingCurve, vSolInBondingCurve, marketCapSol, pool` (best available compilation; the official docs publish no payload schema). |
| Slot in payload | **No.** (F-55's root cause: slot must come from RPC backfill.) |
| Chain timestamp in payload | **No** (one low-quality third-party page claims a `timestamp` field; uncorroborated by official docs and by the payloads stored in our own `token_events.raw_payload` — treated as absent). |
| Raw transaction available | No — parsed event JSON only. |
| Trade event availability | **None on the free tier** (see Paid subscriptions). This is the definitive root cause of the empty buyer/trade features (F-53). |
| Reconnection behaviour | Client-side (this repo): exponential backoff with equal jitter, cap 60 s (`provider_manager.backoff_delay`); on any failure the Solana fallback engages; while the fallback runs, PumpPortal is **re-probed every 120 s** with a 20 s probation before adoption (Phase 2, F-02); a connection silent for 60 s is torn down by the idle-data watchdog (Phase 2, F-03). |
| Data delays / sampling | Full firehose for creates/migrations (no sampling); latency is provider-side <100 ms (claimed) plus this VM's proxy tunnel. |
| Data class | **OBSERVED** — provider-reported, never chain-verified by this feed. |
| Sources | https://www.pumpportal.fun/fees/ · https://pumpportal.fun/FAQ/ · https://pumpportal.fun/data-api/real-time/ |

### 1.2 Solana public RPC — `api.mainnet-beta.solana.com` (HTTP + WSS)

| Field | Finding |
|---|---|
| Transport | HTTP JSON-RPC + WebSocket (`logsSubscribe`). Used here as (a) the keyless fallback launch feed, (b) HTTP fallback for enrichment calls, (c) the websocket source (Shyft free has none), (d) the 60 s `getHealth` probe target. |
| Subscriptions | `logsSubscribe` with `mentions=[pump.fun program]` (used); also available: `accountSubscribe`, `programSubscribe`, `slotSubscribe`, `signatureSubscribe`. No gRPC. |
| Rate limits | Documented per IP: **100 requests/10 s total, 40/10 s per method, 40 concurrent connections, 100 MB/30 s**; "not intended for production", limits changeable, blocks without notice. **This VM's egress IP is shared**, so effective per-method budgets sit near zero for minutes at a time (F-51) — the enrichment collector's per-endpoint limiters with 429 lockouts (45 s doubling to 15 min) exist precisely because of this. |
| Historical data | Yes — `getSignaturesForAddress` (≤1000/page, items carry `slot` + `blockTime`) and `getTransaction`. This is the only free source of slot + chain timestamps for PumpPortal-reported events, and the enrichment backfill uses it. |
| Transaction signatures | Yes — log notifications carry the signature; `getSignaturesForAddress` lists them per address. |
| Slot information | Yes — notifications and `getTransaction` carry `slot`; `getTransaction` carries `blockTime` (the chain timestamp). |
| Raw transaction availability | Yes — `getTransaction` (json encoding, `maxSupportedTransactionVersion: 1` as used by the fallback decoder). |
| Trade event availability | **Partial, and this matters:** `logsSubscribe` on the pump.fun program delivers log notifications for *every* invocation — buys and sells included, for free. But a notification names **no mint and no trader** (only the signature), so trades can be *counted*, never *attributed*, without one `getTransaction` per trade — thousands per minute against a 40/10 s-per-method shared budget. Attribution at firehose scale is therefore **not possible on this endpoint**. Phase 3 adds counting of these notifications in the fallback (`trade_logs_seen` stat) as standing evidence of the stream's existence and volume; it stores nothing per-trade. |
| Reconnection behaviour | Client-side: `run_with_reconnect` with backoff + jitter (cap 60 s); HTTP probe loop every 60 s keeps health truthful while the WS fallback is on standby. |
| Data delays / sampling | `logsSubscribe` is a full stream for the mentioned program (no sampling), but the fallback only runs while PumpPortal is down; while PumpPortal is up, this endpoint serves enrichment + probes only. |
| Data class | **CONFIRMED** when a transaction is fetched and decoded; **OBSERVED** for log-only stubs whose transaction fetch failed. |
| Sources | https://solana.com/developers/docs/references/clusters · https://solana.com/developers/docs/rpc/websocket · https://solana.com/developers/docs/rpc/http |

### 1.3 Shyft — `rpc.shyft.to` (HTTP, key in `.env` only)

| Field | Finding |
|---|---|
| Transport | **HTTP JSON-RPC only on the free tier.** Officially excluded on free: websocket, gRPC/Yellowstone, RabbitStream, accelerated getProgramAccounts (all start at the $199/mo Build tier). |
| Rate limits | Free: **10 RPC req/s, 1 API req/s, unlimited credits**. The enrichment collector paces Shyft at ~6.7 req/s (0.15 s limiter floor) — inside the cap. |
| Methods | Full standard Solana JSON-RPC set over HTTP, including every method this system uses: `getSignaturesForAddress`, `getTransaction`, `getAccountInfo`, `getTokenLargestAccounts`, `getMultipleAccounts`. (Shyft's extended `getTransactionsForAddress` retains only ~3–4 days of history — noted, not used.) |
| Historical data | Yes, via the same RPC backfill methods; it is the primary enrichment transport because it does not share the public endpoint's contended egress budget. |
| Transaction signatures / slot / raw tx | Yes / yes / yes — same shapes as the public RPC. |
| Trade event availability | **No stream on the free tier.** Per-mint trade history could be polled via `getSignaturesForAddress` + `getTransaction` for a *small, prioritised* mint set (this is exactly how bundle measurement already works), but there is no firehose and no subscription. |
| Reconnection behaviour | HTTP per-call: on failure the collector suspends Shyft (60 s, doubling to 15 min) and falls back to the public endpoint *per call*; per-endpoint limiters keep a Shyft failure from tripping the public lockout and vice versa (Phase 2, F-05/F-23). |
| Data class | **CONFIRMED** — chain data read directly. |
| Sources | https://shyft.to (pricing) · https://docs.shyft.to/solana/shyft-rpcs · https://docs.shyft.to/solana/rpc-calls/http.md |

### 1.4 DexScreener — `api.dexscreener.com`

| Field | Finding |
|---|---|
| Transport | HTTPS REST, polling only. No key, no paid tier. |
| Rate limits | **300 requests/min** for the token/pairs family (documented); 60/min for profile/boost families (not used). Both pollers in this repo (market observations + PumpSwap graduation checks) now share **one process-wide pacing gate** (Phase 3 fix for F-39) at a 0.25 s minimum interval — far under the cap, but now *collectively* enforced. |
| Data supplied | Per pair: `priceUsd`/`priceNative`, `marketCap`, `fdv`, `liquidity {usd, base, quote}`, `volume` and `priceChange` per window, `pairCreatedAt` (unix ms), and **`txns` — buy/sell transaction COUNTS per window (m5/h1/h6/h24)**. |
| Trade event availability | No stream, no per-trade data. The `txns` windows are the **only free buy/sell activity data available to this system** — counts of transactions, **never unique buyers** (the provider does not report distinct wallets, and counts must never be relabelled as buyers). Phase 3 now stores h1/h24 buys/sells on every market observation (see §3). |
| Slot / chain timestamp | No slot. `pairCreatedAt` is the pair's creation time only. |
| Raw transaction availability | No. |
| Historical data | No — current snapshot per poll only. |
| Sampling limitations | Poll-based snapshots of the single highest-liquidity pair per mint; pre-migration bonding-curve tokens may have thin or delayed pair coverage; **USD prices only — no curve state** (F-54: `runner/market_state.py` reconstructs state from price *ratios*; absolute SOL levels after creation are not observable from this provider). |
| Reconnection behaviour | Per-cycle retry; failures recorded as provider outages via the manager. |
| Data class | **OBSERVED**. |
| Source | https://docs.dexscreener.com/api/reference |

### 1.5 Helius — DISABLED / UNAVAILABLE

Configured `enabled: false`. A free tier exists but requires an API-key
signup; the signup attempt in an earlier phase was refused by the
provider and no key is held. No code path uses it. (The Phase 2
finding stands: do not pursue the paid CLI signup path — it requires a
funded wallet, which the paper-only / $0 rules forbid.)

---

## 2. The trade/buyer data ceiling — definitive verdict

**Question:** can any free provider, from this environment, supply the
per-trade / buyer data that `momentum_confirmation` and
`hybrid_adaptive` are starved of (stored events are CREATE/MIGRATION
only; `unique_buyers` is 0 across every stored snapshot)?

**Answer: no — not at firehose scale, and not with buyer attribution.**

| Candidate path | Verdict |
|---|---|
| PumpPortal `subscribeTokenTrade` / `subscribeAccountTrade` | Real trade stream, but **metered (0.01 SOL / 10k trades) + API key + funded wallet**. Excluded by the $0 / paper-only rules. |
| Solana `logsSubscribe` (already flowing to the fallback) | Carries every pump.fun trade as a log notification, free — but names **no mint, no trader**. Counting is possible (Phase 3 prototype: `trade_logs_seen`); attribution needs one `getTransaction` per trade against a shared 40 req/10 s-per-method budget. **Cannot feed per-mint buyer features.** |
| Shyft / public RPC polling per mint | Works for a *small prioritised set* (open positions, bundle measurement already does this). At 10 req/s (Shyft) it cannot cover ~1,000+ tracked mints' full trade histories. Targeted reconstruction only. |
| DexScreener `txns` windows | **Buy/sell counts per window — the one scalable free activity signal.** Now captured on every observation (h1/h24). Counts ≠ unique buyers; any strategy feature built on them must be a *count* feature. Whether the strategies consume them is Phase 4's decision, not ingestion's. |
| Helius / paid streaming (Yellowstone etc.) | Unavailable (no key; paid tiers start at $199/mo). |

**Consequence, stated plainly:** `unique_buyers` and any other
distinct-wallet feature **cannot be produced from free data in this
environment** and will remain empty/UNKNOWN. Features must either be
re-based on what exists (DexScreener txn *counts*, create/migration
events, RPC-backfilled facts for prioritised mints) or the strategies
that require them must report DATA SOURCE UNAVAILABLE (Phase 4 owns
that call). Ingestion will not fabricate buyer numbers.

---

## 3. What Phase 3 changed in ingestion

### 3.1 Event provenance (fixes F-41)

Every stored event now preserves, as separate fields:
chain timestamp (`token_events.event_time`, when the provider/RPC
supplies one), slot (`slot`), transaction signature (`signature`),
provider receipt timestamp (`observed_at` = provider observation
time), local processing timestamp (**new** `processed_at`), source
provider (`source`), and the raw payload (`raw_payload`, stored
before interpretation, as before).

* File changed: `ingestion/transaction_parser.py` —
  `persist_token_created` / `persist_migration` now write
  `observed_at` from the provider-observation time only and
  `processed_at` from the local processing time; previously the two
  were merged into `observed_at`. Migration events get the same
  treatment (they previously never set any processing time).
* The PumpPortal receive loop captures the receipt time at socket
  read and the queue worker stamps processing time at handling, so
  the two timestamps measure what they claim (see §3.3).
* Transaction *ordering*: within a slot, ordering is knowable only
  from a fetched block/transaction index, which none of the free
  providers expose for these events. Ordering is therefore recorded
  as **UNKNOWN** (documented here rather than implied); arrival order
  is preserved by row id and used by the out-of-order monitor (§3.4).
* Data completeness is expressed per event by which provenance fields
  are present plus the row's `data_class` (§3.2); the quality report
  measures the percentages.

### 3.2 Data classification (new)

`ingestion/data_classification.py` defines CONFIRMED / OBSERVED /
RECONSTRUCTED / INFERRED / UNKNOWN and the rules that assign them:

* `token_events.data_class` (new column): CONFIRMED when the event
  was decoded from a fetched transaction (Solana fallback with
  mint + block time); OBSERVED for PumpPortal reports, DexScreener
  detections, and log-only stubs; UNKNOWN for anything unrecognised.
* `market_observations.data_class` (new column): OBSERVED.
* `market_state_snapshots.data_class` (new column): **RECONSTRUCTED**
  for every row — the exported curve/pool state is model output
  (launch constants + observed price ratios, F-54), never a
  measurement. The export also now carries `last_observation_at`, and
  `ReconstructedStateProvider` gained `observation_age_seconds()` /
  `is_stale()` so no consumer needs to guess freshness: a state with
  no observation, or one older than the caller's bound, is stale and
  must not be read as a current price.
* Bundle observations keep their existing split — observed grouping
  (OBSERVED) vs inferred relationship (INFERRED) in separate columns;
  the classification module names both classes explicitly.
* Rows written before Phase 3 keep `data_class = NULL`. They are
  reported as UNCLASSIFIED_PRE_PHASE3 in the quality metrics — never
  backfilled with guesses.

Additive schema migration: `backend/database/migrations.py`
(`ensure_added_columns`, idempotent, ALTER TABLE ADD COLUMN only)
wired into both session-factory paths (`build_session_factory`,
`backend/database/session.py::create_all`).

### 3.3 Bounded queue, backpressure, priorities

The PumpPortal receive loop previously persisted **synchronously**
inside the socket loop: one slow database write stalled the feed, and
there was no queue at all. Now (`ingestion/pumpfun_listener.py`):

* A bounded `asyncio.PriorityQueue` (default maxsize 1000) sits
  between the socket and a dedicated worker task. When the queue is
  full the receive loop *waits* — true backpressure — and counts the
  wait (`queue_full_waits`). Nothing is silently dropped; on
  connection close the queue is drained (5 s window) and any residue
  is counted (`queue_dropped_on_close`), not hidden.
* Priorities inside the feed (`payload_priority`): creates (new
  launch detection) 0 → migrations 1 → other/acks 2.
* The five-level spec priority maps onto the architecture as:
  1. **New launch detection** — PumpPortal creates, queue priority 0;
     supervise loop processes new tokens first each cycle.
  2. **Open position observation** — `HistoricalCollector` polls
     open-position mints first, every cycle, ahead of rotation
     (Phase 2/round-3 behaviour, preserved).
  3. **Exit evaluation** — the runner's 30 s exit sweep runs in the
     supervise loop after new observations are applied.
  4. **Strategy evaluation** — sniper-due and strategy evaluation run
     in the same loop after token processing.
  5. **Historical enrichment** — the staged enrichment collector runs
     as its own supervised task on a strict RPC budget, last in
     every contention order (its limiters yield to everything else
     by design).
* Queue depth / max depth / full-waits are in the listener stats and
  in the ingestion heartbeat detail (`ingestion/run_listener.py`).

### 3.4 Monitoring added

`ingestion/data_quality.py::ingestion_quality()` computes, from the
database only: event counts by source/type/class; provenance
completeness %; provider-latency and processing-delay percentiles;
out-of-order arrivals (slot regressions within a source); enrichment
coverage per snapshot table; open-position observation staleness
buckets; market-observation classification and txn-count coverage;
provider outage rows (24 h) as the failed-enrichment proxy (labelled
a proxy — per-mint enrichment failures are not persisted as rows).
It is wired into `monitoring/health.py` (guarded, so a measurement
failure can never take health down) and is the engine behind
DATA_QUALITY_REPORT.md.

Missing-event monitoring: a total feed silence is caught by the
Phase 2 idle-data watchdog (60 s) and the delivery-based health rule
(§3.5); per-event gaps cannot be detected on PumpPortal (the free
stream has no sequence numbers — documented limitation, not a
solvable monitoring gap). Duplicate events: rejected by the signature
unique constraint and counted in listener stats (`duplicates` in the
ingestion heartbeat). Failed enrichment: collector stats in-process +
the outage-row proxy above.

### 3.5 F-59 resolved — PumpPortal health semantics

*Was:* "ok" was recorded at connect and at subscribe; a connected but
data-dead socket kept a fresh-looking "ok" until something else
failed.

*Now:* health semantics are **delivery-based**. The connect row's
detail states plainly "websocket connected (no data delivered yet)";
the listener re-asserts `record_success("pumpportal", "data flowing:
N messages delivered…")` on actual message receipt, throttled to one
row per 60 s (`PumpFunListener._note_message`). Combined with the
dashboard's existing rule (a success older than 900 s reads as
outage) and the 60 s idle watchdog, a silent connection now degrades
to outage on both mechanisms. The Solana probe rows already carried
an explicit "this probes HTTP; the WS fallback is standby" detail;
that honesty is unchanged.

### 3.6 DexScreener changes

* `parse_market_observation` now extracts `txns` h1/h24 buys/sells;
  `store_observation` persists them plus `data_class=OBSERVED`
  (`ingestion/historical_collector.py`). Missing windows stay None.
* F-39 fixed: both DexScreener pollers share one process-wide pacing
  gate (`DEXSCREENER_GATE`, 0.25 s minimum interval) inside
  `fetch_token_pairs`, so the 300 req/min budget is managed
  collectively instead of per-poller.

### 3.7 Configuration

`config/providers.yaml` gained a `capabilities:` documentation block
per provider (transport, subscriptions, rate limits, slot/timestamp
availability, raw-transaction availability, trade-data availability,
reconnection behaviour, data class). Documentation only — provider
code reads the same endpoint keys as before.

---

## 4. Deferred / unchanged, with reasons

* **F-40 (starvation windows outside the position path)** — the
  graduation poller's newest-30 window and the enrichment collector's
  newest-300 queue still orphan older tokens. This is a *scheduling
  policy* question shared with strategy priorities (which old tokens
  deserve budget?) — deferred to Phase 4 rather than re-tuned blindly
  inside an ingestion pass. The orphaning is measured in
  DATA_QUALITY_REPORT.md.
* **F-55 (slot coverage)** — improved only by the existing create-tx
  backfill; no new backfill budget was added this phase. Coverage is
  measured in the quality report; raising it is an enrichment-budget
  decision for Phase 4/6.
* **F-56 (bundle measurement window)** — unchanged (Phase 6 scope).
* **F-18 (startup reprocessing)** — unchanged (deferred in Phase 2;
  still the largest reliability debt).
* **Per-trade storage from the fallback log stream** — counting
  prototype only, by design (§2): the stream cannot attribute trades,
  and storing millions of unattributable rows would buy nothing.
* **DexScreener batch endpoint** (`/tokens/v1`, ~30 mints/call) —
  noted as an available efficiency; not adopted this phase because
  the current per-mint polling is far under budget and changing the
  fetch shape risks the observation format for no measured need.

## 5. Tests

New: `tests/test_phase3_ingestion.py` (17 tests) — classification
rules, migration idempotency on a pre-Phase-3 schema, provenance at
persistence for all four event shapes, listener timestamp pass-through,
queue priority ordering, F-59 throttled delivery health, trade-log
classifier (incl. the ATA/other-program false-positive cases),
txn-count extraction/storage, staleness helpers + export labelling,
and `ingestion_quality` measurements on a seeded database.

Suite totals: **200 passed before → 217 passed after, 0 failed.**
One Phase 2 listener test doubles the payload handler with a
single-argument function; the queue worker therefore detects whether
the handler accepts the Phase 3 provenance timestamps and calls it
accordingly — no Phase 2 assertion or test was changed.

Deployment: additive columns were applied to the live database first
(idempotent migration), then the runner was restarted **once**
(2026-11-26 18:27:26 UTC). Post-restart verification (live DB):
PumpPortal health rows now read "data flowing: N messages delivered
on the live connection"; new `token_events` rows carry `processed_at`
and `data_class=OBSERVED`; new `market_observations` carry txn counts
and `OBSERVED`; new `market_state_snapshots` carry `RECONSTRUCTED`
and, once a state absorbs an observation, `last_observation_at`;
the ingestion heartbeat reports queue depth/max/full-waits. Runner
healthy at last check (heartbeat ~12 s, all providers ok).
