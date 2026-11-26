# Dependency Report

Created per Document 2 (Part 2B, Section F). Populated 2026-11-24. **Nothing below has been installed.** This report records what each candidate *would* pull in, so the integration decision is made with the weight on the table. Our current stack (fastapi, uvicorn, SQLAlchemy, aiosqlite, pydantic, httpx, websockets, pandas, numpy, scikit-learn, networkx, plotly, PyYAML, pytest) is already installed and pinned in `../requirements.txt` — no evaluated repo duplicates it except where noted.

| Dependency | Pulled in by | Version pinned (proposed) | Purpose | Known vulnerabilities / weight notes | Date checked |
|---|---|---|---|---|---|
| solana | michaelhly/solana-py (A — approved) | solana==0.40.0 | Solana JSON-RPC client (async + sync) | Small tree; pulls solders + httpx-adjacent libs already present. No desk-check advisories | 2026-11-24 |
| solders | kevinheavey/solders (A — approved; also a solana-py dependency) | solders==0.29.0 | Solana types/codecs (Rust PyO3 wheels) | Prebuilt wheels — binary artifact trust rests on the maintainer/PyPI; widely used across the Solana Python ecosystem. No desk-check advisories | 2026-11-24 |
| optuna | optuna/optuna (A — approved) | optuna==5.1.0 | Hyperparameter/weight optimization | Light: alembic, colorlog, tqdm, packaging + already-present numpy/SQLAlchemy/PyYAML. No desk-check advisories | 2026-11-24 |
| mlflow (+ fluent extras) | mlflow/mlflow (B — deferred) | mlflow==3.18.0 (when adopted) | Experiment tracking | **Heavy**: pulls Flask/Gunicorn-class server stack, sqlalchemy (present), scikit-learn (present), plus dozens of transitive packages; historically the tracking server has had serious CVEs (path traversal, pre-3.x era) — pin current, localhost-only, or use library-only mode with a SQLite backend and never run the server exposed | 2026-11-24 |
| timesfm + torch | google-research/timesfm (C — experiment only, isolated env) | not pinned (do not add to main requirements) | Zero-shot forecasting | **Very heavy**: PyTorch CPU wheels are ~2 GB+; would dominate this VM's disk/RAM budget. Must live in a separate venv/requirements file if ever tested | 2026-11-24 |
| grpcio + protobuf (client only) | rpcpool/yellowstone-grpc (C — future, if a free endpoint appears) | not pinned | gRPC client for Yellowstone streaming | Moderate; generated stubs come from the yellowstone-grpc repo's proto definitions. Blocked on endpoint cost, not dependencies | 2026-11-24 |
| (none — REST via existing httpx) | Helius API, Jupiter API, CoinGecko/GeckoTerminal (B services) | n/a | Provider access without any vendor SDK | Zero new dependencies — a deliberate advantage of the REST-over-SDK decision | 2026-11-24 |
| (none — agent-level files only) | coingecko/skills, pump-fun docs/skills | n/a | Dev-workflow references | Zero runtime dependencies | 2026-11-24 |
| hummingbot full tree | hummingbot/hummingbot (D — rejected) | n/a | — | Very large: Cython extensions, dozens of exchange connectors, pandas/numpy version pressure against our pins. A reason in itself for the D verdict | 2026-11-24 |
| freqtrade full tree | freqtrade/freqtrade (D — rejected) | n/a | — | Large: ccxt, TA-Lib-class indicator deps, its own web server stack; version conflicts with our pandas/numpy pins are likely. Supports the D verdict | 2026-11-24 |
| qlib full tree | microsoft/qlib (D — rejected) | n/a | — | Moderate-heavy (mlflow among its suggested companions, its own data tooling); duplicates pandas/sklearn already present | 2026-11-24 |
| yfinance tree | ranaroussi/yfinance (D — rejected) | n/a | — | Light (requests, beautifulsoup4, curl-cffi in recent versions) — weight is fine; irrelevance is the disqualifier | 2026-11-24 |
| Grafana server / Prometheus server | grafana/grafana, prometheus/prometheus (D — rejected) | n/a | — | Not Python dependencies at all: separate long-running services with their own storage — operational weight on a small VM, not pip weight | 2026-11-24 |
| nansen-cli (npm global) | nansen-ai/nansen-cli (E — rejected) | n/a | — | npm global binary bundling wallet + live-trading code; rejected on cost/security-scope grounds before dependency analysis matters | 2026-11-24 |
| crypto-layout-utils / bs58-encrypt-utils | zldp2002/solana-pumpfun-bot (E — malware) | NEVER | — | **Confirmed malicious packages** (SlowMist, July 2025): filesystem scan for wallet/key files + exfiltration. Named here so any future dependency list containing them is an automatic hard stop | 2026-11-24 |

## Net dependency impact of the approved set
- Approved now (A): **+3 pip packages** (solana, solders, optuna), all permissively licensed, all small, two of them effectively one install (`solana` pulls `solders`).
- Approved deferred (B): mlflow only when backtest volume justifies it; the three B *services* (Helius/Jupiter/CoinGecko) add **zero** packages (httpx is already installed).
- Everything else adds weight, copyleft, paid data, or live-trading surface — and is not adopted.
