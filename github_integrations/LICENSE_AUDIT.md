# License Audit

Created per Document 2 (Part 2B, Section F). Populated 2026-11-24. License for every evaluated repo, taken from the GitHub API's SPDX detection (which reads the repo's LICENSE file) on 2026-11-24; README badges cross-checked where noted. Desk audit only — nothing installed.

| Repository | License (SPDX) | License verified from | Commercial-use OK | Copyleft obligations | Date checked |
|---|---|---|---|---|---|
| michaelhly/solana-py | MIT | GitHub API (LICENSE file) | Yes | None | 2026-11-24 |
| kevinheavey/solders | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| optuna/optuna | MIT | GitHub API (LICENSE file) | Yes | None | 2026-11-24 |
| helius-labs/helius-sdk | MIT | GitHub API (LICENSE file) | Yes | None | 2026-11-24 |
| mlflow/mlflow | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| coingecko/skills | MIT | GitHub API + README license section | Yes | None | 2026-11-24 |
| pump-fun/pump-public-docs | NOASSERTION (no license published) | GitHub API — no LICENSE detected | **No — all rights reserved by default** | n/a — read-only reference; do not copy code | 2026-11-24 |
| rpcpool/yellowstone-grpc | AGPL-3.0 | GitHub API (LICENSE file) | Yes, with conditions | **Strong copyleft**: derivative works and network-service use trigger source-disclosure obligations | 2026-11-24 |
| helius-labs/laserstream-sdk | MIT | GitHub API (LICENSE file) | Yes | None | 2026-11-24 |
| TauricResearch/TradingAgents | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| virattt/ai-hedge-fund | MIT | GitHub API (LICENSE file) | Yes | None | 2026-11-24 |
| google-research/timesfm | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| LuxAlgo/Vela | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| chainstacklabs/pumpfun-bonkfun-bot | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| pump-fun/pump-fun-skills | NOASSERTION (no license published) | GitHub API — no LICENSE detected | **No — all rights reserved by default** | n/a — read-only reference | 2026-11-24 |
| solana-foundation/solana-web3.js | MIT | GitHub API (LICENSE file) | Yes | None | 2026-11-24 |
| anza-xyz/solana-sdk | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| jup-ag/jupiter-swap-api-client | NOASSERTION (no license published) | GitHub API — no LICENSE detected | **No — all rights reserved by default** | n/a — do not reuse code; the Jupiter REST API is used instead | 2026-11-24 |
| raydium-io/raydium-sdk-V2 | GPL-3.0 | GitHub API (LICENSE file) | Yes, with conditions | **Copyleft**: derivative works must be GPL-3.0 | 2026-11-24 |
| hummingbot/hummingbot | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| freqtrade/freqtrade | GPL-3.0 | GitHub API (LICENSE file) | Yes, with conditions | **Copyleft**: derivative works must be GPL-3.0 | 2026-11-24 |
| microsoft/qlib | MIT | GitHub API (LICENSE file) | Yes | None | 2026-11-24 |
| ranaroussi/yfinance | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution). Separate issue: it scrapes Yahoo Finance's unofficial endpoints — Yahoo ToS, not the repo license, is the constraint | 2026-11-24 |
| grafana/grafana | AGPL-3.0 | GitHub API (LICENSE file) | Yes, with conditions | **Strong copyleft** incl. network-service source disclosure | 2026-11-24 |
| prometheus/prometheus | Apache-2.0 | GitHub API (LICENSE file) | Yes | None (notice/attribution) | 2026-11-24 |
| LuxAlgo/PineTS | AGPL-3.0 | GitHub API (LICENSE file) | Yes, with conditions | **Strong copyleft** incl. network-service source disclosure | 2026-11-24 |
| nansen-ai/nansen-cli | MIT | GitHub API + README badge | Yes (code) | None for code. **Data is governed by Nansen's paid API terms, not this license** — the license being free is exactly the Section E trap | 2026-11-24 |
| zldp2002/solana-pumpfun-bot | Unknown | Not checked in depth (malware) | Irrelevant | Irrelevant — E-REJECTED as confirmed malware | 2026-11-24 |

## Audit conclusions
- All three A-class picks (solana-py MIT, solders Apache-2.0, optuna MIT) are permissive — zero copyleft risk.
- Copyleft exposure in the candidate set: AGPL-3.0 ×3 (yellowstone-grpc, grafana, PineTS), GPL-3.0 ×2 (raydium-sdk-V2, freqtrade). None of the five is approved for integration; yellowstone-grpc is the only one that might return, and only as an external service boundary, never vendored.
- Three repos publish **no license at all** (pump-public-docs, pump-fun-skills, jupiter-swap-api-client). Default copyright applies: read, don't copy. This is a second, independent reason jupiter-swap-api-client is D even before its Rust mismatch.
