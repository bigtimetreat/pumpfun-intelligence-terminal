# REAL-TIME SOLANA DATA PROVIDERS — COMPARISON AND RECOMMENDATION

**Phase 2 deliverable (data-pipeline programme, 2026-11-26).**
Paper trading only. Nothing was purchased, no account was created or
changed. Prices/limits below are from official provider pages checked
2026-11-26 unless marked otherwise; claims we could not verify
against a primary source are marked **unverified**.

## 1. What we actually need

Three data flows, in the Phase 3 priority order:

1. **New-token detection** — pump.fun creates, as they happen.
2. **Bonding-curve state for tracked mints** — the reserves after
   every buy/sell on (a) open-position mints (exit pricing) and
   (b) fresh launches (sniper decision state). This is the flow the
   90-second DexScreener poll was failing to deliver.
3. **Migrations** — curve → PumpSwap transitions.

A per-trade *event stream* (who bought/sold, how much) would
additionally feed momentum/unique-buyer features, but those features
are not required to fix the delay, and no free source provides them
attributed (see §3).

## 2. Comparison

| | Yellowstone Geyser gRPC (managed) | Helius WebSockets | QuickNode WebSockets | PumpPortal real-time | Standard Solana WebSocket (public RPC) |
|---|---|---|---|---|---|
| **Endpoint / transport** | gRPC stream from a validator plugin (LaserStream, Triton, Chainstack, QuickNode add-ons) | `wss://mainnet.helius-rpc.com` (LaserStream WSS), key in URL | `wss://…quiknode.pro`, token in URL | `wss://pumpportal.fun/api/data` | `wss://api.mainnet-beta.solana.com` |
| **Creates** | Yes — transaction/account filters on the pump program | Yes — `logsSubscribe` / `transactionSubscribe` (extension = paid tiers) | Yes — `logsSubscribe` (standard methods) | **Yes — `subscribeNewToken`, free** (already our primary) | Yes — `logsSubscribe` mentions (already our fallback; needs `getTransaction` to attribute a create) |
| **Trades / curve updates** | Yes — account stream on bonding-curve accounts or parsed transaction stream, at `processed` commitment, shred-adjacent latency | Yes — standard `accountSubscribe` / `logsSubscribe` on any plan incl. free; enhanced `transactionSubscribe` from Developer ($49) | Yes — standard `accountSubscribe` / `logsSubscribe` | **Trades only via `subscribeTokenTrade` — metered + key-gated (below)** | **Yes — `accountSubscribe` on bonding-curve accounts: the account *is* the curve state, pushed on every trade** |
| **Latency (chain → client)** | Lowest available: sub-slot to ~1 slot (provider claims; **unverified** by us) | ~1–few s typical for standard WS (metered by bandwidth) | ~1–few s typical | Creates: measured here — median 2.6 s event→stored incl. proxy + processing | Measured post-fix in DATA_PIPELINE_ROOT_CAUSE.md §6 — expect ~1–a few s through our proxy |
| **Reliability / recovery** | Replay windows (Helius up to 48 h on paid gRPC), enterprise SLAs | Reconnect is client-side; no replay on standard WS; paid gRPC has replay | Reconnect client-side; Streams product offers managed replay (paid) | Client-side reconnect; one-connection rule (a second connection risks an hourly ban); our code re-probes every 120 s in fallback mode | Client-side reconnect + resubscribe; gaps backfilled by re-reading the account (state is a snapshot — a missed notification is healed by the next one, and by `getAccountInfo` on resubscribe if implemented); endpoint is best-effort, no SLA, "not intended for production" per Solana docs |
| **Pricing (checked 2026-11-26)** | **Paid only.** Cheapest entry ≈ $49/mo (Chainstack Growth + Yellowstone add-on; NoLimitNodes Pro incl. 2 streams); Helius mainnet gRPC from **$499/mo** (Business); QuickNode gRPC from Scale $499/mo or paid add-on; Triton pay-as-you-go with a $125 prepaid deposit | **Free plan exists:** $0, 1M credits/mo, 10 RPC req/s, standard LaserStream WSS included; WS data metered 2 credits / 0.1 MB (~20/MB) against the credit pool. Developer $49/mo adds extensions. **We hold no Helius account** (a November signup silently failed; the account does not exist) | **No ongoing free plan:** 1-month trial (10M credits, 15 RPS, no card), then Build $49/mo (80M credits, 50 RPS). **We hold no QuickNode account** | Creates + migrations **free, no key**. Trade streams: since 2026-05-01, **API key required, linked wallet must hold ≥ 0.02 SOL, metered 0.01 SOL per 10,000 trades streamed** (official fees page, fetched 2026-11-26) | **Free, no key, no account.** Documented public limits per IP: 100 req/10 s total, 40/10 s per method, 40 concurrent connections, 100 MB/30 s (solana.com cluster docs) |
| **Limits that bind us** | Cost | Account does not exist; free credit pool vs always-on firehose (a broad `logsSubscribe` would burn the 1M credits quickly at ~20 credits/MB — **estimate, unverified**) | Trial expires; then paid | Trade streams need a **funded wallet** — excluded by paper-only/$0 rules regardless of the small metered cost | Shared-IP rate limits (our egress IP is shared; F-51) and best-effort availability; subscription count per connection is not officially capped in the docs — we self-cap at 150 |
| **Fit for our constraints ($0, no new accounts, paper-only)** | ❌ proposal only | ⚠️ best *future* primary — requires the owner to create the free account | ❌ trial/paid | ✅ creates/migrations (already in use); ❌ trades (excluded) | ✅ **implementable today on existing access** |

## 3. Recommendation

**Primary (implemented in this programme): standard Solana
WebSocket subscriptions on the public RPC endpoint we already use** —
`accountSubscribe` on bonding-curve accounts — **combined with the
PumpPortal free streams we already run** for creates and migrations.

* PumpPortal (existing connection, unchanged role): creates +
  migrations, free, push-based. It also hands us each new mint's
  `bondingCurveKey` in 90% of create payloads.
* Solana public RPC websocket (new `ingestion/curve_stream.py`):
  `accountSubscribe` per tracked bonding-curve account. Every trade
  rewrites that account; the notification carries the full account,
  which decodes to the exact curve reserves. Open positions first,
  then newest launches, capped at 150 subscriptions.
* DexScreener poller: demoted to fallback/reconciliation (graduated
  tokens, mints without a known curve key, market-cap/volume
  enrichment, and automatic cover if the stream goes stale).
* Shyft free HTTP (existing): unchanged — enrichment/backfill RPC.

**Backup:** the same `accountSubscribe` design ports unchanged to a
Helius free-plan websocket the day the owner creates that account
(standard methods are included free; the endpoint is a URL swap in
`config/providers.yaml`). That is the recommended reliability
upgrade — public RPC is best-effort and shared-IP — but it is an
**owner decision**, not something this phase may do: the November
signup failed silently and the phase rules forbid creating/changing
accounts. QuickNode's trial is not a durable backup (expires in a
month).

**Proposals requiring spend (owner decision, NOT implemented):**

| Proposal | Price | What it buys |
|---|---|---|
| PumpPortal trade streams | 0.01 SOL / 10k trades + a wallet funded ≥ 0.02 SOL | Attributed per-trade events for subscribed mints (momentum/buyer features). Requires creating and funding a PumpPortal wallet — a wallet, however small, in a paper-only system. |
| Helius Business (LaserStream gRPC) | $499/mo | Yellowstone-grade streaming, replay, SLA-class reliability. |
| Chainstack Growth + Yellowstone add-on | ≈ $98/mo ($49 + $49) | Cheapest managed gRPC entry (2 streams). |
| QuickNode Build / Scale | $49/mo / $499/mo | Private-endpoint WS reliability; gRPC at Scale. |
| Helius Developer | $49/mo | Enhanced WS (`transactionSubscribe`), 50 RPS — only useful once a Helius account exists at all. |

## 4. How the chosen feed eliminates the 90-second delay

Before: a token's price could only move in our state when the
DexScreener poller reached its mint — a 60 s sleep plus a ~14 s
sequential fetch, 30 mints at a time (measured median gap 74 s for
open positions; see DATA_PIPELINE_ROOT_CAUSE.md).

After: the subscription is **per bonding-curve account**, and the
account changes on *every trade*. The sequence is: trade lands →
RPC node pushes `accountNotification` (processed commitment) → we
decode 49 bytes of reserves → the state provider's state for that
mint *is* the on-chain curve, not a reconstruction → exit management
evaluates immediately on the same event-loop turn. There is no
polling interval anywhere in this path; the residual latency is
node processing + websocket delivery through the egress proxy,
expected at ~1–a few seconds and measured after deployment in
DATA_PIPELINE_ROOT_CAUSE.md §6. Missed notifications self-heal
because the data is state, not an event log: the next trade's
notification carries the full current reserves, and the DexScreener
poller remains as a slow safety net underneath.

What it does **not** do: it is not shred-level or first-block
infrastructure. It does not make the 200–3,000 ms sniper horizons
real (the decision pipeline still evaluates from stored features on
the supervise loop), and it does not provide attributed per-trade
data (buyer/seller identity, unique buyers) — that remains gated
behind the paid options in §3.

## 5. ChatGPT cross-check (owner's standing rule — reported alongside, not instead of, our research)

Source: owner's ChatGPT thread on this provider question
(chatgpt.com/c/6b08b371-bee4-83ea-8ac1-530e9ca18342), relayed to this
programme 2026-11-26.

**Where ChatGPT agrees with our findings (verified independently):**

* PumpPortal trade streams are metered, not free: 0.01 SOL per
  10,000 messages + a linked wallet funded ≥ 0.02 SOL; only
  `subscribeNewToken` / `subscribeMigration` are free. **We verified
  this on PumpPortal's official fees page directly** — ChatGPT is
  correct, and under the programme constraints those subscriptions
  are excluded.
* The free real-time path is a **standard Solana websocket** feed;
  realistic expectation is events in **~1 to a few seconds** — it
  eliminates the 90 s polling delay but is *not* first-block
  infrastructure. We adopt this calibration verbatim for our AFTER
  claims.
* Yellowstone gRPC via managed providers is paid-only ($49/mo class
  at the very bottom via add-ons; $499/mo class at Helius/QuickNode).
  Our pricing checks agree.
* Helius free plan: 1M credits/mo, standard websocket subscriptions
  included, enhanced `transactionSubscribe` not included. Agrees
  with Helius's published plan table (their "5 WSS connections"
  figure is ChatGPT's; the official table we checked does not state
  a connection count — **that detail is unverified**).

**Where we differ, and why:**

* ChatGPT's recommended *mechanism* on the standard websocket is
  `logsSubscribe` (mentions = pump program, `processed`) with local
  decoding of `TradeEvent` logs — noting, correctly, that the
  TradeEvent payload carries virtual/real reserves so state can be
  updated without an RPC call per trade. We implemented
  **`accountSubscribe` on the bonding-curve accounts instead**, for
  three measured reasons: (1) the public endpoint is shared-IP
  rate-limited and our egress is proxied — the `logsSubscribe`
  firehose delivers *every* pump.fun transaction network-wide
  (bandwidth + parse load for ~100% irrelevant events, against the
  documented 100 MB/30 s/IP public budget), while `accountSubscribe`
  delivers only our ≤150 tracked accounts; (2) account data is
  self-healing state (a dropped notification is corrected by the
  next), whereas a dropped log notification is a lost trade —
  ChatGPT's own design needs the RPC backfill machinery ours does
  not; (3) the decode is 49 bytes with two independent invariants we
  verified against live chain data before deploying. The
  TradeEvent/log path remains the right design **if attributed
  per-trade data is ever funded** (it is the only free-shaped route
  to buyer/seller attribution), and the existing fallback already
  runs `logsSubscribe` for creates.
* ChatGPT's pick of **Helius free as primary, Chainstack free as
  backup** is sound on the merits but **not implementable under this
  phase's constraints**: we hold neither account (the November
  Helius signup silently failed; the account does not exist), and
  creating accounts is outside the phase rules. Both are carried as
  owner-decision proposals (§3); the implemented design is
  endpoint-portable to Helius free with a config change.

**Internal inconsistency in the cross-check (flagged per
instructions):** ChatGPT's opening summary named PumpPortal as
primary; its own detailed sections 3 and 5 reversed to
Helius-primary once the trade-stream metering was accounted for. We
weighted the detailed sections, which match the verified fees page.

## 6. Sources

* PumpPortal fees (official, fetched 2026-11-26):
  https://www.pumpportal.fun/fees/ — trade-stream metering + API-key
  requirement effective 2026-05-01; creates/migrations free.
* PumpPortal data API / FAQ (official; via DATA_PROVIDER_AUDIT.md
  §1.1): one-connection rule, subscription limits, hourly bans.
* Helius plans (official): https://www.helius.dev/docs/billing/plans
  — Free $0 / 1M credits / standard WSS included; LaserStream gRPC
  mainnet from Business $499/mo; WS metered 2 credits/0.1 MB.
* QuickNode pricing (official): https://www.quicknode.com/pricing —
  1-month free trial (10M credits, 15 RPS, no card); Build $49/mo;
  Solana gRPC from Scale $499/mo or as an add-on.
* Solana cluster / public-RPC limits (official):
  https://solana.com/developers/docs/references/clusters —
  100 req/10 s/IP, 40/10 s per method, 40 concurrent connections,
  100 MB/30 s; "public endpoints are not intended for production".
* Managed Yellowstone pricing round-ups (secondary, checked
  2026-11-26): nolimitnodes.com Helius-alternatives comparison
  (Chainstack gRPC add-on $49 on $49 Growth; NoLimitNodes $49 Pro
  incl. 2 streams; Helius gRPC from $499) — figures marked
  **secondary-source**; confirm on vendor pages before any purchase.
* ChatGPT cross-check: chatgpt.com/c/6b08b371-bee4-83ea-8ac1-530e9ca18342
  (see §5 for agreements, disagreements, and its internal
  inconsistency).
