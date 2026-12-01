# CDX-004A-R2 — Execution and safety contract probe

**Outcome.** The probe corroborated the BONK mint and decimals, selected a quoted BONK/WSOL pool, and obtained no-taker Jupiter BUY and SELL quotes. Neither route used the selected pool. Both responses omitted expiry, and the Shield payload remains unavailable. Independent review is the next gate.

**VERIFIED.** [CGPT-004A-R2](../../chatgpt/directives/CGPT-004A-R2_execution_safety_probe.md), Class A. Clean local and remote `dev_3` matched `80adb9f37df8748225b6f9fe08b40ad08109fc3e` before the run. The adaptive implementation remains `a2491e44041c44cdae1c12541158b7a20db6bc28`. The operator approved eight attempts, zero retries, and report-only publication. This report is the sole repository change.

**VERIFIED.** The standalone probe compiled and passed its offline configuration preflight. It confirmed paper mode and used the Jupiter and Helius keys from the ignored, untracked local `.env`. The single network run began `2026-12-01T02:02:40Z` via `env -i PATH=/usr/bin:/bin python3 -I /tmp/chibi-cdx004a-r2.py` (SHA-256 `1bc011bab5cd73c14e99d9c1be662e8e5c42832fa6e391722b34ee18283cd013`). The transport enforced a host/path/method allowlist, certificate validation, an eight-second socket timeout, a 2 MB response cap, zero redirects and zero retries. Output was limited to sanitized fields. No wallet, transaction signing or execution, database, or service was used.

## Requests

| # | Contract | OBSERVED |
| --- | --- | --- |
| 1 | Jupiter `GET /tokens/v2/search` with exact mint | HTTP 200. One result and one exact `id` match. Integer `decimals=5`, dict `audit` with `isSus` absent. Also exposed string name and symbol and float organic score. Missing `isSus` leaves that flag unknown. |
| 2 | DexScreener `GET /token-pairs/v1/solana/{mint}` | HTTP 200. Seventeen of 30 rows qualified. Exactly 13 failed the WSOL quote mint predicate. All 30 passed Solana chain, exact base mint, 32-byte pool identifier, DEX identifier syntax, positive finite native price and positive finite USD liquidity predicates. |
| 3 | Jupiter `GET /swap/v2/order`, no taker, WSOL → BONK | HTTP 200. Matching mints and input, positive output. Details below. |
| 4 | Same Order endpoint, no taker, BONK → WSOL, sized to BUY output | HTTP 200. Matching mints and input, positive output. Details below. |
| 5 | Helius mainnet `getBlockHeight`, confirmed, after both quotes | HTTP 200. Integer `454002113`, no JSON-RPC error. Both headroom values are unknown because both Orders omitted `lastValidBlockHeight`. |
| 6 | Jupiter `GET /ultra/v1/shield` with exact mint | HTTP 307. Same HTTPS service with a query present. The destination path fell outside the recognized Shield path patterns and was suppressed as `unrecognized`. Redirect was left unfollowed. Shield evidence is unavailable. |
| 7 | RugCheck `GET /v1/tokens/{mint}/report/summary` | HTTP 200. Object with string `tokenProgram`, integer `score` and `score_normalised`, float `lpLockedPct`, and a `risks` list of length one. The sanitized probe recorded schema and count. Severity and safety verdict remain unknown. |

**VERIFIED.** Seven of eight authorized attempts were used. The reserve was held because the Shield redirect destination was unvalidated and a second RPC height would leave Order headroom unknown. No rate limiting was observed in this sample. Account quota remains unknown.

## Pool and quote evidence

**OBSERVED.** BONK `DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263` and WSOL `So11111111111111111111111111111111111111112` matched these exact addresses in the sampled pair data. The highest-liquidity qualified row, unique by pool address in this response, was Orca `5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9` at `214317.92` USD liquidity and `2.993e-8` SOL/BONK native mark.

| Field | BUY | SELL |
| --- | --- | --- |
| Input atomic units | 100,000,000 WSOL | 333,546,120,000 BONK |
| Output atomic units | 333,546,120,000 BONK | 99,888,124 WSOL |
| Other amount threshold, output atomic units | 333,546,120,000 | 99,888,124 |
| Router and hops | `metis`, 3 | `okx`, 1 |
| BONK-facing hops on selected pool | 0 of 1 | 0 of 1 |
| Implied SOL/BONK | 2.99808614e-8 | 2.99473200e-8 |
| Difference from sampled pool mark | +0.16993% | +0.05787% |
| Slippage, bps | 0 | 0 |
| Provider `priceImpactPct` string, reported value | -0.00005074972969759621 | -0.0010680644742856952 |
| `feeBps` and `platformFee.feeBps` | 10 and 10, fee mint equals WSOL input | 10 and 10, fee mint equals WSOL output |
| Signature, prioritization, rent, lamports | 0 each | 0 each |
| Transaction | null | null |
| `expireAt` and `lastValidBlockHeight` | Absent | Absent |

**OBSERVED.** BUY route AMM keys in order were `GMCJvYGf5Ex2ARiMquaBDqU6iKM8uiEQkB8jCnoNfHpC`, `8sjV1AqBFvFuADBCQHhotaRq5DFFYSjjg1jMyVWMqXvZ`, and BONK-facing `FcG27LiEyrtnUDg4FyXytcyFy2GwpDzN6AGcn16x9L84`. SELL had one BONK-facing AMM key, `proVF4pMXVaYqmy4NjniPh4pqKNfMmsihgd4wdkCX3u`. Both Orders returned string amounts and thresholds, integer slippage and lamport fee fields, list routes, string router and `priceImpactPct`, float `priceImpact`, and an object `platformFee`.

**INFERRED.** The two sampled outputs imply a quote-to-quote shortfall of 111,876 lamports (0.000111876 SOL, 0.111876% of the starting input). These were sequential quote snapshots. Realized fill, all-in execution costs, fee inclusion or overlap, and transaction expiry remain unverified. The sampled route keys provide no evidence of execution through the selected Orca pool.

## Next gate

Independent review of the route mismatch, absent Order expiry, and unavailable Shield evidence. The minimal next design decision is whether no-taker Order can support the paper quote contract given those observations, or whether an explicitly reviewed quote contract must require verifiable pool routing and its own freshness bound. The canonical Shield endpoint still needs validation. Runtime budgets, experiment brief, full regression, lint and Gemini SDK integration remain open. Step 4B implementation, Step 4C startup and any further provider access require separate authorization.
