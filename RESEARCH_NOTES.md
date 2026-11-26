# RESEARCH NOTES — where the design came from

Paper trading only. This file records provenance: which document, report
or measurement each major design decision and constant came from, so no
number in the codebase is anonymous.

## Primary sources

- **Document 1** — "Pump.fun AI Trading Intelligence Terminal"
  (`~/workspace/research_notes/pumpfun-blueprint-addendum-20261124/DOCUMENT-1-PUMPFUN-AI-TRADING-INTELLIGENCE-TERMINAL.md`).
  Parts 1–24 + Final Project Mission. The build order (Part 21), the
  acceptance tests (Part 20), the validation rules (Part 22), the
  operating rules (Part 23) and the environment-inspection requirement
  (Part 24) all come from this document.
- **Document 2 / Part 2B** — GitHub technology research (same folder):
  28 repositories evaluated before any dependency was adopted; registry,
  licence audit and security audit live in `github_integrations/`.
  One recommended repository was confirmed to be a wallet-stealer and
  rejected — the reason this project treats third-party trading code as
  hostile until audited.
- **Framework research constants** — the verified on-chain constants the
  simulators are built from (pump.fun docs / on-chain reads, 2026-11-24):
  bonding-curve launch state 30 virtual SOL / 1,073,000,000 virtual
  tokens / 793,100,000 real tokens; graduation at ~85.005 SOL net bought;
  migration fee 0.015 SOL; curve fee 1.25% per side (0.30% creator +
  0.95% protocol). PumpSwap canonical fee tiers: only 3 anchors were
  verifiable from free sources — see KNOWN_ISSUES.md item 1.

## The @savipww threshold provenance (EXPERIMENTAL)

Many strategy/auditor thresholds originate from the trading-system guides
published by **@savipww**, evaluated by ChatGPT in the "Evaluate Sniper
Research" thread (saved as `CHATGPT-EVALUATION-OF-SAVIPWW.md` in the
research-notes folder). Examples: the eight auditor checks (developer
holdings < 5%, top-10 holders < 25%, liquidity ≥ 99% locked/burned,
largest bundle group < 5 wallets, insider concentration < 15%), the
graduation-dip entry (15% dip from the 10-minute high; > 35% treated as a
crash), and exit shapes (−25% stop, sell 50% at 2x, 40% trailing exit).

**These are the author's settings, not scientifically established optimal
values, and his advertised returns are unverified marketing, not
evidence.** Every such threshold is therefore stored in
`config/strategies.yaml` / `auditor/common.py` labelled EXPERIMENTAL,
and no strategy may be called profitable on their basis — only the
Part 22 gates (below) can do that. What was borrowed deliberately is the
*architecture* (agent separation, eight-layer auditor, deployer/wallet
intelligence, independent risk manager, journal + weekly review), not
the claimed results.

## Fee-on-input convention

The bonding-curve simulator charges the 1.25% fee **on the input** for
buys (only net SOL enters the curve; the buyer's average price is gross
SOL / tokens received, so the fee is fully reflected in execution price)
and symmetrically on the output for sells. This convention is documented
in `execution/bonding_curve_simulator.py` and applied consistently by the
fill engine, the paper executor and the backtester, so paper, backtest
and reconciliation arithmetic all agree (proven by
tests/test_acceptance.py::test_pnl_reconciles_with_fills_and_fees).

## Part 22 validation gates

A strategy is never declared profitable for having a positive paper
balance. `backtesting/experiment_manager.py` implements the Part 22
classifier with documented gate constants: ≥ 30 closed trades, net
expectancy > 0 after costs, profit factor ≥ 1.20, max drawdown ≤ 35% of
capital, unsellable rate ≤ 10%, and positive out-of-sample performance
required for VALIDATED. Statuses (BACKTESTED / VALIDATED / PAPER_TRADING
/ INSUFFICIENT_DATA / FAILED) are never interchangeable; the test set is
structurally untouchable during tuning and the holdout evaluates exactly
once. Gate constants change only by a new module version + human
approval.

## Data-source honesty rules adopted from the research

- Missing data is UNKNOWN, never PASS (auditor) and never fabricated
  (ingestion stores raw events with null fields rather than inventing
  values — e.g. `mint=None` under RPC 429 bursts, KNOWN_ISSUES.md #3).
- No free sub-second historical data exists, so the entry-timing
  experiment is forward-only (KNOWN_ISSUES.md #2).
- Simulated network costs are labelled simulated constants, not
  measurements (KNOWN_ISSUES.md #10).
