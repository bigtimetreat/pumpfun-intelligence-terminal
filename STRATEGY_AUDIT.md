# STRATEGY AUDIT — Pump.fun Intelligence Terminal, Phase 4

**Date:** 2026-11-26. **Scope:** the strategy evaluation/decision layer —
all five strategies, their consumed features, entry/exit conditions as
coded, thresholds, runner integration, decision records, per-strategy
configuration and reporting. **Paper-only; no live trading paths exist or
were added.** Execution/fill/exit mechanics are Phase 7 scope;
deployer-profile internals are Phase 6 scope; both are cross-referenced,
not rebuilt.

**Method:** every strategy file read in full; runner integration
(`runner/paper_trader.py`), feature engine (`scoring/feature_engine.py`),
reputation engine, deployer analyzer, configs and the status endpoint
read; every Phase 1 finding re-verified against *current* code and the
*live* database (Phases 2–3 changed ingestion in between); test suite run
before (217 passed) and after (230 passed); one coordinated runner
restart; post-restart decision flow verified in the live DB.

**Threshold rule applied throughout:** a parameter value is a *bug* only
if it is unreachable **by construction** (a formula cap below the
threshold). Reachability that is merely rare or data-dependent is left
unchanged and presented as evidence for the owner. **No threshold value
was changed in this phase** — see §7 for the proof that both suspect
reputation thresholds are reachable by construction.

---

## 1. Summary — status before → after

| Strategy | Before Phase 4 | After Phase 4 |
|---|---|---|
| launch_sniper | EVALUATING — the only trader (104 position rows, all paper) | EVALUATING — unchanged path, plus one dead safety check revived (F-14 fix) |
| graduation_dip | 3,492 REJECTs, 99.7% a single "liquidity UNKNOWN" reason; 0 BUY | **DATA SOURCE UNAVAILABLE** — reports its two missing inputs instead of per-token REJECT churn |
| momentum_confirmation | 2,191 WAIT + 1,301 REJECT against buyer data that is always empty; 0 BUY | **DATA SOURCE UNAVAILABLE** — reports the missing unique-buyer series |
| hybrid_adaptive | EVALUATING (WAIT/REJECT churn); both BUY branches unreachable in practice | EVALUATING — unchanged; confirmation-branch degradation documented (§5) |
| wallet_following | 3,863 WAITs, 100% "no followed-wallet activity for this mint"; 0 BUY | **DATA SOURCE UNAVAILABLE** — reports the missing trade stream and the missing wallet-stats producer |

Cross-cutting results:

- **F-14 fixed (confirmed bug):** the sniper's suspicious-creator REJECT
  compared against a classification string the classifier never emits —
  dead safety code since the build. Fixed and regression-tested.
- **F-11 / F-12 integration fixes (partial, honest):**
  `largest_bundle_group_size` is now exposed by the feature engine;
  DexScreener transaction-count series (Phase 3 data) are now surfaced
  as `tx_count_series` / `buy_sell_imbalance_series`. The remaining
  missing features are unbuildable from stored data — documented per
  strategy, not invented.
- **F-17 fixed:** `/api/strategies/status` no longer hard-codes
  `not_started`; it serves computed per-strategy status (availability +
  real decision counts). `config/strategies.yaml` static snapshot
  corrected to match.
- **F-13 examined, not in any strategy path:** the probability
  placeholder is called only by tests; no strategy and not the runner
  import it. The latent hazard is documented in §8, not "fixed" here,
  because it is outside the strategy layer and nothing consumes it.
- **F-63 confirmed (design conflict, deferred to Phase 7):** the three
  sniper variants share one `strategy_id`, one bankroll ledger and one
  5-position cap — they are not the independent portfolios
  `config/strategies.yaml` describes. Restructuring executor position
  keys is execution-layer work.

---

## 2. Common structure (all five strategies)

- **Interface:** `strategies/base_strategy.py` — `evaluate(ctx, session)`
  returns BUY / WAIT / REJECT / EXIT / HOLD and persists *every* decision
  (REJECT/WAIT included) to `strategy_decisions`. Point-in-time guard:
  `FeatureView` hides features whose availability timestamp is after the
  decision time.
- **Cooldowns / position limits:** *no strategy contains its own.* They
  live in the runner and risk layer: 60 s per-(strategy, mint) evaluation
  throttle for observation-driven strategies; 300 s wallet-following
  sweep; risk limits from `config/risk_limits.yaml` (bankroll 10 SOL per
  strategy, max position 0.5 SOL, max 5 concurrent positions per
  strategy, max total exposure 2.5 SOL, daily simulated loss cap 1.0 SOL,
  −30% emergency account halt). The risk manager is consulted only after
  a BUY (`runner/paper_trader.py::_route_buy`); it is the cause of none
  of the zero-trade results.
- **Exit conditions:** no strategy except wallet_following contains exit
  logic (a mirror-EXIT on a followed wallet's SELL — unreachable live,
  §6). Position exits are owned by `risk/exit_manager.py` via the runner
  (stop-loss −25%, sell 50% at 2×, 40% trailing after 2×, 3 h time exit,
  signal exits) — Phase 7 scope; Phase 1 findings F-07/F-08/F-09/F-15/F-33
  about that layer stand as Phase 7 inputs and were not touched here.
- **Evaluation triggers:**
  - launch_sniper — per token, 7 horizons (200–3000 ms from create time)
    × 3 variants, driven by `_process_sniper_due` each supervise cycle.
  - graduation_dip / momentum_confirmation / hybrid_adaptive — on each
    new market observation for the mint (60 s throttle per
    (strategy, mint)), plus one forced evaluation at migration.
  - wallet_following — every 300 s over tokens detected in the last hour
    (≤50 newest) plus open-position mints.
- **Configuration:** thresholds are constants in each strategy module;
  `config/strategies.yaml` documents the same values and carries the
  per-strategy identity (id, name, experimental flag). Phase 4 added the
  per-strategy *reporting* layer (`strategies/status.py`,
  `strategies/availability.py`) and corrected the yaml status snapshot.
  Moving the numeric constants themselves into yaml was **not** done:
  it is a refactor of five live modules with no behavioural benefit this
  phase, and the spec for this phase is bug fixes, not restructuring.

---

## 3. launch_sniper (Strategy A)

### Required vs available data

| Required input (whitelist, `launch_sniper.py:20-28`) | Source | Available? |
|---|---|---|
| mint/freeze authority | create payload → authority snapshots | Yes |
| dev_buy_pct / dev_buy_sol | create payload `initialBuy`/`solAmount` (feature_engine) | Yes |
| creator_initial_allocation | bundle observation | Sparse (5 bundle rows) — absence is handled (check skipped when None) |
| deployer_reputation_score, creator_sample_size, creator_classification | deployer analyzer / metrics | Yes |
| is_mayhem_mode | create payload via runner | Yes |

Forbidden inputs (holder/volume/buyer features) are excluded by an
explicit whitelist; the strategy physically never reads them
(test-proven in `tests/test_strategies.py`).

### Entry conditions as coded (`launch_sniper.py:56-92`)

REJECT on mayhem mode; REJECT if either authority is present and not
revoked; REJECT on suspicious creator classification (see F-14 below);
REJECT if dev buy % or creator initial allocation exceeds the variant
max; if reputation is missing or sample size is 0 → REJECT (strict) or
WAIT (balanced/dev_buy_zero); REJECT if reputation < variant minimum;
else BUY. Variants: `balanced` (dev ≤10%, rep ≥40, unknown allowed),
`strict` (dev ≤5%, rep ≥60, unknown rejected), `dev_buy_zero` (dev = 0%,
rep ≥0, unknown allowed). No strategy-level exit logic.

### Confirmed bug — F-14 (FIXED)

- **Evidence:** `intelligence/deployer_analyzer.py::classify_creator`
  (lines 105-125) returns exactly: `insufficient-info`, `new`,
  `repeatedly-suspicious`, `high-frequency`, `established-favourable`,
  `established-poor`. `launch_sniper.py` tested
  `classification == "suspicious"` — a value that can never occur. The
  suspicious-creator REJECT was dead code; creators the classifier flags
  as repeatedly suspicious passed this check silently (they could still
  be rejected on reputation, but the dedicated safety gate never fired).
- **Fix:** `strategies/launch_sniper.py:69-74` — comparison changed to
  `"repeatedly-suspicious"`, with a comment recording why. This makes
  the sniper *stricter* (a previously dead REJECT now fires), never
  looser.
- **Tests:** `test_sniper_rejects_repeatedly_suspicious_creator` (REJECT
  fires) and `test_sniper_old_dead_value_no_longer_compared` (the
  never-emitted string no longer triggers anything) in
  `tests/test_phase4_strategies.py`.

### Threshold examination — strict variant reputation ≥ 60

Reputation is shrunk toward 50 with prior weight k=5
(`intelligence/reputation_engine.py:33,40-41`):
`score = (n·raw + 250)/(n + 5)`, raw ≤ 100. Caps: n=1 → 58.33, n=2 →
64.29, n=3 → 68.75, n=4 → 72.22. So ≥60 is **reachable by construction**
(any creator with ≥2 perfect launches, or e.g. raw 80 with n≥3), and it
is empirically populated: live `deployer_metrics` max = 63.11, with
8 metric rows ≥ 60 (Phase 1 found 1 of 480 distinct creators). The
Phase 1 framing "effectively impossible" is correct as *rarity*, not as
construction. **Disposition: NOT changed.** Owner proposal, with
evidence: strict has produced 0 BUYs because it additionally requires
sample ≥ 1 *and* dev buy ≤ 5% *and* a ≥60 creator to coincide at a
sub-3 s horizon; if the owner wants the strict variant to function as a
live lane rather than a near-null control, the honest options are
lowering its minimum toward the observed distribution (e.g. 55) or
accepting it as a deliberate null control. No value is recommended as a
"fix" — the current value is a legitimate experimental choice.

### Risk-manager conflict — F-63 (confirmed, deferred to Phase 7)

The three variants share `strategy_id = "launch_sniper"`, hence one
executor bankroll ledger (`executor.balance("launch_sniper")`), one
position key space `(strategy, mint)`, and one 5-concurrent-position cap
(`runner/paper_trader.py::_route_buy`). Decision counts therefore
overstate activity by ~21 evaluations per token (54,569 BUY decisions
all-time vs 104 filled position rows). This is a real conflict with the
"five independent strategies / identical capital for fair comparison"
design in `config/strategies.yaml` — but the fix (variant-level position
keys and ledgers) is executor surgery, Phase 7 scope. Documented here as
the strategy-layer finding; not patched from this side.

### Decision profile (live DB, 2026-11-26 ~18:40 UTC)

All-time: 54,569 BUY / 80,823 REJECT / 4,895 WAIT; 104 paper position
rows (the only strategy with any). Post-Phase-4 restart (18:45 UTC):
490 BUY / 1,148 REJECT / 42 WAIT in the first minutes — the live path is
unbroken. Recorded trading quality (19 closed, 0 wins, −0.1177 SOL at
Phase 1; the position count has since grown) is a Phase 5/7 question
(entry quality vs fill realism), not a strategy-logic defect found here.

### Status after Phase 4: **EVALUATING**

---

## 4. graduation_dip (Strategy B)

### Required vs available data

| Required input | Source | Available? |
|---|---|---|
| liquidity_locked_pct / liquidity_burned_pct | `liquidity_snapshots.locked_pct/burned_pct` | **Never observed: 20 snapshot rows, 0 with either field non-NULL** |
| pool_age_minutes | migration event time (runner) / liquidity snapshot | Yes |
| developer_holdings_pct, top10_concentration_pct | holder snapshots | Sparse (11 rows at Phase 1) |
| largest_bundle_group_size | bundle observation | Name never produced before Phase 4 (see fix); only 5 bundle rows exist |
| insider_concentration_pct | bundle fraction → runner converts to pct | Sparse |
| high_10m_price, current_price | market observations (runner augmentation) | Yes |
| unique_sell_buy_ratio_5m | per-trade data | **Does not exist** (no trade stream) |
| sell_pressure_stabilising | per-trade data | **Does not exist** |

### Entry conditions as coded (`graduation_dip.py`)

REJECT if audit classification is REJECTED/HIGH_RISK; REJECT if
locked+burned is unknown (both None) or < 99%; WAIT if pool age unknown
or < 10 min; REJECT on dev ≥ 5%, top-10 ≥ 25%, largest bundle group ≥ 5,
insider ≥ 15%; WAIT without a 10-min high/current price; REJECT if the
decline from the high is > 35% (not a dip); WAIT if dip < 10%; WAIT if
the 5-min unique sell/buy ratio > 1.5; WAIT without stabilising sell
pressure; else BUY. No strategy-level exit logic.

### Why zero trades — two stacked causes (both confirmed in current code/data)

1. **The first gate can never pass.** Lock/burn is sourced solely from
   `liquidity_snapshots`, whose locked/burned fields are NULL in 20/20
   rows (the enrichment collector writes liquidity from reconstructed
   state and deliberately leaves lock/burn unobserved). Result: 3,483 of
   3,492 all-time decisions (99.7%) are the single REJECT "liquidity
   security UNKNOWN: locked/burned share unverifiable — no entry".
2. **Behind that gate, three required features were produced by no live
   code (F-11):** `sell_pressure_stabilising` and
   `unique_sell_buy_ratio_5m` exist only in this file and hand-seeded
   tests — and both require per-trade data that does not exist on the
   free feeds (Phase 3 verdict). `largest_bundle_group_size` was a pure
   name mismatch: the bundle detector computes the value under
   `bundle_wallet_count` and the feature engine never aliased it.

### Fixes applied

- **Integration fix (F-11, the buildable third):**
  `scoring/feature_engine.py` now exposes `largest_bundle_group_size`
  from the bundle observation. Semantics verified in
  `intelligence/bundle_detector.py:38-66`: the detector observes exactly
  one grouping per mint (stored events in the creation + adjacent-slot
  window), so its non-creator wallet count *is* the size of the largest
  observed group. Test:
  `test_feature_engine_exposes_largest_bundle_group_size`.
- **DATA SOURCE UNAVAILABLE reporting:** the strategy now short-circuits
  to a DSU decision (WAIT, no action taken) naming both missing inputs,
  driven by live probes (`strategies/availability.py`). The per-token
  safety logic is unchanged and resumes automatically if lock/burn is
  ever observed *and* a trade stream exists. Tests:
  `test_graduation_dip_reports_data_unavailable`,
  `test_graduation_dip_unchanged_without_availability_info` (seeded BUY
  path intact).
- **Not "fixed" — unbuildable:** `unique_sell_buy_ratio_5m` and
  `sell_pressure_stabilising`. Both need per-trade sell/buy data with
  wallet identity. No stored source exists and none can be derived from
  DexScreener aggregates (counts are not unique wallets; a trailing-1 h
  window cannot yield a 5-minute ratio). Inventing them would violate
  the no-fabricated-data rule. They are the second DSU input.

### Threshold examination

`MIN_LOCKED_OR_BURNED_PCT = 99` is not unreachable by construction — it
is *unverifiable*: the measurement has never existed. That is a data
availability failure, handled by DSU, not a threshold change. All other
constants (dev 5%, top-10 25%, bundle group 5, insider 15%, dip band
10–35%, ratio 1.5, pool age 10 min) were examined; none is internally
contradictory, and none can be assessed for reachability until the
gating data exists. **No values changed.**

### Decision profile (live DB)

All-time: 3,492 REJECT (3,483 liquidity-UNKNOWN; 9 audit-classification),
0 BUY/WAIT. Post-restart: 49 DSU WAITs in the first minutes, replacing
the REJECT churn one-for-one at the same evaluation cadence.

### Status after Phase 4: **DATA SOURCE UNAVAILABLE**
(missing: liquidity lock/burn observation; per-trade sell/buy series)

---

## 5. momentum_confirmation (Strategy C)

### Required vs available data

| Required input | Source | Available? |
|---|---|---|
| unique_buyers_series | per-trade data | **Does not exist** — gating input |
| buy_sell_imbalance_series | per-trade data / Phase 3 txn counts | Buildable from DexScreener counts — **wired in Phase 4** |
| tx_count_series | Phase 3 txn counts | Buildable — **wired in Phase 4** |
| volume_series | market observations | Yes (runner augmentation) |
| price_swing_pct | market observations | Yes |
| insider_selling_trend | per-trade insider sells over time | **Does not exist** (optional-chained: absence does not block) |

### Entry conditions as coded (`momentum_confirmation.py`)

REJECT if audit REJECTED/HIGH_RISK; REJECT if volume is growing while
the unique-buyer series is not increasing (wash guard); WAIT if the
buyer series is not increasing; WAIT if latest unique buyers < 40; WAIT
if the imbalance series is missing, not improving, or not positive; WAIT
if the activity series is missing or fell > 20%; WAIT if price swing >
30%; WAIT if insider selling trend is present and not "declining"; else
BUY. No strategy-level exit logic.

### Why zero trades — F-12 (confirmed)

The strategy's first and gating condition is an *increasing
unique-buyer series*. `scoring/feature_engine.py` counts buyers from
`token_events` payloads, but stored events are CREATE (1,415) and
MIGRATION (104) only — zero payloads carry a trade `side` — so
`unique_buyers` is 0 in every snapshot and no buyer series can be built.
The other three series (`unique_buyers_series`,
`buy_sell_imbalance_series`, `tx_count_series`) were constructed by no
live code at all; only `volume_series` existed. Outcome in the DB:
2,191 WAIT "unique buyers not increasing yet" + 1,292 REJECT "volume
growing without unique-buyer growth" — the wash guard firing against a
permanently empty buyer series. A BUY was structurally unreachable.

### Fixes applied

- **Integration fix (F-12, the buildable part):**
  `runner/paper_trader.py::_augment_features` now surfaces
  `tx_count_series` and `buy_sell_imbalance_series` from the Phase 3
  `txns_h1_buys/txns_h1_sells` columns on `market_observations`
  (266 of 3,431 observation rows carry counts so far — DexScreener
  trailing-1 h aggregates). Provenance is documented in code: these are
  provider-reported aggregate transaction counts, **not** unique buyers.
  Test: `test_runner_surfaces_txn_count_series` (exact series values
  asserted).
- **DATA SOURCE UNAVAILABLE reporting:** with the gating input
  (unique buyers) unbuildable, the strategy reports DSU instead of
  WAIT/REJECT churn. Test: `test_momentum_reports_data_unavailable`.
- **Not built — unbuildable:** `unique_buyers_series` (no free provider
  reports unique buyers — Phase 3 verdict, restated in the
  `market_observations` schema comment) and `insider_selling_trend`
  (needs per-trade insider sell attribution over time). The strategy
  treats the trend as optional, so it is not a DSU input; it is recorded
  here as a permanently-absent optional input on free data.

### Threshold examination

`MIN_UNIQUE_BUYERS = 40` and the "increasing" requirement are not
construction-unreachable — they are unreachable *on this data* because
the measured quantity is always 0. That is precisely the DSU case, not
a threshold defect. `MAX_PRICE_SWING_PCT = 30` is reachable and
regularly evaluated. **No values changed.**

### Decision profile (live DB)

All-time: 2,191 WAIT / 1,301 REJECT / 0 BUY. Post-restart: 49 DSU WAITs.

### Status after Phase 4: **DATA SOURCE UNAVAILABLE**
(missing: per-trade unique-buyer series)

---

## 6. hybrid_adaptive (Strategy D)

### Required vs available data

| Required input | Source | Available? |
|---|---|---|
| mint/freeze authority | snapshots / create payload | Yes |
| insider_concentration_pct, top10_concentration_pct | bundle / holder snapshots (runner converts insider fraction → pct) | Sparse but real |
| deployer_reputation_score | deployer metrics | Yes |
| dev_buy_pct | create payload | Yes |
| unique_buyers, buy_sell_imbalance (confirmation branch) | per-trade data | **Degraded:** scalar `unique_buyers` is computed from stored events and is therefore always 0; imbalance always None |

### Entry conditions as coded (`hybrid_adaptive.py`)

Hard REJECTs: authority not revoked; audit REJECTED; insider ≥ 15%;
top-10 ≥ 30%. Then: branch (i) BUY if reputation ≥ 70 and structure
clean (dev buy ≤ 10%) and not confirmed ("enter immediately"); branch
(ii) BUY if confirmed (unique_buyers ≥ 40 and imbalance > 0) and
reputation ≥ 35 ("wait_confirmation"); WAIT "weak deployer" if
reputation < 35 and not confirmed; WAIT if reputation unknown; otherwise
WAIT "mixed signals". No strategy-level exit logic.

### Why zero trades — both BUY branches blocked, differently

- **Branch (i): reputation ≥ 70 (`STRONG_REPUTATION`,
  `hybrid_adaptive.py:13`).** Reachability proof (same shrinkage math as
  §3): ≥70 requires n ≥ 4 launches at raw = 100 (n=3 caps at 68.75;
  n=4 → 72.22), or more launches at lower raw (raw 80 → n ≥ 10; raw 75
  → n ≥ 20). **Reachable by construction.** Empirically: 0 of 3,869
  deployer-metric rows reach 70; observed maximum is 63.11. So branch
  (i) is *unpopulated*, not impossible.
- **Branch (ii): confirmation.** Requires `unique_buyers ≥ 40` — the
  scalar is 0 for every token (same empty trade data as momentum) — and
  `buy_sell_imbalance > 0`, which is None for every token (no buys/sells
  in stored events to ratio). Blocked by data availability, identical
  root cause to §5.
- Net live profile: 2,914 "mixed signals" WAITs (reputation between 35
  and 70, confirmation absent), 306 REJECTs on top-10 concentration
  100.0% (single-holder snapshots — a real measurement, not a bug), 256
  "no deployer intelligence" WAITs, 16 authority REJECTs.

### Fixes applied

**None to the strategy's logic** — no confirmed bug exists in it. Its
inputs are wired (the runner's insider fraction→pct conversion predates
Phase 4 and was verified in the current code), its WAIT reasons are
truthful, and it evaluates real facts on every token. Changing
`STRONG_REPUTATION` to fit the observed distribution would be exactly
the blind threshold-lowering this phase forbids: the value is reachable
by construction.

### Threshold examination / owner proposal

`STRONG_REPUTATION = 70`: reachable by construction (proof above),
empirically unpopulated (0/3,869 rows; max 63.11; max sample size 48).
**Disposition: NOT changed.** Proposal for the owner, with evidence: if
branch (i) is meant to be a live lane, its bar sits above every creator
ever observed by this system; a distribution-aware recalibration is a
Phase 5/6 research question (it interacts with how reputation itself is
computed — Phase 6 owns deployer-profile internals). `WEAK_REPUTATION =
35` is routinely populated (the 2,914 "mixed signals" WAITs sit between
the two bars). Confirmation constants (buyers ≥ 40, imbalance > 0) are
data-blocked, not mis-set.

### Decision profile (live DB)

All-time: 3,170 WAIT / 322 REJECT / 0 BUY. Post-restart: 71 WAIT /
26 REJECT — still evaluating normally, no DSU (by design: its primary
inputs exist).

### Status after Phase 4: **EVALUATING** (degraded: confirmation branch
input — per-trade buyer data — unavailable; branch (i) bar unpopulated)

---

## 7. wallet_following (Strategy E)

### Required vs available data

| Required input | Source | Available? |
|---|---|---|
| followed_wallet_activity (a trade by a candidate wallet in this mint) | per-trade stream | **Does not exist** |
| wallet_stats (profit factor, max drawdown, trade count, unsellable rate per wallet) | **no producer exists anywhere in the codebase** | **Does not exist** |

### Entry conditions as coded (`wallet_following.py`)

WAIT if no followed-wallet activity for the mint; WAIT if the acting
wallet has no stats; REJECT if the wallet fails the evidence bar
(trade count ≥ 30, profit factor ≥ 1.3, max drawdown ≤ 40%, unsellable
rate ≤ 20% — ranked by a risk-adjusted score, never recent PnL alone);
EXIT (mirror) on a qualified wallet's SELL; BUY on a qualified wallet's
BUY. This is the only strategy with exit logic, and it is unreachable
live for the same reason as its entries.

### Why zero trades — inert by runner construction (confirmed)

`runner/paper_trader.py` hard-codes `"wallet_stats": {}` into every
evaluation context, and `_wallet_activity()` can only recognise
BUY/SELL/TRADE events, which the free feeds never store (0 such events;
0 payloads with a `side`). No code anywhere computes a wallet's profit
factor, drawdown or unsellable rate. Result: 3,863 of 3,863 decisions
are WAIT "no followed-wallet activity for this mint" — a reason that
implies a feed was checked, when the feed does not exist. The strategy
logic itself is sound and unit-tested against seeded fixtures (it BUYs,
REJECTs and EXITs correctly when given data — see
`tests/test_strategies.py` and the Phase 4 gate tests).

### Fixes applied

- **DATA SOURCE UNAVAILABLE reporting:** the strategy now reports DSU
  naming both missing inputs, via the availability probes. The stats
  probe (`wallet_stats_available`) returns False *by construction* and
  is written as a probe precisely so that a future stats producer
  (Phase 6 dependency: wallet intelligence) flips availability without
  touching the strategy. Tests:
  `test_wallet_following_reports_data_unavailable`,
  `test_wallet_following_unchanged_without_availability_info`,
  `test_availability_probes_flip_as_data_appears` (a seeded trade event
  clears the stream input; DSU persists on the stats input alone —
  proving the two inputs are tracked independently).
- **Not built:** a wallet-stats producer. Computing profit factor /
  drawdown / unsellable rate for external wallets requires their trade
  history, which requires the same absent per-trade stream. There is
  nothing to integrate *from*. Recorded as a Phase 6 dependency, not a
  Phase 4 fix.

### Threshold examination

The evidence bar (30 trades / PF 1.3 / DD 40% / unsellable 20%) was
examined: internally consistent, and unreachable only because its
*inputs* do not exist. **No values changed.**

### Decision profile (live DB)

All-time: 3,863 WAIT (100% one reason), 0 BUY/REJECT/EXIT. Post-restart:
55 DSU WAITs.

### Status after Phase 4: **DATA SOURCE UNAVAILABLE**
(missing: per-trade followed-wallet activity stream; wallet
risk-adjusted stats — no producer exists)

---

## 8. Cross-cutting examinations

### F-13 — probability placeholder (examined; NOT in any strategy path)

`scoring/probability_model.py::predict` emits the historical graduation
base rate once ≥30 labelled outcomes exist, and Phase 1 measured that
the labelled set was all-positive (80/80 → it would emit 1.0) because
token failure statuses are never recorded. Verified in current code:
**no strategy and not the runner imports `predict`** — its only caller
is `tests/test_scoring.py`. It therefore sits in no live evaluation
path and cannot influence a decision. Disposition: documented hazard,
not a Phase 4 fix. The underlying bias (failures never labelled) belongs
to the token-lifecycle/data layer; if any future phase wires this model
into a decision, the all-positive labelling must be fixed first.

### Independent configuration & reporting (spec requirement)

- **Reporting — done:** `strategies/status.py::strategy_statuses()`
  computes, per strategy: availability status, missing inputs, total
  decisions, BUY decisions, position rows, last decision time.
  `backend/main.py` `/api/strategies/status` now serves it (F-17 fix;
  response is a superset of the old shape). `config/strategies.yaml`
  static status snapshot corrected, with a header noting live status is
  computed. Dashboard *display* of these fields is Phase 9 scope.
- **Configuration — per-strategy identity exists; numeric constants stay
  in code** (rationale in §2). The availability registry
  (`strategies/availability.py::REQUIREMENTS`) is per-strategy and
  declarative: each strategy's required inputs and probes are defined
  independently, and statuses flip independently as data appears
  (test-proven).

### Incorrect triggers / state / cooldowns — negative results

The audit specifically looked for, and did **not** find: incorrect
event triggers (sniper horizons fire from create time; observation
strategies fire on observations and once at migration — both as
designed); incorrect strategy state (strategies are stateless across
evaluations; all state lives in the runner/executor); excessive
cooldowns (the 60 s observation throttle and 300 s wallet sweep are
runner cadences, proportionate to the data rate; they explain none of
the zero-trade results — the four silent strategies were evaluated
thousands of times each).

---

## 9. Changes applied — file by file

| File | Problem | Fix | Tests |
|---|---|---|---|
| `strategies/launch_sniper.py:69-74` | F-14: suspicious-creator REJECT compared against `"suspicious"`, a value `classify_creator` never emits — dead safety check | Compare against `"repeatedly-suspicious"` (the classifier's actual vocabulary), with an explanatory comment | 2 new (REJECT fires; old value inert) |
| `strategies/availability.py` | NEW — strategies had no way to know their required data had never existed | Per-strategy requirements registry + live probes (create payloads, deployer metrics, trade stream, liquidity lock/burn, wallet stats) | 2 probe tests incl. flip behaviour |
| `strategies/base_strategy.py` | No shared DSU mechanism | `_unavailable_missing()` + `_data_unavailable()` helpers (WAIT decision, DSU in reason + metadata) | via strategy gate tests |
| `strategies/graduation_dip.py` | 3,492 REJECTs pretending per-token diligence against never-observed data | DSU gate at the top of `evaluate` (logic otherwise untouched) | 2 (DSU fires; seeded BUY path intact) |
| `strategies/momentum_confirmation.py` | WAIT/REJECT churn against an always-empty buyer series | DSU gate at the top of `evaluate` | 1 |
| `strategies/wallet_following.py` | 3,863 WAITs implying a feed was checked | DSU gate before the activity check | 2 (DSU fires; seeded follow BUY intact) |
| `scoring/feature_engine.py` | F-11: `largest_bundle_group_size` never produced (name mismatch) | Expose it from the bundle observation (single-grouping semantics documented in code) | 1 |
| `runner/paper_trader.py` (`_augment_features`) | F-12: Phase 3 txn-count columns never surfaced as series | Build `tx_count_series` + `buy_sell_imbalance_series` from `txns_h1_*` (provenance documented; explicitly not unique buyers) | 1 (exact values) |
| `runner/paper_trader.py` (availability wiring) | Strategies had no availability signal | `_current_data_availability()` (60 s TTL cache, fail-open to previous snapshot) injected as `extra["data_availability"]` in `_build_context` and the wallet-following context | 1 (injection verified) |
| `strategies/status.py` | NEW — no real per-strategy status existed | Computed status: availability + decision/position counts + last decision | 1 |
| `backend/main.py` | F-17: `/api/strategies/status` hard-coded `"not_started"` for every strategy | Endpoint serves `strategy_statuses(db)` | foundation test updated (below) |
| `config/strategies.yaml` | Static snapshot claimed all five `not_started`, "None are implemented" | Statuses corrected (evaluating / data_source_unavailable) + header explains live status is computed | yaml re-validated |
| `tests/test_foundation.py` | Asserted the F-17 pretence (`status == "not_started"` for all) | Asserts the real status vocabulary instead (same precedent as the Phase 2 limiter test: the test encoded the bug) | — |
| `tests/test_phase4_strategies.py` | NEW | 13 tests covering all of the above | — |

**No threshold value was changed. No strategy was made to trade.**
The sniper's live behaviour changed in exactly one way: a previously
dead safety REJECT (repeatedly-suspicious creators) can now fire.

---

## 10. Verification

- **Test suite:** 217 passed before → **230 passed after** (13 new
  Phase 4 tests), zero regressions.
- **Live restart:** one coordinated restart of
  `pumpfun-terminal.service` (18:47 UTC, pid 4900). Health verified
  after: runner ALIVE, heartbeat age ~13 s, all three providers `ok`,
  last market event ~1.5 s old, no alerts.
- **Live decision flow (minutes after restart):** graduation_dip 49,
  momentum_confirmation 49, wallet_following 55 decisions — all
  `DATA SOURCE UNAVAILABLE: <missing inputs named>`; launch_sniper
  490 BUY / 1,148 REJECT / 42 WAIT (live path unbroken); hybrid_adaptive
  71 WAIT / 26 REJECT (evaluating normally, no DSU — as designed).
- **Nothing pushed to GitHub** (Phase 10 handles committing).

---

## 11. Deferrals, with reasons

| Item | Deferred to | Reason |
|---|---|---|
| F-63: sniper variants share one bankroll/cap (not independent portfolios) | Phase 7 | Fix requires variant-level executor position keys/ledgers — execution-layer surgery |
| Wallet-stats producer (profit factor / drawdown / unsellable per external wallet) | Phase 6 | Needs per-trade wallet history (absent stream) + wallet intelligence, Phase 6's domain |
| `unique_sell_buy_ratio_5m`, `sell_pressure_stabilising`, `unique_buyers_series`, `insider_selling_trend` features | Blocked on data, not scheduled | Unbuildable from any stored/free source; inventing them would fabricate data. DSU reporting covers the gap honestly; probes flip automatically if a trade stream ever exists |
| F-13 probability-placeholder labelling bias | Data/token-lifecycle work (unowned by Phases 4–9 as scoped) | Not in any strategy path (test-only caller); flagged here so a future wiring fixes labelling first |
| Reputation threshold recalibration proposals (strict ≥60, hybrid ≥70) | Owner decision / Phases 5–6 | Both reachable by construction — changing them is an experimental-design choice, not a bug fix |
| Dashboard display of per-strategy status | Phase 9 | This phase owns strategy-side status truth (`strategies/status.py` + API); Phase 9 owns display |
| Exit-mechanics findings (F-07/F-08/F-09/F-15/F-33) | Phase 7 | Execution/exit layer, untouched by design in this phase |
