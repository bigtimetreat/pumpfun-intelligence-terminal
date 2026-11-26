# Phase 7 — Worker D, Part 1: PnL Reconciliation (spec item 14)

**Source:** read-only copy `research/phase7/research.db` of the live DB (copied 2026-11-26; live DB never queried or written). Reproduction script: `research/phase7/exit_research.py`; machine-readable detail: `research/phase7/reconciliation.json` (also embedded in `exit_research_results.json`).

## The identity used

From `execution/paper_executor.py`, `execution/fill_engine.py`, `execution/bonding_curve_simulator.py`:

- `paper_fills.fee_sol = venue_fee_sol + network`, where **network is a constant**: `execution/transaction_costs.py` sets priority 0.0005 + tip 0.0010 + base 0.000005 = **0.001505 SOL per fill**. The venue/network split is *not* stored as separate columns — this is the one field that cannot be decomposed directly from storage — but it is recovered exactly because the network component is a compile-time constant, and the recovery was **verified on all 203 fills**: implied venue fee (BUY: `0.0125 × price×quantity`, since the buy fill price is gross SOL spent ÷ tokens; SELL: `price×quantity × 0.0125/0.9875`, since the sell fill price is net SOL out ÷ tokens, so gross out = net + venue fee) plus 0.001505 reproduces every stored `fee_sol` with max error 4.3e-19. **203/203 fills verified.**
- **Fills-derived realised PnL** for a closed trade:
  `PnL = Σ_sell(price×quantity − 0.001505) − Σ_buy(price×quantity + 0.001505)`
  (sell `price×quantity` is already net of the venue fee; buy `price×quantity` is the gross SOL spent; each leg additionally bears the constant network cost — exactly the executor's own ledger accounting).

**Fill→trade assignment caveat (material):** fills carry no trade id, and the DB contains **duplicate episodes** — 5 mints have two `paper_trades`/`paper_positions` rows with the *same* `opened_at`, an identical duplicate BUY fill (same price/quantity/timestamp, new order id) and a second SELL fill. Fills were therefore claimed per episode in `closed_at` order (first unclaimed BUY at the trade's `opened_at`; every unclaimed SELL in `(opened_at, closed_at]`). After claiming, **0 fills are unclaimed** and every closed trade has exactly 1 BUY + 1 SELL fill. A naive mint-only join double-counts these 5 mints and produces spurious deltas of ≈ −0.0042 to −0.0487 — those are join artefacts, not PnL errors, and are *not* reported as deltas below.

## Headline result: NOT perfectly clean — one fully explained systematic delta

| Measure | Value |
|---|---|
| Closed trades | **99** |
| Reconciling exactly (within 1e-9) | **84** |
| Trades with deltas | **15** |
| Σ recorded `paper_trades.net_pnl_sol` | **−0.441655 SOL** |
| Σ fills-derived PnL | **−0.464230 SOL** |
| Total delta (fills − recorded) | **−0.022575 SOL = 15 × 0.001505 exactly** |
| Wins (either basis) | **0 / 99** |

Phase 5 comparison: the record is unchanged in count — Phase 5 reported 99 closed / 0 wins / −0.4417 SOL (recorded basis). The fills-derived total is −0.4642 SOL; the recorded figure overstates PnL by 0.022575 SOL (5.1% of the recorded loss).

### The 15 deltas — every one explained, none unexplained

Every delta is **exactly −0.001505 SOL** (one network constant; fills-derived PnL is *lower* than recorded, i.e. recorded PnL omits one leg's network cost). Trade ids: **1, 2, 3, 4, 5, 6, 13, 14, 15, 16, 17, 23, 24, 25, 26** (full per-trade table in `reconciliation.json`). Mechanism, confirmed in code: `runner/paper_trader.py::_restore_positions` rebuilds a restored position's cost basis as `entry_price × quantity` — its own docstring states *"the original network costs are not stored per position"* — so when a position that survived a restart is closed, the executor writes `net_pnl_sol = sell net proceeds − basis share` with the **entry network cost (0.001505) missing from the basis**. These 15 trades are exactly the restored-position cohort (opened 2026-11-24 21:17–21:21 and 2026-11-25 01:47–02:57, closed in later bulk sweeps). This is the F-10 restart family, not F-07. **Unexplained deltas: zero.**

Delta distribution over all 99 closed trades: p5 −0.001505, p25 0, median 0, p75 0, p95 0.

## F-07 test (partial exits): LATENT — count is zero

Closed trades with **more than one SELL fill: 0 of 99** (after correct episode claiming; every closed trade has exactly 1 buy and 1 sell fill). The F-07 mechanism (partial leg omitted from `net_pnl_sol`) therefore **cannot have fired on the live record**, and consistent with that, no delta has the F-07 signature. F-07 remains a latent code defect only. Note the audit's older snapshot ("43 fills = 24 buys + 19 sells, all full") is superseded: the record now has 203 fills / 104 buys / 99 sells.

## Open positions

**5 open** (trades 98, 99, 100, 103, 104), as expected. For each, fills net quantity (1 buy, 0 sells) equals the recorded `paper_positions.quantity` **exactly (delta 0.0)**. No discrepancies.

## F-62 launch-constant repetition

Across the 99 closed trades there are only **39 distinct entry prices** and **52 distinct exit prices**:

- Entry price exactly `2.835689734311077e-08` (the launch-constant price): **26 of 99 trades**. Next most common entries: 2.8375557594147545e-08 ×6, 2.8892528138444105e-08 ×5, 2.8468950932595744e-08 ×5.
- Most common exit price `2.7652405674742335e-08`: **25 of 99 trades**; next 2.7670602335168518e-08 ×5, 2.7761675432864266e-08 ×5.

F-62 is confirmed at larger scale than the audit's sample (≥6 / ≥5): roughly a quarter of all closed trades share one identical entry price and a quarter share one identical exit price, consistent with pricing from generic launch-constant reconstructed states rather than token-specific markets.

## Live reference row (for Part 2)

Fills-derived, 99 closed: **win rate 0%, expectancy −0.004689 SOL/trade (−9.93% of the 0.0472 SOL Phase 5 stake convention), profit factor 0.0, total −0.464230 SOL.** (Recorded basis: expectancy −0.004461 SOL/trade, total −0.441655 SOL.)
