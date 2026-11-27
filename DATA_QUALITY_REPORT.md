# DATA QUALITY REPORT — Phase 3 (Data Ingestion)

All numbers below were **measured** against the live database
(`data/pumpfun.db`, read-only queries) — none are estimates.
Baseline scan: **2026-11-26 18:19–18:20 UTC** (pre-deployment, via
full-table SQL). Post-deployment scan: **2026-11-26 18:30 UTC** via
the new `ingestion.data_quality.ingestion_quality()` — the same
function now wired into `monitoring/health.py`, so these numbers are
reproducible at any time. The runner was live during both scans;
counts drift slightly between queries on a live system.

---

## 1. Event inventory and provenance completeness

Baseline (18:19 UTC): 1,250 tokens; 1,295 token events
(CREATE 1,207 / MIGRATION 88; PumpPortal 1,205 / Solana WS 90).

| Provenance field | PumpPortal events | Solana WS events | All events |
|---|---|---|---|
| Chain timestamp (`event_time`) | **0 / 1,205 (0%)** | 85 / 90 (94.4%) | 6.56% |
| Slot | **0 / 1,205 (0%)** | 90 / 90 (100%) | 6.95% |
| Signature | 100% | 100% | 100% |
| Mint identified | 100% | 85 / 90 (94.4%; 5 stubs with mint NULL, never guessed) | 99.6% |
| Creator wallet (tokens) | 93.7% | 100% | 94.2% |

Token-level slot coverage: **99 / 1,250 = 7.92%** at baseline (Phase 1
measured 8.4% of 1,128 — same order, denominator grew). Post-restart
(18:30 UTC): 7.5% of 1,347 tokens and **climbing only via the
create-transaction backfill**; no Phase 3 change manufactures slot
data the providers do not send (see DATA_PROVIDER_AUDIT §1.1: the
PumpPortal create payload has no slot field — this is a provider
fact, not a parsing gap).

**Processing time (new in Phase 3):** pre-Phase-3 rows have no
`processed_at` (reported as UNCLASSIFIED_PRE_PHASE3, 1,369 rows at
18:30 UTC). Every event written after the 18:27 UTC restart carries
it: 26 / 26 at first post-restart scan, growing with the firehose.

## 2. Latency and processing delay (measured)

* **Provider latency** (chain time → provider observation, the 85
  fallback events that carry both): p50 **11.9 s**, p95 **33.0 s**,
  max **81.3 s**, mean 15.1 s. This is the Solana-fallback path
  (log notification + `getTransaction` fetch), not PumpPortal —
  PumpPortal events carry no chain time, so their latency is
  **not measurable** and is reported as such, not estimated.
* **Processing delay, old pipeline** (observed → row created,
  baseline proxy via `created_at − observed_at`): 1,278 / 1,295 rows
  ≤1 s, but **3 fallback events were written >60 s after observation
  (worst +101.7 s)** — the synchronous in-loop transaction fetch
  stalling persistence, exactly the failure mode the bounded queue
  removes on the primary feed.
* **Processing delay, new pipeline** (observed → processed, first 26
  post-restart events): p50 **0.0 s**, p95 **0.13 s**, max **0.98 s**.
  Early sample; the metric is now recorded on every event, so this
  can be re-measured at any scale.

## 3. Duplicates, missing and out-of-order events

* **Duplicates:** prevented by the signature unique constraint and
  counted in listener stats (`duplicates` in the ingestion
  heartbeat). At the 18:29 UTC heartbeat: creates=14, duplicates=0
  since restart. Duplicates are rejected, never double-stored.
* **Missing events:** PumpPortal's free stream has **no sequence
  numbers**, so per-event gaps are undetectable in principle; total
  silence is caught by the 60 s idle watchdog and the delivery-based
  health rule (F-59 fix). Solana-fallback stubs (5 rows, mint NULL)
  are events whose transaction fetch failed — stored raw, marked
  OBSERVED, never completed by guessing.
* **Out-of-order arrivals:** 0 among the 90 slot-bearing events
  (slot-regression check per source). For the 93% of events from
  PumpPortal the check is **vacuous — there is no slot to order by**;
  absence of out-of-order evidence there is a data gap, stated
  plainly.

## 4. Enrichment coverage (the auditor's ceiling)

| Snapshot table | Baseline 18:19 UTC | Post-restart 18:30 UTC |
|---|---|---|
| Authority | 1,004 mints / 1,250 = **80.3%** | 1,100 / 1,347 = **81.7%** |
| Holders | 16 = **1.28%** | 18 = **1.34%** |
| Liquidity | 16 = **1.28%** | 18 = **1.34%** |
| Bundle observations | 5 = **0.40%** | 5 = **0.37%** |

* Liquidity `locked_pct` / `burned_pct`: **non-NULL in 0 of 16 rows**
  (baseline) — the collector deliberately writes NULL because the
  value would be copied from reconstructed state, not observed
  (F-42). Consequence, unchanged by Phase 3: the auditor's liquidity
  check can never PASS on live data, so no token can reach
  SAFE_FOR_RESEARCH from live free data. That is an honest ceiling,
  not a bug Phase 3 may "fix" by filling in numbers.
* Coverage grows only when the shared-egress RPC budget opens
  (F-51) and only for the newest-300 enrichment window plus open
  positions (F-40 orphaning — deferred to Phase 4, see
  DATA_PROVIDER_AUDIT §4).

## 5. Market observations and reconstructed state

* Baseline: 3,020 observations over 1,160 / 1,250 mints (92.8%),
  DexScreener only. **Open-position freshness at baseline: all 5
  open mints observed ~0.8 min before the scan** — the priority
  polling works; no open position was stale or unobserved.
* Post-restart observations carry `data_class=OBSERVED` and the new
  txn counts (verified live: e.g. h1 5 buys / 1 sell on a fresh
  pair; brand-new pairs legitimately report 0/0).
* Reconstructed state: 7,720 snapshot rows at baseline covering all
  1,250 mints; seed sources — create-payload virtual reserves 86.0%,
  launch constants 13.3%, migration-from-tracked-curve 0.8%. Every
  post-restart snapshot is labelled **RECONSTRUCTED**; snapshots
  whose state has absorbed an observation carry
  `last_observation_at` (26 within the first minutes after restart,
  growing as the poller cycles). A snapshot without it is
  launch-constant state and must not be read as current — the
  provider now exposes `observation_age_seconds()` / `is_stale()`
  so consumers can enforce that.

## 6. Buyer / trade data — measured absence

Full scan of all ~57,000 `feature_snapshots` payloads at baseline:

* `unique_buyers`: present in all payloads, **non-zero in 0** (max 0).
* `buy_sell_imbalance`: **NULL in 100%** of payloads.
* No `volume` key exists in any payload.
* `holder_count`, `fresh_wallet_percentage`, `liquidity_locked_pct`,
  `liquidity_burned_pct`: NULL in 100%.
* Only buy-side signal populated: the creator's own dev buy
  (`dev_buy_pct` non-zero in 63% of payloads).

This is the measured form of the ceiling proven in
DATA_PROVIDER_AUDIT §2: **distinct-buyer data does not exist on any
free feed available here.** The one scalable activity signal —
DexScreener buy/sell *counts* — is now captured on every new
observation; at the 18:30 UTC scan it covered the post-restart
observations only (the `with_txn_counts_pct` metric tracks its
growth from ~0% of 3,020+ rows upward).

Strategy decisions at baseline (context for Phase 4): of 128,305
decisions, only `launch_sniper` has ever emitted BUY (45,703);
`momentum_confirmation` and `hybrid_adaptive` split between WAIT and
REJECT on features this report shows are empty.

## 7. Provider health data quality

* Latest row per provider at baseline: all **ok** — but the row
  *counts* are event-weighted and misleading if read naively
  (DexScreener writes a row per observation: 3,542 rows; outage rows
  outnumber ok rows in the trailing 24 h for every provider because
  of the ~39 h Phase 2 outage window). Phase 3 did not change row
  volume; it changed PumpPortal semantics to delivery-based (F-59):
  post-restart rows read "data flowing: N messages delivered on the
  live connection" (verified at 18:28 UTC with N=16).
* Failed-enrichment monitoring uses the 24 h outage-row counts as a
  labelled proxy in `ingestion_quality()` — per-mint enrichment
  failures are not persisted as rows, and this report does not
  pretend otherwise.

## 8. What "good" looks like from here

The metrics in §1–§7 are now computed by
`ingestion.data_quality.ingestion_quality()` and embedded in
`monitoring/health.py` output (`ingestion` block). Re-running it
after any future phase gives a same-method comparison: the numbers
that should move are `processed_at_pct` and classified-event share
(→ ~100% of new flow immediately), `with_txn_counts_pct` (grows with
every observation cycle), authority coverage (RPC-budget-bound), and
processing-delay p95 (should stay ≪1 s on the queued pipeline).
The numbers that will **not** move without paid data or Phase 4/6
decisions: PumpPortal slot/event-time completeness (provider fact),
holder/liquidity/bundle coverage (budget + F-40), and every
buyer-attribution field (does not exist on free feeds).
