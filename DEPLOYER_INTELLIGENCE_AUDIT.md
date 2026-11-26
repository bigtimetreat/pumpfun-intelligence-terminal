# DEPLOYER INTELLIGENCE AUDIT — Phase 6

Project: Pump.fun Intelligence Terminal (paper-only). All counts are measured
from the live database (or a read-only online-backup copy of it, refreshed
2026-11-26 19:18 UTC); nothing is estimated. Live DB at phase end:
1,863 tokens, 838 creators, ~1,900 token_events (CREATE / MIGRATION only),
48 wallet_relationships rows (0 before this phase).

## 1. Executive summary

The core defect named for this phase is fixed and leak-proven by tests:
deployer metrics were computed as *current state* and consumed at decision
time. `intelligence/deployer_analyzer.metrics_as_of` claimed point-in-time
discipline but leaked future information four ways (F-46), and the stored
metrics table could not reconstruct any historical score (F-27: `as_of`
NULL on 4,369/4,369 rows). All four leaks are closed; stored rows are now
always stamped (319 stamped rows within ~2 minutes of the fix going live,
vs 0 before); `insider_analysis` no longer mutates evidence during a read
(F-28).

A new as-of profile layer, `intelligence/deployer_profile.profile_as_of`,
answers "what was knowable about this creator at moment T?" for all 16
spec fields, each with a Phase 3 data class and an evidence string.
**5 fields are buildable now, 3 partially (definition-derived or
payload-derived), 8 are not buildable from stored data** — every one of
the 8 traces to the same two root gaps proven in Phase 3: no trade
(buy/sell) events are ingested, and the wallet/funding graph tables had
no producers.

Wallet relationships are no longer an empty schema: the new
`intelligence/relationship_builder` produced **48 rows from live data —
30 STRONG INFERENCE, 18 WEAK INFERENCE, 0 CONFIRMED LINK** (no stored
artefact directly evidences a wallet↔wallet link; funding-derived rows
would be CONFIRMED LINK for the transfer and are stamped as such by the
funding analyzer, but `funding_events` is empty). Every row carries
evidence source, confidence, detection method, classification, and
first/last observed timestamps.

Measured materiality of the headline leak: at **904 historical launch
decision points** of repeat creators, the old status-based graduation
rate differs from the corrected event-based rate at **97 points
(10.7%)** — always inflated in the sampled examples (e.g. 0.25 vs 0.0).

## 2. Per-field buildability table (16 spec fields)

Verdicts measured against the live DB. "Live as-of" = served by
`deployer_profile.profile_as_of` with point-in-time discipline and a
data class per field.

| # | Spec field | Verdict | Evidence |
|---|---|---|---|
| 1 | Previous launches | ✅ Live as-of (CONFIRMED) | tokens.creator_wallet on ~92% of tokens (1,644/1,744 at scan); launch time = block_time or detected_at (detected_at 100% populated) |
| 2 | Launches in last hour | ✅ Live as-of (CONFIRMED) | Rolling count over launch times in [T−1h, T) |
| 3 | Launches in last 24 hours | ✅ Live as-of (CONFIRMED) | Same source; also now surfaced into decision features (§7) |
| 4 | Graduation rate | ✅ Live as-of (OBSERVED) | MIGRATION events (121 at scan) with effective time ≤ T; rate over all prior launches plus a labelled-only rate and UNKNOWN count in the evidence (right-censoring stated, not hidden) |
| 5 | Early sell rate | ❌ Not buildable (UNKNOWN) | 0 SELL/CREATOR_SELL events; no `side` key in any stored payload. Needs trade-stream ingestion (proposal, §11) |
| 6 | Median time to first sell | ❌ Not buildable (UNKNOWN) | No sell timestamps exist anywhere in stored data |
| 7 | Median time to major sell | ❌ Not buildable (UNKNOWN) | No sell sizes stored either; "major" cannot even be defined |
| 8 | Previous rug outcomes | ⚠️ Partial — INFERRED, definition-derived | market_state_snapshots (10,472 rows at scan; 1,715 mints with ≥2) support a peak-to-final drawdown definition (§5); prices are RECONSTRUCTED class |
| 9 | Previous collapse outcomes | ⚠️ Partial — INFERRED, definition-derived | Same trajectory source, lower severity line (§5) |
| 10 | Creator token allocations | ⚠️ Partial — OBSERVED where payloads carry it | initialBuy + solAmount on 1,588/1,678 CREATE payloads (PumpPortal format); RPC-envelope creates (90) carry neither. Snapshot tables are near-empty (holder_snapshots 23 mints) and are not the source |
| 11 | Known associated wallets | ⚠️ Partial — derived this phase | wallet_relationships was 0 rows with no metadata producer; now 48 rows (§6). Funding/bundle-derived associations remain absent (their tables are empty/stub) |
| 12 | Funding relationships | ❌ Not buildable (UNKNOWN) | funding_events = 0 rows; no production writer exists (F-57). The analyzer + classification stamping are ready for the day ingestion exists |
| 13 | Repeated coordinated buying | ❌ Not buildable (UNKNOWN) | No buy events stored; bundle observed groupings are empty arrays on all 5 stub rows, bundle_wallet_count = 0 throughout |
| 14 | Historical selling behaviour | ❌ Not buildable (UNKNOWN) | Zero sell events DB-wide. deployer_metrics.developer_dump_probability is an ungrounded model output (failure-fraction fallback) and is explicitly NOT used as selling evidence |
| 15 | Metadata fingerprints | ✅ Live as-of (OBSERVED) | metadata_uri/name/symbol on 1,620/1,744 tokens at scan; 72 URIs shared by >1 token (26 cross-creator); 152 repeated (name,symbol) pairs (57 cross-creator) |
| 16 | Associated fee payers | ❌ Not buildable (UNKNOWN, partial note) | feePayer/fee_payer in 0/1,678 CREATE payloads; the parser treats the create instruction's fee payer as the creator itself for RPC-parsed creates, so no *distinct* fee payer is stored. Recovery needs getTransaction lookups by stored creation signature (new ingestion — proposal only) |

**Counts: 5 live as-of · 3 partial · 8 not buildable from stored data.**

## 3. The as-of problem (F-27, F-46, F-28) — leaks and fixes

All fixes are in `intelligence/deployer_analyzer.py` unless noted.
`metrics_as_of(session, wallet, as_of=T)` now counts an outcome only if
it is *evidenced at or before T*:

| Leak (F-46) | Before | Fix |
|---|---|---|
| Graduation from current status | `is_grad` read `tok.status` (current) — and its event-type check looked for GRADUATED/GRADUATION, which no stored event ever has, so current status was the *only* graduation source | With `as_of` given, graduation requires a stored MIGRATION / GRADUATED / GRADUATION event at/before `as_of`. Current status is used only when `as_of=None` ("now", where it is not future data) |
| Failure from current status | FAILED-family status counted at any past `as_of`, though the status carries no timestamp | As-of failure counts event-evidenced failures only (none exist in stored data); current-status failures are reported in `extra["untimeable_failed_status"]`, never leaked into the rate |
| `suspicious_launches` unfiltered | Counted over ALL bundle rows for the creator's mints regardless of `as_of`, while the concentration beside it was filtered | One as-of-filtered bundle set now feeds both |
| NULL-time rows always included | Events/snapshots with NULL timestamps were included in as-of computations (cannot be proven ≤ T) | Excluded whenever `as_of` is given — events (`_events_by_mint`), performance rows, holder snapshots, bundle observations |

| Defect | Fix |
|---|---|
| F-27: stored `deployer_metrics.as_of` NULL on all rows (sole production caller passes no `as_of`); rows accumulated undeduplicated | `compute_and_store` always stamps the row with the moment it describes (supplied `as_of`, else computation time) and updates an existing (creator, as_of) row in place. Creator first/last-seen are bounded by `as_of` when one is given (was: derived from all tokens regardless — the fourth F-46 leak). Verified live: 319 stamped rows within ~2 min of restart; 0 stamped before |
| F-28: `insider_analysis` used the latest bundle row regardless of `as_of` and **wrote back + committed** `insider_sell_pressure` during a read | Bundle row is now the latest observed at/before `as_of` (NULL-time excluded); the analysis is purely read-only — the computed pressure is returned, never persisted (`intelligence/insider_detector.py`). It has no production callers, so the behaviour change is contained |

One test was updated because it encoded the leak:
`tests/test_intelligence.py::test_deployer_metrics_and_point_in_time`
seeded statuses only and asserted the status-based rates. It now seeds
MIGRATION events, asserts graduation 0.5 from events, as-of failure 0.0
with `untimeable_failed_status == 1`, survival 1.0 — same precedent as
the Phase 2 and Phase 4 test corrections, documented here.

Behavioural note: because `scoring/feature_engine.build_features` calls
`metrics_as_of(..., as_of=decision_time)`, the leak reached *live*
decisions, not just backtests — a repeat creator's token that migrated
after a decision time but before "now" inflated that decision's
graduation rate and reputation. The fix therefore changes live
decision-time inputs (downward, toward the truth); no threshold or
scoring formula was touched.

## 4. As-of profile layer

`intelligence/deployer_profile.py`:

* `profile_as_of(session, creator_wallet, as_of)` — requires an explicit
  `as_of` (current-state metrics remain `metrics_as_of`'s job). Prior
  launches are strictly before `as_of`. Returns all 16 spec fields as
  `{value, data_class, evidence[, detail]}`.
* `outcome_label_as_of(session, token, as_of)` — the reusable labelling
  entry point (§5).
* Data classes follow Phase 3 (`ingestion/data_classification.py`):
  launch counts CONFIRMED (the create observations themselves),
  graduation OBSERVED (provider-reported migration events), allocations
  OBSERVED (payload-reported), outcome labels INFERRED (definitions over
  RECONSTRUCTED prices), unsupported fields UNKNOWN with the measured
  reason in the evidence string.
* Unmeasured is never zero-filled: all sell-side fields return
  `value=None`, class UNKNOWN. A test pins `value is None` (not 0) for
  all six sell/coordination/fee-payer fields.

## 5. Outcome labelling

Definitions (in `deployer_profile.py`, EXPERIMENTAL settings, written
down so they can be audited and reused by later phases):

* **GRADUATED** — a MIGRATION/GRADUATED/GRADUATION event for the mint
  stored with effective time at/before the evaluation time. OBSERVED.
* **RUG** — not graduated; the mint's market-state trajectory
  at/before the evaluation time ends at ≤2% of its peak (≥98%
  peak-to-final collapse).
* **COLLAPSED** — same evidence; final price ≤20% of peak but above
  the RUG line (≥80% collapse).
* **SURVIVED** — trajectory evidence exists and shows neither.
* **UNKNOWN** — fewer than 2 usable snapshots, or the last snapshot is
  <30 minutes after launch: the outcome is right-censored and is not
  guessed.

Trajectory prices are `market_state_snapshots.spot_price_sol`
(RECONSTRUCTED class — model state, not measurements), so RUG /
COLLAPSED / SURVIVED are INFERRED labels. A graduated token is labelled
GRADUATED before trajectory is consulted (migration is the ground-truth
event; curve snapshots stop at migration).

F-13 connection: Phase 4 flagged that the probability placeholder's 80
labelled outcomes are all positive (78 GRADUATED + 2 PUMPSWAP_ACTIVE;
zero tokens ever reach a FAILED status), so it would emit 1.0. These
labels supply the missing negative side honestly — COLLAPSED and RUG
are real negative outcomes derived from recorded trajectories — but
they are *definition-derived*, and the label distribution is heavily
censored (most launches are too young or too thinly observed to label;
see §7, where 8 of a creator's 9 prior launches are UNKNOWN as-of their
next launch). The probability model was **not** wired to these labels
or to any live path in this phase; anyone doing so must report the
censoring rate alongside any base rate, or F-13 repeats itself with
better-looking inputs.

## 6. Wallet relationships — standards and produced counts

Evidence standard per class (spec): every row carries evidence source,
confidence (EXPERIMENTAL ordinal grade, not a probability), detection
method (`relationship_type`), classification, and first/last observed
timestamps (schema columns added for Phase 6 were already live).

| Class | Standard | Rows produced (live) |
|---|---|---|
| CONFIRMED LINK | A stored artefact directly evidences the link: a funding transfer in `funding_events` (direct / repeated funding, stamped by `funding_analyzer`). The transfer is confirmed; identity is never asserted | **0** — `funding_events` is empty; no stored artefact evidences any wallet↔wallet link |
| STRONG INFERENCE | Two creators share an exact metadata URI used by NO other creator, AND launch under the same (name, symbol) under it — shared exclusive content fingerprint + shared identity presentation. Confidence 0.6 | **30** |
| WEAK INFERENCE | Two creators share an exact metadata URI also used by others (shared asset/template — copying is common, so this is weak by design), confidence 0.3; or a shared funding source (stamped by the funding analyzer — none exist to stamp) | **18** |
| UNKNOWN | Never written as a row. Absence of a row means unknown, and as-of profiles say so explicitly | — |

Producers run (`intelligence/relationship_builder.build_all_relationships`
against the live DB): funding summary all-zero (no events); metadata:
36 URIs considered, 1 URI excluded as a public template (>10 creators —
the 34-creator URI), 1,319 single-creator URIs; 48 pair rows written,
all with classification and first/last observed populated, idempotent
on re-run (keyed upserts).

Hard rules honoured: same-slot co-occurrence is **not** used as
evidence anywhere (the bundle detector's own basis text already refuses
the Jito assumption; its stored groupings are empty anyway); common
funding is **not** treated as ownership (shared-source = WEAK);
(name, symbol) alone produced **no** rows (57 cross-creator repeated
pairs were counted in evidence scans and deliberately excluded — a
copied ticker is not a fingerprint).

The funding analyzer now stamps Phase 6 classes on the rows it already
knew how to write (direct/repeated → CONFIRMED LINK, shared source →
WEAK INFERENCE) with first/last observed derived from event times, so
the day funding ingestion exists, its output is classified with no
further work. Tests pin this on synthetic funding events.

## 7. Demonstration — as-of answers vs old current-state answers

Measured on a read-only copy of the live DB (refreshed 2026-11-26
19:18 UTC):

**Leak materiality.** For every launch after the first of every repeat
creator (904 decision points), graduation rate under the old
status-based semantics vs the corrected event-based semantics differs
at 97 points (10.7%). Example (creator `5gZYUbBD…`, as-of
2026-11-25 01:04:57, 4 prior launches): old 0.25, new 0.0 — one of the
four prior tokens eventually graduated and its *current* status was
being read back into a decision made before the migration happened.

**Busiest creator** (`BzUrgu1E…`, 50 stored launches — a burst
launcher). Profile as of their 10th launch (2026-11-26 18:20:10):
previous launches **9** (all 9 within the last hour and the last
24 h), outcomes {GRADUATED 1, UNKNOWN 8} — 8 of 9 correctly
right-censored: at the 10th launch, minutes after the first nine,
their trajectories cannot yet support a label — graduation rate
0.1111 as-of, allocations measured on 9/9 launches (median initial
buy 1.05% of supply). The old current-state answer for the same
creator: 50 launches, graduation rate 0.02, reputation 38.35 —
numbers that describe a different (later) creator than the one a
decision at 18:20 was actually facing.

**What profiles answer now that they could not before:** prior-launch
counts and 1 h/24 h frequency *at the evaluated launch*; graduation
evidenced by then (not by now); outcome composition (graduated / rug /
collapsed / survived / censored) as of then; the creator's typical
initial-buy size from payloads; metadata self-reuse and cross-creator
fingerprint links as of then; and — just as important — an explicit
UNKNOWN with a measured reason for every field the data cannot
support, instead of a silent zero or a model output dressed as fact.

**Feature surfacing.** `build_features` now also emits
`historical_survival_rate`, `deployer_launches_24h`,
`deployer_launches_7d` (the analyzer computed them as-of all along;
Phase 5's census found them absent from decision features). Additive
keys only; model version bumped to `phase6-features-v1`. Verified
live: 3,993 feature snapshots carried the new fields within minutes
of the restart. The launch sniper already whitelists
`historical_survival_rate` (it never reads it — a strategy decision,
not this phase's).

## 8. Wallet-stats producer assessment (wallet_following)

Phase 4 deferred the wallet-stats producer here. Assessment: **not
buildable, and no producer was built.** Risk-adjusted stats (profit
factor, drawdown, unsellable rate) for a followed wallet require that
wallet's trade history; stored data contains no trades for *any*
wallet (CREATE/MIGRATION events only — Phase 3's definitive ceiling).
The only trades in the system are the terminal's own paper trades,
which describe our strategies, not external wallets. Computing
"stats" from launch outcomes of wallets that happen to be creators
would be a different quantity wearing the same name.

Consequently `strategies/availability.wallet_stats_available` still
returns False (verified against live data this phase) and
wallet_following remains **DATA SOURCE UNAVAILABLE** — its probe flips
automatically if a real per-trade stream ever exists, with no strategy
change. That is the honest end state for this phase.

## 9. Scoring proposals (NOT changes)

No live scoring formula, weight, or strategy threshold was changed in
this phase. Proposals, with evidence, for the owner / Phase 8:

1. **Judge reputation on labelled outcomes, not raw counts.** The
   shrinkage prior (k=5 toward 50) is applied to `sample_size` = all
   prior launches, most of which are outcome-UNKNOWN at decision time.
   Proposal: evaluate a variant whose effective sample counts only
   outcome-labelled launches, so a creator with 9 censored launches
   and 1 graduation is not scored as if 10 outcomes were known.
2. **Feed the as-of outcome features to Experiment A before
   recalibrating anything.** Phase 5 showed the deployer gate
   subtracting value with reputation ≈49 for nearly everyone.
   `profile_as_of` now exposes prior rug/collapse counts, matured
   graduation rate, launch frequency, and allocation medians as-of —
   rerun Experiment A against these features (Phase 8) before touching
   the reputation formula itself.
3. **Reclassify `developer_dump_probability` as UNKNOWN-class until
   sell data exists.** Its live basis is the failure-fraction fallback;
   failures are ~never recorded, so the number is a shrunk prior
   wearing a measurement's clothes. Proposal: surface it with its
   `basis` string (already stored) and treat it as unmeasured in any
   future gate.
4. **Strict/hybrid reputation bars**: unchanged recommendation from
   Phases 4–5 — reachable by construction, unpopulated in practice.
   Any recalibration should be an Experiment Lab variant judged
   out-of-sample, not an edit to the live variants.

## 10. Tests — leak-proof evidence

Baseline (after clearing a full /tmp tmpfs that was failing the suite
environmentally): **238 passed**. Final: **253 passed**, zero
regressions. New: `tests/test_phase6_deployer.py` (14 tests); updated:
`tests/test_intelligence.py` (1 test, §3).

Leak-proof tests — each fails against the pre-Phase-6 behaviour:

* `test_graduation_needs_event_not_current_status` — status GRADUATED
  now + migration after `as_of` ⇒ as-of graduation 0.0; after the
  migration, 1.0.
* `test_graduation_counts_event_even_if_status_lags` — status CREATED
  + stored migration ⇒ 1.0 (the old type check could never see it).
* `test_null_time_event_cannot_prove_as_of` — a timestamp-less
  migration proves nothing as-of, while `as_of=None` keeps
  current-state semantics.
* `test_suspicious_launches_filtered_by_as_of` — a bundle observation
  from the future moves neither the count nor the concentration.
* `test_compute_and_store_stamps_as_of_and_dedupes` — stored rows
  always carry `as_of`; same (creator, as_of) updates in place.
* `test_compute_and_store_seen_window_bounded` — creator last-seen
  cannot exceed the supplied `as_of`.
* `test_insider_analysis_respects_as_of_and_never_writes` — future
  bundle rows are invisible as-of, and a computed sell pressure is
  **not** persisted by the analysis.
* `test_profile_outcomes_and_no_future_contamination` — the centrepiece:
  a full profile is snapshotted, then a future launch, a future
  migration, and a future price collapse are inserted; the as-of
  profile's values, classes, and outcome counts are byte-identical.
* `test_profile_sell_fields_are_unknown_never_zero` — all six
  unsupported fields are `None` + UNKNOWN, never 0.
* Plus: profile window counts, outcome label severities
  (RUG/COLLAPSED/SURVIVED/UNKNOWN), payload allocations, relationship
  classification tiers (STRONG/WEAK/template exclusion/no
  name-symbol-only rows), funding class stamps, and feature surfacing.

## 11. Deferrals and out-of-scope items

* **Trade-stream ingestion** (the single blocker behind all 8
  unbuildable fields): proposals only, per phase scope — PumpPortal
  trade subscriptions are metered/paid (excluded by $0 rules);
  `logsSubscribe` counting cannot attribute trades to wallets
  (Phase 3 verdict). Not built.
* **Fee-payer recovery** via getTransaction on stored creation
  signatures: new chain lookups = new ingestion. Not built; field
  stays UNKNOWN with the reason stated.
* **Funding ingestion**: no free source identified (F-57). The
  analyzer side is complete and classified; nothing to feed it.
* **Historical repair of stored metrics**: pre-Phase-6
  `deployer_metrics` rows (4,369) remain `as_of` NULL — they cannot be
  retro-stamped honestly (their computation moments are only bounded
  by `created_at`). New rows are stamped; the NULL rows are documented
  here rather than backfilled with invented times.
* **`feature_engine._latest` NULL-time inclusion**: snapshot lookups
  still admit NULL-timestamp rows into as-of feature builds. Same leak
  class, but it is shared Phase 3 code outside this phase's deployer
  scope; flagged for a future phase, not changed here.
* **Reputation recalibration**: owner decision (§9). Not changed.
* **Probability model wiring**: not touched (F-13 warning stands;
  §5 states the condition any future wiring must meet).

## 12. Final state

* Tests: **238 → 253 passed** (14 new Phase 6 tests + 1 updated
  intelligence test), zero regressions.
* Files changed: `intelligence/deployer_analyzer.py` (F-46/F-27),
  `intelligence/insider_detector.py` (F-28),
  `intelligence/funding_analyzer.py` (Phase 6 class stamps),
  `scoring/feature_engine.py` (feature surfacing, model version),
  `tests/test_intelligence.py` (leak-encoding test corrected).
  Files created: `intelligence/deployer_profile.py`,
  `intelligence/relationship_builder.py`,
  `tests/test_phase6_deployer.py`, this report.
* Live integration: relationship builder run once against the live DB
  (48 rows); runner restarted once (systemd) to load the new code.
* Runner health at phase end (2026-11-26 19:24 UTC): service active,
  heartbeat age ~15 s, all three providers ok (dexscreener,
  pumpportal, solana_public_rpc — successes within the last minute),
  last market event ~3 s old, 1,846 tokens tracked, no alerts.
  Post-restart flush verified writing `as_of`-stamped deployer metrics
  (319 rows and counting).
* Nothing pushed to GitHub (Phase 10). Paper-only throughout; no
  wallet, key, or signing code touched; `.env` never opened.
