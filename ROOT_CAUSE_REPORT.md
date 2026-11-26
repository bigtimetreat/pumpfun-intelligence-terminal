# ROOT CAUSE REPORT — Pump.fun AI Trading Intelligence Terminal

Phase 1 audit, 2026-11-26. Each mandated question is answered with the root
causes the evidence supports, cited to code (file:line), the live database, or
the logs. Finding numbers (F-nn) refer to `COMPREHENSIVE_AUDIT.md` §9. Nothing
here is inferred beyond what the cited evidence shows; where two explanations
cannot be separated with the available data, that is stated.

---

## Q1. Why does the runner frequently go offline?

There are **three distinct offline stories**, not one.

### 1a. The original 38-hour outage (2026-11-25 02:58 → 2026-11-26 17:03 UTC)
- **Root cause: no supervision existed.** The runner was a `nohup` child of
  `scripts/start.sh` (lines 33-36) with a pid file and nothing else — no
  service manager, no watchdog, no external monitor.
- **The death itself was silent and external.** `logs/runner.log` ends at
  02:58:24 with a routine enrichment line; there is no traceback, no ERROR, no
  shutdown heartbeat — every *clean* stop elsewhere in the log writes both.
  The DB agrees (last heartbeats 02:58:15/02:58:27; last observation 02:58:16;
  next entries 17:03 on Nov 26; measured gap 38 h 04 m). A Python crash is
  refuted by the absence of any exit path in the log; the pattern is
  consistent with the VM being replaced under an unsupervised process. The
  exact external trigger is not recorded anywhere inspectable.
- **Nobody was told.** Alerting lives inside the runner (log line + DB row,
  no external channel — F-45), so the monitor died with the monitored.

### 1b. The current restart loop (2026-11-26, ongoing at audit close)
- **Root cause: the new watchdog is broken.** `scripts/watchdog.sh:9` queries
  `MAX(created_at) FROM component_heartbeats` — a table that does not exist
  (the real table is `system_health`). The query throws, the script's fallback
  prints age `999999`, and since 999999 > 900 it runs
  `systemctl restart pumpfun-terminal.service` on **every** 5-minute tick.
  Evidence: `logs/watchdog.log` restarts at 17:03, 17:08, 17:13, 17:19, 17:24,
  17:29, 17:35 UTC, every one "heartbeat age 999999s"; the live check at audit
  close (17:35 UTC) caught the next restart in the act. The systemd unit
  itself is sound (`Restart=always`, enabled, byte-identical to
  `scripts/systemd/`) — the watchdog negates it.
- **Why the loop is worse than a crash:** every restart re-runs startup
  reprocessing that cannot finish in 5 minutes (Q1c), so the system is
  permanently in its degraded start-up phase: supervise cycles ≈100 s,
  heartbeat gaps 94–108 s against a 15 s cadence (F-20), zero observations
  processed and zero dashboard syncs completed in every 2026-11-26 run.

### 1c. Why restarts never recover to steady state
- **Root cause: startup work is unbounded and non-resumable (F-18).** The
  processed-token and sniper sets are in-memory only, so each start re-queues
  the newest 500 tokens at 25/cycle; each re-queued token carries 21 already-due
  sniper evaluations (7 horizons × 3 variants) with point-in-time features
  rebuilt per (mint, horizon). Against a 1,128-token database that is ≥33 min
  of degraded operation per restart — before any watchdog interference.
- Contributing: heavy supervise sub-steps contain no cooperative yields (the
  round-1 yield fix exists only *between* sub-steps), and SQLite writer
  contention surfaces inside strategy code as `database is locked` tracebacks
  (F-22). Restored positions also lose their exit bookkeeping and the executor
  loses its ledger (F-10, F-35), so even a "successful" restart is not a
  faithful recovery.

**Bottom line:** the runner goes offline because (i) it was unsupervised when
the machine went away, (ii) its new watchdog restarts it every five minutes
by construction, and (iii) its startup cost guarantees it never catches up
between restarts.

---

## Q2. Why does only launch_sniper generate trades?

**Root cause: launch_sniper is the only strategy whose required inputs exist
at the moment it is evaluated.** It decides from the slot-0 whitelist —
authorities (from the create payload itself), dev buy (mapped from the create
payload), creator allocation, and deployer reputation (computed from stored
history). All of that is present within milliseconds of detection, by design.

Every other strategy requires *downstream* data — holder snapshots, liquidity
lock/burn figures, per-trade buyer/seller series, followed-wallet activity —
that the free-data pipeline either produces in homeopathic quantities
(11 holder snapshots across 1,128 tokens) or never produces at all (Q3). The
strategies are evaluated faithfully and log their rejections honestly
(91,279 decision rows); they simply never see a world in which their entry
conditions can be true.

Two amplifier effects:
- **Decision-count illusion (F-63):** the sniper's ~33,000 BUY decisions are
  per-(variant × horizon) evaluations sharing one bankroll and one 5-position
  cap; they collapse to 24 filled orders. The system looks hyperactive in the
  decision log while placing ~4–5 orders a day.
- **The cap jam (historical, fixed):** until the round-3 priority fix, the 5
  stale positions held the cap for hours, blocking even the sniper. That
  specific block is fixed; the structural point stands — one shared cap means
  one stuck cohort silences the only trading strategy.

---

## Q3. Why do the other four strategies produce zero trades?

Each has a distinct, evidence-backed cause. In every case the **risk manager
is not the cause** — it is only consulted after a BUY, and none of the four
has ever emitted one.

### graduation_dip — missing data, then missing code
1. Its first hard gate is locked+burned ≥99%, sourced solely from
   `liquidity_snapshots`. That table has 11 rows and `locked_pct`/`burned_pct`
   are NULL in all 11 (the enrichment collector writes liquidity from
   reconstructed state and deliberately leaves lock/burn unobserved —
   F-42). **2,835 of 2,835 decisions are the single REJECT "liquidity
   security UNKNOWN: locked/burned share unverifiable — no entry."**
2. Behind that gate, three more required features —
   `sell_pressure_stabilising`, `unique_sell_buy_ratio_5m`,
   `largest_bundle_group_size` — are produced by no live code path (F-11).
   Fixing the data alone would move the strategy from REJECT to permanent
   WAIT, not to trading.

### momentum_confirmation — its input series are never built
Its entry needs `unique_buyers_series`, `buy_sell_imbalance_series`, and
`tx_count_series`. Only `volume_series` is ever constructed live; the other
series exist nowhere in `feature_engine.py` or the runner's augmentation
(F-12). The scalar fallbacks are empty at the source: `feature_engine` counts
buyers/buys/sells from `token_events` payloads, but the free feed stores only
CREATE/MIGRATION events, so across 42,317 feature snapshots
`max(unique_buyers) = 0` and `buy_sell_imbalance` is never non-NULL (F-53).
Outcome in the DB: 1,780 WAIT ("unique buyers not increasing yet") + 1,055
REJECT ("volume growing without unique-buyer growth"), 0 BUY — a BUY is
structurally unreachable.

### hybrid_adaptive — both BUY branches are unreachable
- Branch (i) needs reputation ≥70. Reputation is shrunk toward 50 with prior
  weight k=5 (`reputation_engine.py`), capping a perfect 3-launch creator at
  68.75; live, the maximum across 480 creators is 63.1098 and **0 reach 70**
  (F-61).
- Branch (ii) needs confirmation: `unique_buyers` ≥40 and
  `buy_sell_imbalance` >0 — the same empty buyer data as momentum (max 0;
  always NULL).
Outcome: 2,417 WAIT "mixed signals", 191 WAIT "no deployer intelligence",
227 REJECT, 0 BUY.

### wallet_following — inert by runner construction
The runner hard-codes `"wallet_stats": {}` (`paper_trader.py:832`) and its
activity lookup only recognises BUY/SELL/TRADE events, which the free feed
never stores (F-53); no code anywhere computes a wallet's profit factor,
drawdown, or unsellable rate. **3,416 of 3,416 decisions are WAIT "no
followed-wallet activity for this mint."** The strategy's logic is unit-tested
against synthetic fixtures; in live operation it is a placeholder that
evaluates an empty world every 300 s. (Also `KNOWN_ISSUES.md` #6.)

---

## Q4. Why are the recorded sniper trades losing?

Live record at audit: **19 closed, 0 wins, −0.117652 SOL** (24 trades total).
The loss decomposes into four stacked causes:

1. **The entries carry almost no protective information — by design.** The
   sniper buys within 200 ms–3 s of creation using only slot-0 facts. The
   framework research behind the build already established that at those
   horizons holder structure, bundle share, and real demand do not yet exist
   to be filtered on; the live record is what that design predicts. Exit
   composition confirms it: most closes are the 3 h time-exit at −1.1% to
   −4.6% (the position never went anywhere), and the rest are stop-losses,
   including gap-throughs of −70.4% and −31.4% where the −25% stop could not
   execute at its level because exits reprice at landing.
2. **Costs are large relative to the position size.** Positions are ~0.047 SOL
   (F-16). A round trip pays the 1.25% curve fee twice (≈2.5% of size) plus
   simulated network costs of 0.001505 SOL per attempt — ≈3.2% of a 0.047 SOL
   position per side, ≈6.4% round trip. A trade must rise ~9% before it breaks
   even; the recorded positions' *best* observed marks were ~−1.1% (Q6). Even
   a flat market produces the observed −2.5% to −4.6% time-exit losses once
   fees, impact, and network costs are applied.
3. **The exits that could cut losers early are disconnected or degraded.**
   Signal exits (dev/insider selling, liquidity deterioration) are never
   fed — the runner passes `signals={}` always (F-09). Exit triggers evaluate
   on mark/spot, ignoring exit cost (F-33). For most of the system's life the
   observation-starvation bug (fixed in round 3) meant positions weren't even
   *seen* after entry, so only the time exit could fire.
4. **The measurement itself is suspect (Q6).** Entries and exits repeat
   identical launch-constant prices across unrelated tokens, so part of the
   "loss" may be the reconstruction method repricing every token as if it were
   still at launch state. The honest statement is: **the strategy has no
   demonstrated edge, and the current data cannot distinguish "bad entries"
   from "bad measurement"** — both are present to some degree.

What is *not* supported by evidence: that a different exit rule would have
made these trades profitable. With peaks at ~−1.1% vs entry, no exit rule
harvests a profit that never existed on the recorded paths (see Q6 for the
caveat about path granularity).

---

## Q5. Is the market data accurate and sufficiently fresh?

**Freshness — no, on three levels:**
- **Feed level:** zero provider successes since 2026-11-25 02:58 UTC. Every
  2026-11-26 provider-health row (180) is an outage; errors are
  proxy-shaped TLS failures (`SSL: WRONG_VERSION_NUMBER`, handshake timeouts),
  pointing at this VM's egress path rather than at three providers failing
  independently (F-52). The newest market observation in the DB is from
  2026-11-25 02:58:16 — at audit close the "live" system had seen no market
  data for ~38.5 hours, and the dashboard's open positions are priced from
  state exports of the same vintage (F-31).
- **Pipeline level:** when the feed did flow, enrichment converged slowly and
  partially under shared-egress 429s (F-51): 879/1,128 mints have authority
  snapshots, but only 11 have holder or liquidity snapshots and 4 have bundle
  measurements; slot is known for 8.4% of tokens. 242 of the oldest tokens
  fell out of the enrichment window before being measured and can never
  re-enter it (F-40).
- **Decision level:** audits are one-shot at first processing (F-50), so the
  verdict a strategy sees is usually the *least* informed one; re-audits only
  happen if enrichment later touches that mint.

**Accuracy — mixed, with one hard violation:**
- *Accurate by construction:* curve constants and fee math (verified against
  the known launch state); authority revocation (measured on-chain, stored
  with method strings); dev-buy from create payloads; bundle concentration
  when transactions are actually fetched (balance-delta method, Jito never
  assumed).
- *Approximate by necessity:* all post-creation price levels are
  reconstructions from DexScreener USD ratios (F-54) — relative moves are
  tracked, absolute SOL levels are not observed.
- *Wrong in one place:* the bundle layer records concentration **0.0** when
  zero transactions were fetched, and the auditor turns that into a PASS —
  missing data presented as a measured all-clear (F-06). Five PASS rows exist
  on exactly that basis.
- *Misleading in another:* PumpPortal's `last_success_at` records
  connect-time, not last delivery (F-59), so health displays understated its
  real contribution by ~94 minutes on the day it died.

---

## Q6. Do paper fills reflect executable market conditions?

**The engine does; the live configuration largely does not.**

What is genuinely executable-grade:
- Fills execute the full constant-product swap against the landing state
  (average price, own impact included), with the verified fee convention
  (fee on input for buys, on output for sells) and post-fill state pushed
  back so later orders price against the curve as the system's own fills
  left it.
- Realised PnL is computed from net liquidation proceeds at the exit fill,
  not from marks; unsellable positions (proceeds ≤ dust) fail honestly, stay
  open, and are headline-valued at 0.
- The fill engine's landing-time repricing is real and test-proven (a 10 SOL
  intervening buy in tests cuts tokens received by >25%).

Why live fills nevertheless do not reflect executable conditions:
1. **Landing repricing is inert live (F-32).** The live state provider has no
   intervening-trades stream and ignores `at_time`; decision and landing
   states are fetched inside one synchronous call, so the 900 ms landing
   delay reprices against an unchanged state. In a real 900 ms window on a
   fresh launch, the curve typically moves violently; the simulation assumes
   it doesn't.
2. **Landing failures are switched off (F-19).** The simulated failure rate
   is 0.0 and never set by the runner, so every order "lands" — no failed
   transactions, no priority-fee auctions lost, no stale-blockhash rejections.
3. **The state being filled against is a reconstruction (F-54, F-62).**
   Entries repeat the identical launch price (2.835689734311077e-08) across
   ≥6 unrelated tokens and exits repeat 2.7652405674742335e-08 across ≥5 —
   positions are priced from generic launch-constant states, not from each
   token's actual curve. The backtest sample makes the same point from the
   other side: for **0 of 189** multi-snapshot mints did the maximum recorded
   spot ever exceed the first recorded spot (`KNOWN_ISSUES.md` #20) — the
   recorded series are mostly constant republishes. A fill model fed on
   constant states produces constant-price fills.
4. **Exit triggers ignore execution cost (F-33)** — stops and take-profits
   fire on spot marks, then execute at landing prices that can gap far
   through the trigger (observed: −70.4% realised on a −25% stop).

**Verdict:** the fill *machinery* is an honest simulator; the *inputs* it is
fed live (static reconstructed states, no intervening flow, no failure model)
mean the recorded fills — and therefore the recorded PnL, in both directions —
should be read as a lower bound on realism, not as executable truth. This is
also why Q4's losses cannot be cleanly attributed to strategy quality alone.

---

## Summary table

| Question | Primary root cause(s) |
|---|---|
| Runner offline | Unsupervised nohup death (external, silent); **now** a watchdog querying a non-existent table restarts it every ~5 min (F-01); startup reprocessing ≥33 min makes recovery impossible between restarts (F-18) |
| Only sniper trades | It is the only strategy whose inputs exist at decision time (slot-0 facts); all others need downstream data the free pipeline barely or never produces |
| Four strategies at zero | Dip: liquidity lock/burn never observed (NULL in 11/11 rows) + 3 features never built. Momentum: its 3 input series are never built; buyer scalars are empty because stored events are creates/migrations only. Hybrid: reputation ≥70 unreachable under shrinkage; confirmation needs the same empty buyer data. Wallet: runner hard-codes empty wallet stats; no per-trade stream exists on free data |
| Sniper loses | Information-free entries by design; ~9% round-trip cost hurdle on ~0.047 SOL positions; signal exits disconnected; measurement partly artefactual |
| Data accuracy/freshness | No data at all since 2026-11-25 02:58 (proxy-shaped provider failures); enrichment coverage 879/11/11/4 snapshots per 1,128 tokens; one hard accuracy violation (zero-evidence bundle PASS, F-06) |
| Fill realism | Engine honest, inputs not: landing repricing inert live, failure model off, fills priced from launch-constant reconstructed states |
