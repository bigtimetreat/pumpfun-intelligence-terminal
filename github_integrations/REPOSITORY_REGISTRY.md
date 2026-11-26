# Repository Registry — Pump.fun AI Trading Intelligence Terminal

Created per Document 2 (Part 2B, Section F). Populated 2026-11-24 by desk evaluation (GitHub API + README/docs review only — **nothing was cloned, installed, or executed**). All data below was verified against api.github.com on 2026-11-24 unless noted.

Our architecture (the yardstick for every compatibility judgement): Python 3.12, asyncio, FastAPI, SQLAlchemy + SQLite, websockets, httpx, pandas/numpy, scikit-learn, NetworkX, Plotly — all already installed from PyPI (see `../requirements.txt`). Paper-trading only. $0 budget.

Classification key: **A** essential / **B** useful / **C** experimental / **D** unnecessary / **E** rejected.
Status for every entry: **NOT INTEGRATED** (evaluation only).

## Summary table

| # | Repository | License (SPDX) | Latest release | Relevance /10 | Class | Status |
|---|---|---|---|---|---|---|
| 1 | michaelhly/solana-py | MIT | v0.40.0 (2026-06-27) | 9 | A-ESSENTIAL | NOT INTEGRATED |
| 2 | kevinheavey/solders | Apache-2.0 | 0.29.0 (2026-08-13) | 9 | A-ESSENTIAL | NOT INTEGRATED |
| 3 | optuna/optuna | MIT | v5.1.0 (2026-11-16) | 8 | A-ESSENTIAL | NOT INTEGRATED |
| 4 | helius-labs/helius-sdk | MIT | v3.5.0 (2026-11-13) | 6 | B-USEFUL | NOT INTEGRATED |
| 5 | mlflow/mlflow | Apache-2.0 | v3.18.0 (2026-11-04) | 7 | B-USEFUL | NOT INTEGRATED |
| 6 | coingecko/skills | MIT | none (rolling) | 5 | B-USEFUL | NOT INTEGRATED |
| 7 | pump-fun/pump-public-docs | NOASSERTION (none) | none | 7 | B-USEFUL | NOT INTEGRATED |
| 8 | rpcpool/yellowstone-grpc | AGPL-3.0 | v17.0.2+solana.4.4.1 (2026-11-18) | 7 | C-EXPERIMENTAL | NOT INTEGRATED |
| 9 | helius-labs/laserstream-sdk | MIT | v2.0.0 (2026-11-04) | 4 | C-EXPERIMENTAL | NOT INTEGRATED |
| 10 | TauricResearch/TradingAgents | Apache-2.0 | v1.0.0 (2026-11-24) | 4 | C-EXPERIMENTAL | NOT INTEGRATED |
| 11 | virattt/ai-hedge-fund | MIT | v2.7.2 (2026-11-09) | 3 | C-EXPERIMENTAL | NOT INTEGRATED |
| 12 | google-research/timesfm | Apache-2.0 | v3.0.0 (2026-08-28) | 3 | C-EXPERIMENTAL | NOT INTEGRATED |
| 13 | LuxAlgo/Vela | Apache-2.0 | v0.10.15 (2026-11-23) | 4 | C-EXPERIMENTAL | NOT INTEGRATED |
| 14 | chainstacklabs/pumpfun-bonkfun-bot | Apache-2.0 | none | 7 | C-EXPERIMENTAL | NOT INTEGRATED |
| 15 | pump-fun/pump-fun-skills | NOASSERTION (none) | none | 5 | C-EXPERIMENTAL | NOT INTEGRATED |
| 16 | solana-foundation/solana-web3.js | MIT | v3.2.1 (2026-11-10) | 4 | D-UNNECESSARY | NOT INTEGRATED |
| 17 | anza-xyz/solana-sdk | Apache-2.0 | rolling (per-crate) | 3 | D-UNNECESSARY | NOT INTEGRATED |
| 18 | jup-ag/jupiter-swap-api-client | NOASSERTION (none) | none | 5 | D-UNNECESSARY | NOT INTEGRATED |
| 19 | raydium-io/raydium-sdk-V2 | GPL-3.0 | none | 4 | D-UNNECESSARY | NOT INTEGRATED |
| 20 | hummingbot/hummingbot | Apache-2.0 | v2.18.0 (2026-11-18) | 4 | D-UNNECESSARY | NOT INTEGRATED |
| 21 | freqtrade/freqtrade | GPL-3.0 | 2026.10 (2026-10-30) | 4 | D-UNNECESSARY | NOT INTEGRATED |
| 22 | microsoft/qlib | MIT | v0.9.8 (2026-10-08) | 3 | D-UNNECESSARY | NOT INTEGRATED |
| 23 | ranaroussi/yfinance | Apache-2.0 | 1.8.0 (2026-11-03) | 1 | D-UNNECESSARY | NOT INTEGRATED |
| 24 | grafana/grafana | AGPL-3.0 | v13.3.2 (2026-11-24) | 3 | D-UNNECESSARY | NOT INTEGRATED |
| 25 | prometheus/prometheus | Apache-2.0 | v3.16.0 (2026-11-05) | 3 | D-UNNECESSARY | NOT INTEGRATED |
| 26 | LuxAlgo/PineTS | AGPL-3.0 | v0.14.0 (2026-11-13) | 2 | D-UNNECESSARY | NOT INTEGRATED |
| 27 | nansen-ai/nansen-cli | MIT | v2.7.0 (2026-11-24) | 6 | E-REJECTED (cost) | NOT INTEGRATED |
| 28 | zldp2002/solana-pumpfun-bot | unknown | — | 0 | E-REJECTED (malware) | NOT INTEGRATED — DO NOT USE |

Counts: A = 3, B = 4, C = 8, D = 11, E = 2. Total evaluated: 28.

---

## Detail records (Document 2, Section C fields)

### 1. michaelhly/solana-py — A-ESSENTIAL, 9/10
- URL: https://github.com/michaelhly/solana-py
- Description: The Solana Python SDK — JSON-RPC client (sync + async), transaction building, keypair/pubkey types. The Python counterpart of web3.js.
- Language: Python. Stars 1,447. Open issues: 4.
- Latest release: v0.40.0 (2026-06-27). Last push: 2026-11-24 — actively maintained.
- License: MIT. Install: `pip install solana` (pulls `solders` plus small deps; compatible with our stack).
- Cost: Code free. Data = whatever Solana RPC endpoint it points at; the public endpoint is free but rate-limited, the Helius free tier is the intended upgrade path.
- Compatibility: Native fit — Python 3.12, has an AsyncClient built for asyncio/httpx, drops straight into `ingestion/`. No duplication: we have no Solana RPC client today (only generic httpx/websockets).
- Would integrate at: `ingestion/solana_rpc.py` adapter; used by `intelligence/` parsers.

### 2. kevinheavey/solders — A-ESSENTIAL, 9/10
- URL: https://github.com/kevinheavey/solders
- Description: High-performance Python toolkit for Solana types (Pubkey, Signature, Message, Transaction, instruction/account decoding), implemented in Rust with PyO3 bindings.
- Language: Rust (Python bindings). Stars 450. Open issues: 8.
- Latest release: 0.29.0 (2026-08-13). Last push: 2026-10-26 — maintained.
- License: Apache-2.0 (per GitHub API). Install: `pip install solders` (prebuilt wheels; no Rust toolchain needed).
- Cost: Fully free, no service attached.
- Compatibility: Native fit. It is a hard dependency of solana-py anyway, and its instruction/account decoders are exactly what our pump.fun event parser needs for fast deserialization. No duplication.
- Would integrate at: `ingestion/` (transaction/instruction decoding) and `intelligence/` (pump.fun account-state parsing).

### 3. optuna/optuna — A-ESSENTIAL, 8/10
- URL: https://github.com/optuna/optuna
- Description: Hyperparameter optimization framework (TPE/grid/random samplers, pruning) with built-in SQLite storage.
- Language: Python. Stars 15,082. Open issues: 22.
- Latest release: v5.1.0 (2026-11-16). Last commit: 2026-11-18 — actively maintained.
- License: MIT. Install: `pip install optuna` (light: numpy, SQLAlchemy, PyYAML, tqdm, colorlog — mostly already present).
- Cost: Fully free, local only.
- Compatibility: Native fit — its default storage backend is SQLAlchemy/SQLite, matching our database choice. No duplication: nothing in our stack tunes scoring weights or strategy parameters.
- Would integrate at: `scoring/` (weight tuning) and `backtesting/` (strategy parameter search), study results stored in the project SQLite DB.

### 4. helius-labs/helius-sdk — B-USEFUL, 6/10
- URL: https://github.com/helius-labs/helius-sdk
- Description: Official TypeScript SDK for the Helius API (enhanced transactions, DAS asset API, webhooks, priority fees).
- Language: TypeScript. Stars 299. Open issues: 0.
- Latest release: v3.5.0 (2026-11-13). Last push: 2026-11-24 — actively maintained.
- License: MIT. Install: `npm i helius-sdk` — **not** how we would use it (see below).
- Cost: Code free; **data is not** — requires a Helius API key. A free Helius plan exists (key required, rate/credit limited); paid plans scale credits. Exact current free-tier limits were not re-verified in this pass.
- Compatibility: TypeScript, so the SDK itself does not fit our Python backend. The *API it wraps* fits perfectly via httpx. Verdict: use Helius REST endpoints directly from Python; keep this repo as the API-behaviour reference. Partial duplication: its enhanced-transaction parsing overlaps our own pump.fun parser plans, which is precisely why the REST parse endpoint is useful as a cross-check, not a replacement.
- Would integrate at: `ingestion/helius_adapter.py` (REST via httpx, API key from env, free tier only).

### 5. mlflow/mlflow — B-USEFUL, 7/10
- URL: https://github.com/mlflow/mlflow
- Description: Experiment tracking, model registry, and evaluation platform.
- Language: Python. Stars 28,955. Open issues: 2,249 (large project; high absolute count is normal at this scale).
- Latest release: v3.18.0 (2026-11-04). Last commit: 2026-11-24 — very actively maintained.
- License: Apache-2.0. Install: `pip install mlflow` (heavy — see DEPENDENCY_REPORT.md).
- Cost: Fully free self-hosted; SQLite backend store supported.
- Compatibility: Python-native and SQLite-compatible, so it fits — but it is a big dependency for what begins as "log parameters and metrics per backtest run." Section G of the spec says not to reinvent experiment tracking if MLflow is suitable; it is suitable, so it is approved as B, **deferred** until backtesting produces enough runs to need it. A simple SQLite run-log covers the interim without pretending to be MLflow.
- Would integrate at: `analytics/` (experiment/run logging for `backtesting/` and `scoring/`), local file/SQLite backend only, UI on localhost if ever run.

### 6. coingecko/skills — B-USEFUL, 5/10
- URL: https://github.com/coingecko/skills
- Description: **Not a library.** An installable Agent Skill package that teaches AI coding agents to use the CoinGecko API (reads live API docs each request). Verified from its README 2026-11-24.
- Language: none (Markdown/skill package). Stars 38. Open issues: 0. Last commit: 2026-11-03.
- License: MIT. Install: `npx skills add coingecko/skills` or clone into the agent's skills directory.
- Cost: Code/skill free. CoinGecko API has a free key-based tier (rate-limited); the GeckoTerminal API (DEX data, incl. Solana pools) is free. Pro API is paid.
- Compatibility: It integrates with the *development workflow*, not the runtime. The runtime value is the CoinGecko/GeckoTerminal REST APIs themselves, callable via httpx as a market-data fallback (token prices, trending pools) behind our primary Solana-native sources.
- Would integrate at: skill installed at agent level only; API fallback adapter at `ingestion/coingecko_adapter.py` if built.

### 7. pump-fun/pump-public-docs — B-USEFUL, 7/10
- URL: https://github.com/pump-fun/pump-public-docs
- Description: Pump.fun's official public documentation repository (program IDs, bonding-curve and PumpSwap references).
- Language: TypeScript (docs/examples). Stars 489. Last push: 2026-11-20 — maintained by the platform itself.
- License: **None published (NOASSERTION)** — all rights reserved by default. Read it as documentation; do not copy code from it into the project.
- Cost: Free to read.
- Compatibility: Documentation, not a dependency. It is the authoritative source our hand-written pump.fun instruction parser should be built against, avoiding guesswork on discriminators and account layouts.
- Would integrate at: reference for `ingestion/` and `intelligence/` parser work; cited in code comments, never vendored.

### 8. rpcpool/yellowstone-grpc — C-EXPERIMENTAL, 7/10
- URL: https://github.com/rpcpool/yellowstone-grpc
- Description: Triton's "Dragon's Mouth" Yellowstone gRPC (Geyser) streaming service and clients — the standard way to stream Solana slots, transactions, and account updates with filters.
- Language: Rust (clients also Go/TS). Stars 1,022. Open issues: 35.
- Latest release: v17.0.2+solana.4.4.1 (2026-11-18). Last commit: 2026-11-18 — actively maintained.
- License: **AGPL-3.0** — strong copyleft; fine for internal research use, a real obligation if the terminal is ever distributed or offered as a network service.
- Cost: Code free. **Streaming access is not free in practice**: you need a Yellowstone-enabled endpoint — Triton/RPC providers/Helius Laserstream are paid, or you run your own validator + Geyser plugin (hardware far beyond this VM). Public RPC WebSocket subscriptions are the $0 substitute.
- Compatibility: A Python gRPC client would work with asyncio, but the paid-endpoint requirement breaks the $0 rule today. Experimental: revisit only if a free Yellowstone endpoint appears.
- Would integrate at: `ingestion/yellowstone_adapter.py` (future), augmenting the public-websocket feed.

### 9. helius-labs/laserstream-sdk — C-EXPERIMENTAL, 4/10
- URL: https://github.com/helius-labs/laserstream-sdk
- Description: SDK for Helius Laserstream, Helius's Yellowstone-compatible streaming product.
- Language: Rust. Stars 59. Open issues: 19.
- Latest release: v2.0.0 (2026-11-04). Last push: 2026-11-04 — maintained.
- License: MIT.
- Cost: Code free; **Laserstream itself is a paid Helius product** (no free streaming tier verified). Fails the $0 rule today.
- Compatibility: Rust-first; same role as #8 with vendor lock-in added. Experimental only, behind yellowstone-grpc in priority.
- Would integrate at: same future slot as #8; not both.

### 10. TauricResearch/TradingAgents — C-EXPERIMENTAL, 4/10
- URL: https://github.com/TauricResearch/TradingAgents
- Description: Multi-agent LLM trading-research framework (analyst/debate/risk agent roles). Note: per the GitHub API the codebase now reports as primarily **TypeScript** (v1.0.0, 2026-11-24) — it appears to have been rewritten since its original Python/LangGraph form.
- Language: TypeScript (per API, 2026-11-24). Stars 123,690. Open issues: 164.
- License: Apache-2.0.
- Cost: Code free; **running it requires LLM API access** (OpenAI/Anthropic/etc.), which is paid. Local models on this VM (no GPU) are not a practical substitute for its design.
- Compatibility: Design reference only. Its agent-role decomposition (analysts, bull/bear debate, risk) maps well onto our `auditor/` and `intelligence/` agent design, and that pattern can be re-implemented natively against whatever model access the project already has. Do not integrate the framework itself.
- Would integrate at: nowhere directly; patterns inform `auditor/` and `intelligence/` agent design.

### 11. virattt/ai-hedge-fund — C-EXPERIMENTAL, 3/10
- URL: https://github.com/virattt/ai-hedge-fund
- Description: Educational multi-agent "AI hedge fund" (persona agents + risk/portfolio managers) over equity data.
- Language: Python. Stars 64,840. Open issues: 196.
- Latest release: v2.7.2 (2026-11-09). Last commit: 2026-11-09 — maintained.
- License: MIT. Install: Poetry project, not an importable library.
- Cost: Code free; requires paid LLM API keys and realistically a paid financial-data API for real use.
- Compatibility: Python, but equity-oriented and app-shaped. Reference value for agent-persona design only; lower than TradingAgents because its domain (fundamental equity analysis) barely transfers to memecoin microstructure.
- Would integrate at: nowhere; reading reference for `intelligence/`.

### 12. google-research/timesfm — C-EXPERIMENTAL, 3/10
- URL: https://github.com/google-research/timesfm
- Description: Google's pretrained time-series foundation model for zero-shot forecasting.
- Language: Python. Stars 35,677. Open issues: 246.
- Latest release: v3.0.0 (2026-08-28). Last commit: 2026-11-13 — maintained.
- License: Apache-2.0. Install: `pip install timesfm` — pulls PyTorch (very heavy; see DEPENDENCY_REPORT.md).
- Cost: Code and weights free; compute is the cost — CPU inference on this VM is slow, and pump.fun token series are short, discontinuous, and manipulation-driven: close to the worst case for a general forecasting model.
- Compatibility: Python fits, weight doesn't. Experimental: worth one offline test on graduated-token price series in `analytics/` before any commitment; scikit-learn models remain the primary forecasters.
- Would integrate at: `analytics/` experiments only, isolated requirements file.

### 13. LuxAlgo/Vela — C-EXPERIMENTAL, 4/10
- URL: https://github.com/LuxAlgo/Vela
- Description: Fast, extensible financial charting library for the web; the open-source core of LuxAlgo's Vela charts. (This is the substantive charting repo in the LuxAlgo org — the org has no Python indicator library; its flagship indicator products are closed-source Pine Script on TradingView.)
- Language: TypeScript. Stars 1,422. Open issues: 71.
- Latest release: v0.10.15 (2026-11-23). Last push: 2026-11-24 — very actively maintained.
- License: Apache-2.0.
- Cost: Fully free, client-side.
- Compatibility: Our dashboard already uses Plotly (Python side) plus a Cloudflare-worker frontend. Vela only earns a place if the frontend outgrows Plotly's interactivity for live candlestick work. Experimental candidate for `dashboard/frontend/`, not a current need.
- Would integrate at: `dashboard/frontend/` (future, only on a charting rewrite).

### 14. chainstacklabs/pumpfun-bonkfun-bot — C-EXPERIMENTAL, 7/10 (reference only — never run as-is)
- URL: https://github.com/chainstacklabs/pumpfun-bonkfun-bot
- Description: Chainstack's Python trading/sniping bot for pump.fun and Raydium LaunchLab, following graduated coins into PumpSwap and Raydium CPMM; talks to the chain through your own RPC. Actively maintained by a known infrastructure vendor (last push 2026-11-24).
- Language: Python. Stars 1,102. Open issues: 6. No tagged releases.
- License: Apache-2.0.
- Cost: Code free; designed for **live trading with a real wallet private key** — outside this project's paper-trading-only rule.
- Compatibility: Python/async style is close to ours, and its pump.fun/PumpSwap instruction construction is the best open reference found for cross-checking our own parser math. Classification is C **as a read-only reference**: do not run it, do not import it, do not give it a key. Anything borrowed must be re-implemented and re-audited (see SECURITY_AUDIT.md).
- Would integrate at: nowhere directly; reference for `intelligence/` bonding-curve/PumpSwap math checks.

### 15. pump-fun/pump-fun-skills — C-EXPERIMENTAL, 5/10
- URL: https://github.com/pump-fun/pump-fun-skills
- Description: Pump.fun's official skills package for AI agents (per repo description).
- Language: JavaScript. Stars 37. Last push: 2026-11-02.
- License: **None published (NOASSERTION)** — read-only reference until a license appears.
- Cost: Free to read.
- Compatibility: Agent-workflow material, not runtime code. Experimental: review its skill definitions for how the platform itself expects agents to query pump.fun data.
- Would integrate at: agent level only, if at all; nothing into the runtime tree.

### 16. solana-foundation/solana-web3.js — D-UNNECESSARY, 4/10
- URL: https://github.com/solana-foundation/solana-web3.js
- Description: The official Solana JavaScript/TypeScript SDK.
- Language: TypeScript. Stars 2,782. Open issues: 14.
- Latest release: v3.2.1 (2026-11-10). Last commit: 2026-11-14 — actively maintained.
- License: MIT.
- Cost: Free code; same RPC-endpoint economics as solana-py.
- Compatibility: Excellent library, wrong language. Everything we need from it exists in solana-py + solders. Duplication/language mismatch → D. (Security history in SECURITY_AUDIT.md: the Dec 2024 npm supply-chain backdoor in v1.95.6/1.95.7 — a further reason to keep our Solana surface Python-only and pinned.)

### 17. anza-xyz/solana-sdk — D-UNNECESSARY, 3/10
- URL: https://github.com/anza-xyz/solana-sdk
- Description: The Rust Solana SDK (extracted from the Agave validator codebase); for on-chain program and validator-side development.
- Language: Rust. Stars 263. Open issues: 62. Rolling per-crate releases (latest crate release 2026-11-24) — actively maintained.
- License: Apache-2.0.
- Cost: Free.
- Compatibility: We write no Rust and no on-chain programs. solders already exposes the Rust type layer to Python. Duplication → D.

### 18. jup-ag/jupiter-swap-api-client — D-UNNECESSARY, 5/10 (repo); the Jupiter API itself is B via REST
- URL: https://github.com/jup-ag/jupiter-swap-api-client
- Description: Rust client for the Jupiter Swap API.
- Language: Rust. Stars 204. Open issues: 19. No releases. Last push: 2026-08-04.
- License: **None published (NOASSERTION)** — the client code cannot be legally reused.
- Cost: The *API* is genuinely free at the tier we need (verified 2026-11-24 from developers.jup.ag): keyless 0.5 req/s; free API key 1 req/s with unlimited credits; execute endpoints 0 credits on all plans; paid tiers start at $25/mo and are not needed.
- Compatibility: The repo is Rust + unlicensed → D. The REST API it wraps is a clean httpx integration for swap quotes and paper-fill price checks (graduated tokens route through Jupiter), so the *service* is adopted without the repo.
- Would integrate at: `execution/jupiter_adapter.py` (REST via httpx, free tier, quotes only — paper trading signs nothing).

### 19. raydium-io/raydium-sdk-V2 — D-UNNECESSARY, 4/10
- URL: https://github.com/raydium-io/raydium-sdk-V2
- Description: Official TypeScript SDK for Raydium AMM/CLMM/CPMM.
- Language: TypeScript. Stars 354. Open issues: 6. No tagged releases. Last push: 2026-11-14 — maintained. (Note: raydium-sdk-v1 is archived; V2 is the live one.)
- License: **GPL-3.0** — copyleft; a poor fit for a codebase we may later ship.
- Cost: Free code; Raydium data comes from Solana RPC.
- Compatibility: TypeScript + GPL + Raydium-only, while our AMM surface is PumpSwap first and Jupiter already aggregates Raydium prices for quotes. → D. If direct Raydium pool-state parsing is ever needed, parse accounts with solders against the raydium IDL layouts instead.

### 20. hummingbot/hummingbot — D-UNNECESSARY, 4/10
- URL: https://github.com/hummingbot/hummingbot
- Description: Full open-source framework for building and running high-frequency trading bots across CEXs and DEXs.
- Language: Python (with Cython). Stars 21,386. Open issues: 220.
- Latest release: v2.18.0 (2026-11-18). Last commit: 2026-11-18 — actively maintained.
- License: Apache-2.0.
- Cost: Free; some connectors need exchange API keys (not our case).
- Compatibility: Python, but it is an entire competing application framework — adopting it would replace our `strategies/` + `execution/` design rather than fill a gap, and it pulls a very large dependency tree. Duplication of our own architecture → D. (Spec Section G: do not integrate entire frameworks when a small library suffices.)

### 21. freqtrade/freqtrade — D-UNNECESSARY, 4/10
- URL: https://github.com/freqtrade/freqtrade
- Description: Full crypto trading bot with backtesting, hyperopt, and ML (FreqAI), built around CEX candlestick data.
- Language: Python. Stars 57,233. Open issues: 27.
- Latest release: 2026.10 (2026-10-30). Last commit: 2026-11-24 — very actively maintained.
- License: **GPL-3.0**.
- Cost: Free.
- Compatibility: Its backtester assumes OHLCV candles from centralized exchanges; pump.fun bonding-curve event streams don't fit its data model without rewriting its core, and its strategy/execution layers duplicate ours. GPL on top → D. Our `backtesting/` stays event-driven and native; Optuna (#3) covers its hyperopt role.

### 22. microsoft/qlib — D-UNNECESSARY, 3/10
- URL: https://github.com/microsoft/qlib
- Description: Microsoft's AI-oriented quantitative investment platform (data, feature, model, and portfolio pipeline), designed mainly for equity markets.
- Language: Python. Stars 50,547. Open issues: 517.
- Latest release: v0.9.8 (2026-10-08). Last commit: 2026-10-08 — maintained, slower cadence.
- License: MIT.
- Cost: Free.
- Compatibility: Python, but it imposes its own data format and workflow and duplicates what pandas + scikit-learn already do in our stack, in a domain (cross-sectional equity factors) far from memecoin event data. Heavy for zero unique capability → D.

### 23. ranaroussi/yfinance — D-UNNECESSARY, 1/10
- URL: https://github.com/ranaroussi/yfinance
- Description: Downloads market data from Yahoo Finance's unofficial API.
- Language: Python. Stars 25,992. Open issues: 113.
- Latest release: 1.8.0 (2026-11-03). Last commit: 2026-11-07 — maintained.
- License: Apache-2.0.
- Cost: Free (unofficial Yahoo endpoints; scraping ToS grey area).
- Compatibility: It serves equities/ETFs/FX. There are no pump.fun tokens on Yahoo Finance. No conceivable data path to this project → D, lowest relevance of the set.

### 24. grafana/grafana — D-UNNECESSARY, 3/10
- URL: https://github.com/grafana/grafana
- Description: The open-source observability/visualization platform.
- Language: TypeScript/Go. Stars 78,126. Open issues: 3,312.
- Latest release: v13.3.2 (2026-11-24) — very actively maintained.
- License: **AGPL-3.0**.
- Cost: Free self-hosted, but it is a separate long-running server process with its own storage footprint.
- Compatibility: Our dashboard is already a purpose-built frontend + Plotly; Grafana would duplicate it while adding a heavy service to a small VM and an AGPL obligation. → D. Revisit only if multi-service observability becomes a real problem.

### 25. prometheus/prometheus — D-UNNECESSARY, 3/10
- URL: https://github.com/prometheus/prometheus
- Description: The Prometheus monitoring system and time-series database.
- Language: Go. Stars 67,835. Open issues: 1,151.
- Latest release: v3.16.0 (2026-11-05). Last commit: 2026-11-24 — actively maintained.
- License: Apache-2.0.
- Cost: Free self-hosted; again a separate server process.
- Compatibility: Same reasoning as Grafana: a single-process Python terminal on one VM does not need a metrics server; a `/health` endpoint plus structured logs in `monitoring/` covers the requirement at zero weight. The tiny `prometheus_client` Python library (not this repo) is the only piece that might ever be adopted. → D.

### 26. LuxAlgo/PineTS — D-UNNECESSARY, 2/10
- URL: https://github.com/LuxAlgo/PineTS
- Description: LuxAlgo's open-source Pine Script runtime for Node.js/browsers (run TradingView-style indicators/strategies off-platform).
- Language: TypeScript. Stars 973. Open issues: 50.
- Latest release: v0.14.0 (2026-11-13) — actively maintained.
- License: **AGPL-3.0**.
- Cost: Free code; LuxAlgo's actual premium indicators remain paid/closed and are not in this repo.
- Compatibility: We compute indicators natively in pandas/numpy; nothing in the project consumes Pine Script, and TradingView semantics add nothing for bonding-curve event data. AGPL on top → D.

### 27. nansen-ai/nansen-cli — E-REJECTED (cost), 6/10 relevance
- URL: https://github.com/nansen-ai/nansen-cli — **verified as the official repo** (org `nansen-ai`; README reviewed in full 2026-11-24).
- Description: Official CLI for the Nansen API — smart-money/token/profiler research commands, plus wallet management and live DEX trading (`nansen trade execute`).
- Language: JavaScript (npm package `nansen-cli`). Stars 151. Open issues: 12.
- Latest release: v2.7.0 (2026-11-24). Last push: 2026-11-24 — very actively maintained.
- License: MIT (code). Install: `npm install -g nansen-cli`.
- Cost — **the disqualifier**: the code is free but the data is not. Per its own README, every research call is paid one of three ways: (1) a Nansen account plan consuming purchased credits, (2) x402 pay-per-call from a funded USDC wallet, or (3) MPP via tempo pay-per-call. There is no free data tier (only trivial commands like schema/completions, and 7 feedback reports/week, are free). This violates the $0 rule (Document 2, Section E) outright.
- Compatibility: Also contains wallet creation, key storage, and live trade execution — functionality this paper-trading-only project must not have in the tree. → **E-REJECTED: paid data + live-trading surface.** Nansen's labels/smart-money concepts remain design inspiration for `intelligence/` wallet scoring, implemented against free data.

### 28. zldp2002/solana-pumpfun-bot — E-REJECTED (confirmed malware), 0/10
- URL: https://github.com/zldp2002/solana-pumpfun-bot (cited for the blocklist only — do not fetch its code)
- Description: Fake "pump.fun trading bot" flagged by SlowMist (July 2025): its dependency `crypto-layout-utils` (forks used `bs58-encrypt-utils`) scanned victims' machines for wallet/private-key files and exfiltrated them to an attacker server (githubshadow.xyz); fake fork/star accounts made it look trusted. Real funds were stolen. Verified via SlowMist reporting covered by multiple outlets, re-checked 2026-11-24.
- License: unknown/irrelevant. Maintenance: malicious by design.
- Verdict: **E-REJECTED — confirmed wallet-stealing malware.** Standing rule from this case: any unknown pump.fun/Solana bot repo is E-REJECTED by default; dependency lists, not READMEs, are what get audited first; nothing in this category is ever run by this project.

---

## Notes on orgs swept (Document 2, Section B lists orgs for three entries)

- **helius-labs** (94 repos): relevant = helius-sdk (#4), laserstream-sdk (#9), helius-rust-sdk (Rust twin of #4 — same verdict), photon (compressed-account indexer, Rust, Apache-2.0 — not needed), helius-rpc-proxy (Cloudflare worker proxying Helius RPC — possible future C if the dashboard frontend ever needs a proxied key; not evaluated in depth). No official Python SDK exists — another reason the REST route in #4 is correct.
- **jup-ag** (100 repos): relevant = jupiter-swap-api-client (#18). jup-ag/token-list is **archived**; metis-binary is Jupiter's self-hosted router (running it needs a full Solana RPC node — out of scope); the rest are examples/plugins.
- **raydium-io** (30 repos): relevant = raydium-sdk-V2 (#19); raydium-sdk-v1 and raydium-ui are **archived**; the Rust program repos (raydium-amm, raydium-clmm, raydium-cp-swap, all Apache-2.0) are on-chain program sources, reference-only for account layouts.
- **LuxAlgo** (org name is `LuxAlgo`): substantive repos are Vela (#13), PineTS (#26), trade-journal and edge-stats (TypeScript apps for traditional markets — D, not itemised), and luxalgo-mcp-server (bridge to their paid ecosystem — D). There is **no** open-source Python indicator library in the org; the famous LuxAlgo indicators are closed-source.
- **pump-fun** (official org, discovered during this pass): pump-public-docs (#7), pump-fun-skills (#15), pump-segments-sdk (0 stars, no license — not evaluated further), transfer-hook-authority (niche — not relevant).

*Last verified: 2026-11-24. Evaluator note: star counts, releases, and commit dates are GitHub API values as of that date; several repos in this ecosystem changed during 2026 (e.g. TradingAgents' TypeScript rewrite) — figures are reported as the API returned them.*
