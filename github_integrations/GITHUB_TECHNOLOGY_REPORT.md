# GitHub Technology Report — Pump.fun AI Trading Intelligence Terminal

Document 2 (Part 2B), Section I deliverable. Desk evaluation completed 2026-11-24.
Method: GitHub API metadata (description, language, license SPDX, latest release, last commit/push, open issues, archived status) for every named repo and org, plus README/docs review for the items where behaviour matters (Nansen CLI, CoinGecko skills, Jupiter pricing). **Nothing was cloned, installed, or executed.** 28 repositories evaluated: **A essential 3 · B useful 4 (+1 service) · C experimental 8 · D unnecessary 11 · E rejected 2.**

Full per-repo records: `REPOSITORY_REGISTRY.md`. Licenses: `LICENSE_AUDIT.md`. Security: `SECURITY_AUDIT.md`. Dependencies: `DEPENDENCY_REPORT.md`. Free-vs-paid data: `PROVIDER_COMPATIBILITY.md`. Integration status/plan: `INTEGRATION_STATUS.md`.

The stack decision already made (Python 3.12, FastAPI, SQLAlchemy/SQLite, asyncio, websockets, httpx, pandas, scikit-learn, NetworkX, Plotly — installed via PyPI) survived this review intact. Almost everything famous in the candidate list either duplicates it, is written in TypeScript/Rust, drags in a paid data service, or is a whole competing application rather than a library. The genuine gaps in our stack were exactly three: a Solana client, Solana type codecs, and a parameter optimizer.

---

## 1. Essential repositories to integrate (A)

| Repo | Why it earns its place | Install (proposed pin) | Integration location |
|---|---|---|---|
| **michaelhly/solana-py** (MIT, v0.40.0, actively maintained) | The Solana SDK for Python — the one real hole in our stack. Async RPC client built for asyncio/httpx. Everything on-chain starts here. | `pip install solana==0.40.0` | `ingestion/solana_rpc.py` — a **read-only** adapter (no keypair loading, no signing methods exposed) consumed by `intelligence/` |
| **kevinheavey/solders** (Apache-2.0, 0.29.0) | Rust-speed Solana types and instruction/account decoders for Python. Arrives as a solana-py dependency anyway; direct use is what makes pump.fun transaction/account parsing fast enough. | `pip install solders==0.29.0` | `ingestion/` decoding helpers; `intelligence/` pump.fun account-state parsing |
| **optuna/optuna** (MIT, v5.1.0) | Parameter/weight optimization with native SQLAlchemy+SQLite storage — the same database we already run. Fills the tuning gap for scoring weights and strategy parameters; nothing installed does this. | `pip install optuna==5.1.0` | `scoring/optimizer.py`; `backtesting/tuning.py`; studies stored in the project SQLite DB |

Tests that would confirm each integration:
- `tests/test_solana_rpc_adapter.py` — mocked-RPC unit tests for the adapter surface (and an assertion that no signing/keypair API is reachable through it); one opt-in live test against the public endpoint fetching a known slot/account.
- `tests/test_instruction_decoding.py` — golden fixtures: recorded pump.fun transactions (base64 captured once, stored as fixtures) decode to the expected instruction types, mint, and amounts.
- `tests/test_optimizer_smoke.py` — a 10-trial Optuna study over a toy objective completes and persists to a temp SQLite DB.

## 2. Useful repositories / services to integrate (B)

| Item | Why | Install / access | Integration location |
|---|---|---|---|
| **Helius API** via REST (helius-labs/helius-sdk, MIT, is the TS reference — we do **not** install it) | Enhanced/parsed transactions and DAS data as a cross-check on our own parser, plus a better free RPC tier than the public endpoint. Free plan with API key; paid plans not used. | No package — httpx (already installed). Key in env var only | `ingestion/helius_adapter.py` |
| **Jupiter API** via REST (jup-ag/jupiter-swap-api-client repo itself is D: Rust + no license) | Swap quotes and realistic paper-fill prices for graduated tokens; Jupiter aggregates PumpSwap/Raydium so we don't need the Raydium SDK. Verified free: keyless 0.5 req/s, free key 1 req/s, unlimited credits, execute endpoints 0 credits on all plans. | No package — httpx. Optional free key in env var | `execution/jupiter_adapter.py` (quotes only; paper engine signs nothing) |
| **mlflow/mlflow** (Apache-2.0, v3.18.0) — **deferred** | The standard experiment tracker; spec Section G says use it rather than reinventing run logging. Deferred because its dependency tree is heavy relative to day-one backtest volume. | `pip install mlflow==3.18.0` (when adopted) | `analytics/experiment_log.py`, SQLite backend, localhost-only if the UI is ever run |
| **coingecko/skills** (MIT) | Not code: an agent skill that keeps the *developer's* agent current on the CoinGecko/GeckoTerminal APIs. Runtime value = those free REST APIs as a market-data fallback. | `npx skills add coingecko/skills` (agent level only) | Agent skills dir; optional `ingestion/coingecko_adapter.py` (httpx) |
| **pump-fun/pump-public-docs** (no license — read-only) | The platform's own documentation: program IDs, bonding-curve and PumpSwap references. The authoritative spec our parser is written against. | None — read online | Reference cited from `ingestion/` and `intelligence/` code comments; never vendored (unlicensed) |

Tests: `tests/test_helius_adapter.py`, `tests/test_jupiter_adapter.py`, `tests/test_coingecko_adapter.py` — all mocked-HTTP contract tests (recorded response fixtures, rate-limit/backoff behaviour, schema assertions), plus opt-in live smoke tests behind an env flag. MLflow, when adopted: `tests/test_experiment_log.py` (log a run to a temp SQLite backend, read it back).

## 3. Experimental repositories to test (C) — none adopted, each with its blocker

| Repo | Blocker / condition |
|---|---|
| rpcpool/yellowstone-grpc (AGPL-3.0) | The right streaming technology with no free endpoint: providers charge, self-hosting needs a validator. Revisit only if free Yellowstone access appears. Public RPC websockets are the $0 stand-in. |
| helius-labs/laserstream-sdk (MIT) | Same streaming role, but Laserstream is a paid Helius product. Strictly behind yellowstone-grpc in line. |
| chainstacklabs/pumpfun-bonkfun-bot (Apache-2.0) | **Read-only reference, never run.** Legitimate vendor, actively maintained, best open cross-check for pump.fun/PumpSwap instruction math — but it is a live-trading bot that takes a private key. Anything learned is re-implemented in our parser, never imported. |
| TauricResearch/TradingAgents (Apache-2.0) | Design patterns for multi-agent analysis (analyst/debate/risk roles → our `auditor/`), but running it needs paid LLM APIs and the codebase has moved to TypeScript. Patterns, not code. |
| virattt/ai-hedge-fund (MIT) | Same pattern value, weaker domain fit (equities/fundamentals). Reading reference only. |
| google-research/timesfm (Apache-2.0) | One isolated offline trial on graduated-token series at most. PyTorch adds ~2 GB+, CPU inference is slow, and manipulated micro-cap series are a poor match for a general forecaster. scikit-learn stays primary. Isolated venv only — never in main requirements. |
| LuxAlgo/Vela (Apache-2.0) | Good web charting library, but Plotly + our frontend already cover charting. Only if a future frontend rewrite needs live candlesticks Plotly can't do. |
| pump-fun/pump-fun-skills (no license) | Official agent skills from pump.fun. HOLD: do not enable until the skill files are line-reviewed; unlicensed. |

## 4. Repositories that should not be used

**E — Rejected:**
- **nansen-ai/nansen-cli** (verified official repo, MIT code, v2.7.0, actively maintained) — rejected on **cost and scope**, not quality. Its README is explicit: every research call is paid via a Nansen plan's credits, x402 pay-per-call from a funded USDC wallet, or MPP pay-per-call. There is no free data tier, which breaks the $0 rule (Section E is written for exactly this case: free code ≠ free data). It also bundles wallet creation/storage and live DEX trade execution — a surface a paper-trading-only project must not carry. Do not install it "just for the free commands"; the trading code ships in the same binary. Its smart-money *concepts* get re-implemented in `intelligence/` against free on-chain data.
- **zldp2002/solana-pumpfun-bot** — **confirmed wallet-stealing malware** (SlowMist, July 2025). Malicious dependency (`crypto-layout-utils`; forks used `bs58-encrypt-utils`) scanned for wallet/key files and exfiltrated them; fake forks/stars manufactured trust. Blocklisted. Standing rule adopted: unknown pump.fun/Solana bot repos are E by default, and dependency lists get audited before READMEs.

**D — Unnecessary (each duplicates something we already have, or can't serve this project):**
- solana-foundation/solana-web3.js — excellent, but TypeScript; solana-py is the same SDK in our language. (Its Dec 2024 npm backdoor incident — v1.95.6/1.95.7 — is recorded in the security audit as our pinning-policy lesson.)
- anza-xyz/solana-sdk — Rust validator/program SDK; solders already exposes that layer to Python.
- jup-ag/jupiter-swap-api-client — Rust and **unlicensed**; the valuable part (the API) is adopted via REST instead.
- raydium-io/raydium-sdk-V2 — TypeScript + **GPL-3.0**, and Jupiter already aggregates Raydium quotes. (raydium-sdk-v1 is archived.)
- hummingbot/hummingbot — a whole competing trading framework; adopting it replaces our `strategies/`+`execution/` instead of filling a gap, with a huge dependency tree.
- freqtrade/freqtrade — CEX-candle backtester; bonding-curve event streams don't fit its data model, it duplicates our backtesting, and it's **GPL-3.0**. Optuna covers its hyperopt role.
- microsoft/qlib — equity-factor platform duplicating pandas + scikit-learn in a domain far from memecoin events.
- ranaroussi/yfinance — Yahoo Finance equities data. There are no pump.fun tokens on Yahoo Finance. Lowest relevance in the set (1/10).
- grafana/grafana — duplicates our dashboard, adds a heavy always-on service, **AGPL-3.0**.
- prometheus/prometheus — a metrics server for a single-process app that needs a `/health` endpoint and logs, not a TSDB.
- LuxAlgo/PineTS — **AGPL-3.0** Pine Script runtime; nothing here consumes Pine, and LuxAlgo's actual premium indicators are closed-source and not in any repo.

## 5. Free data providers vs paid (Section E ledger)

**Free end-to-end (adopted):** Solana public RPC (rate-limited; via solana-py) · Jupiter API free tier (0.5 req/s keyless, 1 req/s with free key, unlimited credits) · CoinGecko free key tier + free GeckoTerminal DEX API · on-chain pump.fun/PumpSwap state via RPC (the primary source).
**Free but capped (adopted with caching/backoff):** Helius API free plan (key required; exact current limits not re-verified this pass).
**Free code, paid data (not adopted):** Nansen API (credits/x402/MPP only) · Helius Laserstream · Yellowstone gRPC endpoints (paid providers or self-hosted validator) · hosted LLM APIs assumed by TradingAgents/ai-hedge-fund.

## 6. Exact install commands for the approved set

Nothing below has been run. Proposed additions to `requirements.txt` when Garret approves the build step:

```bash
# A — essential (the only new runtime dependencies this research approves)
pip install solana==0.40.0 solders==0.29.0 optuna==5.1.0

# B — deferred, only when backtest volume justifies it
pip install mlflow==3.18.0

# B — services: no installs. Helius/Jupiter/CoinGecko are REST via the already-installed httpx.
# B — dev workflow only (agent skill, not project code):
npx skills add coingecko/skills
```

Everything in Sections 3–4 gets **no** install command, deliberately.

## 7. Bottom line

Three small permissive Python packages (one of which arrives as a dependency of another), three free REST APIs used through a library we already have, one deferred experiment tracker, and a documentation repo to build the parser against. That is the entire genuine yield of a 28-repo sweep — the famous names mostly failed on duplication, language, copyleft, or the free-code/paid-data trap, and the one repo purpose-built for this exact niche that *looked* ideal (the "solana-pumpfun-bot" pattern) is the niche's known malware. The registry files keep the evidence so none of this has to be re-litigated per feature: check the registry first (Section G), and anything not in it gets this same evaluation before it gets a hearing.

*Report date: 2026-11-24. All repository facts are GitHub API values as of that date; free-tier terms are provider-published values as of that date and change often — re-verify before building on any of them.*
