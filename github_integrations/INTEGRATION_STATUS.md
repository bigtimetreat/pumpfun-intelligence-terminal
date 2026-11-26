# Integration Status

Created per Document 2 (Part 2B, Section F). Populated 2026-11-24 after the Section C desk evaluation. **Nothing has been integrated and nothing has been installed.** Every repository below is NOT INTEGRATED; the "plan" column states where it *would* integrate per Document 2 Section D if/when Garret approves the build step.

Existing-stack note: the project's current `requirements.txt` (fastapi, uvicorn, SQLAlchemy, aiosqlite, pydantic, httpx, websockets, pandas, numpy, scikit-learn, networkx, plotly, PyYAML, pytest, pytest-asyncio) contains **none** of the evaluated GitHub projects — there is no overlap to reconcile. The evaluated repos that correspond to already-installed pip packages: **none**. (NetworkX already covers the wallet-graph role, and scikit-learn the ML role, which is why several candidates were classified D as duplications.)

| Repository | Class | Status | Integrated module (planned) | Adapter location (planned) | Version pinned (proposed) | Tests (planned) | Notes |
|---|---|---|---|---|---|---|---|
| michaelhly/solana-py | A | NOT INTEGRATED | ingestion — Solana RPC access | `ingestion/solana_rpc.py` | solana==0.40.0 | tests/test_solana_rpc_adapter.py | Read-only adapter surface only; no keypair/signing calls (see SECURITY_AUDIT) |
| kevinheavey/solders | A | NOT INTEGRATED | ingestion + intelligence — tx/instruction decoding | used inside `ingestion/` decoders and `intelligence/` parsers | solders==0.29.0 | tests/test_instruction_decoding.py | Arrives as a solana-py dependency regardless; direct use for pump.fun account decoding |
| optuna/optuna | A | NOT INTEGRATED | scoring + backtesting — parameter/weight tuning | `scoring/optimizer.py`, `backtesting/tuning.py` | optuna==5.1.0 | tests/test_optimizer_smoke.py | SQLite study storage in the project DB |
| helius-labs/helius-sdk | B | NOT INTEGRATED | ingestion — Helius REST (SDK itself not used; TS) | `ingestion/helius_adapter.py` (httpx) | n/a (REST) | tests/test_helius_adapter.py (mocked HTTP) | Free tier only; API key in env; SDK repo kept as API reference |
| mlflow/mlflow | B | NOT INTEGRATED (deferred) | analytics — experiment tracking for backtesting/scoring | `analytics/experiment_log.py` | mlflow==3.18.0 when adopted | tests/test_experiment_log.py | Deferred until backtest run volume justifies the dependency weight |
| coingecko/skills | B | NOT INTEGRATED | dev workflow (agent skill); runtime fallback via CoinGecko/GeckoTerminal REST | skill at agent level; optional `ingestion/coingecko_adapter.py` | n/a | tests/test_coingecko_adapter.py (mocked HTTP) if built | Skill teaches the agent the API; runtime use is plain httpx |
| pump-fun/pump-public-docs | B | NOT INTEGRATED | reference for ingestion/intelligence parsers | n/a (documentation) | n/a | parser golden-fixture tests cite doc sections | Unlicensed — read-only; never copy code |
| Jupiter API (service; jup-ag/jupiter-swap-api-client repo is D) | B (service) | NOT INTEGRATED | execution — paper-fill quotes for graduated tokens | `execution/jupiter_adapter.py` (httpx) | n/a (REST) | tests/test_jupiter_adapter.py (mocked HTTP) | Free tier (keyless 0.5 rps / free key 1 rps); quotes only — nothing is signed |
| rpcpool/yellowstone-grpc | C | NOT INTEGRATED | (future) ingestion streaming | `ingestion/yellowstone_adapter.py` | not pinned | — | Blocked: no free endpoint; AGPL. Revisit only if free access appears |
| helius-labs/laserstream-sdk | C | NOT INTEGRATED | (future) ingestion streaming | same slot as yellowstone | not pinned | — | Blocked: paid product |
| TauricResearch/TradingAgents | C | NOT INTEGRATED | design reference for auditor/intelligence agents | n/a | n/a | — | Patterns only; framework not adopted (paid LLM dependency) |
| virattt/ai-hedge-fund | C | NOT INTEGRATED | reading reference for intelligence/ | n/a | n/a | — | Not adopted |
| google-research/timesfm | C | NOT INTEGRATED | (possible) analytics forecasting experiment | `analytics/` experiment, isolated venv | not pinned | offline experiment script, not CI | PyTorch weight; one offline trial max before re-decision |
| LuxAlgo/Vela | C | NOT INTEGRATED | (possible) dashboard/frontend charting | `dashboard/frontend/` | not pinned | — | Only on a future charting rewrite; Plotly suffices now |
| chainstacklabs/pumpfun-bonkfun-bot | C | NOT INTEGRATED — REFERENCE ONLY | cross-check reference for intelligence/ bonding-curve & PumpSwap math | n/a — never imported, never run | n/a | our own parser tests use hand-built fixtures, not this code | Live-trading bot; private-key handling. See SECURITY_AUDIT standing rule |
| pump-fun/pump-fun-skills | C | NOT INTEGRATED — HOLD | agent-level reference | n/a | n/a | — | Do not enable until skill files are line-reviewed; unlicensed |
| solana-foundation/solana-web3.js | D | NOT INTEGRATED | — | — | — | — | Duplicated by solana-py in our language |
| anza-xyz/solana-sdk | D | NOT INTEGRATED | — | — | — | — | Rust layer already exposed via solders |
| jup-ag/jupiter-swap-api-client | D | NOT INTEGRATED | — | — | — | — | Rust + unlicensed; the API (above) is used via REST instead |
| raydium-io/raydium-sdk-V2 | D | NOT INTEGRATED | — | — | — | — | TS + GPL-3.0; Jupiter aggregates Raydium for quotes |
| hummingbot/hummingbot | D | NOT INTEGRATED | — | — | — | — | Whole-framework duplication of strategies/execution |
| freqtrade/freqtrade | D | NOT INTEGRATED | — | — | — | — | CEX-candle model + GPL-3.0; duplicates backtesting |
| microsoft/qlib | D | NOT INTEGRATED | — | — | — | — | Duplicates pandas/scikit-learn pipeline |
| ranaroussi/yfinance | D | NOT INTEGRATED | — | — | — | — | No Solana data exists in Yahoo Finance |
| grafana/grafana | D | NOT INTEGRATED | — | — | — | — | Duplicates dashboard; AGPL; separate heavy service |
| prometheus/prometheus | D | NOT INTEGRATED | — | — | — | — | No metrics-server need at single-process scale |
| LuxAlgo/PineTS | D | NOT INTEGRATED | — | — | — | — | AGPL; no Pine Script consumers in the project |
| nansen-ai/nansen-cli | E | NOT INTEGRATED — REJECTED | — | — | — | — | Paid data (no free tier) + wallet/live-trading surface. Do not install |
| zldp2002/solana-pumpfun-bot | E | NOT INTEGRATED — REJECTED, BLOCKLISTED | — | — | — | — | Confirmed wallet-stealing malware (SlowMist). Never fetch, install, or run |
