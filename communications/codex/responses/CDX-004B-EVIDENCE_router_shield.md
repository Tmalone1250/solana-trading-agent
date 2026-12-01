# CDX-004B-EVIDENCE — Router and Shield evidence

**Outcome.** Shield returned HTTP 307. Both Order samples returned Metis. Their route topology is reconstructible, and the atom counts reconcile at the source and intermediates. The terminal amounts require fee reconciliation that the samples do not fully establish. Metis and OKX remain unqualified. Stop at independent review.

**VERIFIED.** Class A probe under [CGPT-004B-EVIDENCE](../../chatgpt/directives/CGPT-004B-EVIDENCE_router_shield.md) and the operator's explicit authorization. Directive baseline `fd5706f19fa261612e5f10364e18070a67d0392e`. Clean local and remote `dev_3` matched `84e934bdb90eeda92f2593c442d2c998394fe006` before execution. This report is the sole repository change. [Ratification and corrections](../../chatgpt/reviews/REV-004B-DESIGN_quote_transport.md) · [R2 evidence](CDX-004A-R2_execution_safety_probe.md)

**VERIFIED.** The standalone script compiled and passed offline preflight. It confirmed explicit paper mode and retained only the required Jupiter credential from the ignored, untracked local `.env`. The network run started at `2026-12-01T02:22:32Z` through `env -i PATH=/usr/bin:/bin python3 -I /tmp/chibi-cdx004b-evidence.py` (SHA-256 `a32a0f46b2deb8a7f41a51763cc402600fc9ab9c5e277186c636a3066dce1a20`). It used allowlisted HTTPS GETs with certificate validation, an eight-second socket timeout, a 2 MB response size cap, and neither redirects nor retries. No provider raw payload, transaction bytes, or credentials were published. No service, database, signing, execution, or broadcast path was used.

## Request ledger

| # | Request | OBSERVED result |
| --- | --- | --- |
| 1 | `GET /swap/v2/shield`, exact BONK mint | HTTP 307. The redirect was left unfollowed. No warning payload was inspected, so mint-keyed coverage, warning schema and severity, and empty versus missing warnings are unknown. Shield evidence is unavailable for BUY. |
| 2 | No-taker `GET /swap/v2/order`, WSOL → BONK, 100,000,000 input atomic | HTTP 200, Metis, ExactIn. Matched both requested mints and the input amount. |
| 3 | No-taker `GET /swap/v2/order`, BONK → WSOL, sized to the current BUY output | HTTP 200, Metis, ExactIn. Matched both requested mints and the input amount. OKX did not appear. |

**VERIFIED.** Three of three authorized attempts used, zero retries, no observed 429. RugCheck was outside scope. Its risk severity remains unknown from R2.

## Sanitized Order evidence

Mint names in the tables map to these exact addresses. BONK has five decimals from R2. WSOL has nine, and its atomic amounts are lamports.

| Mint | Address |
| --- | --- |
| WSOL | `So11111111111111111111111111111111111111112` |
| BONK | `DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263` |
| USDC | `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` |
| USDT | `Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB` |
| Intermediate G | `GEJpt3Wjmr628FqXxTgxMce1pLntcPV4uFi8ksxMyPQh` |

| OBSERVED field | BUY | SELL |
| --- | --- | --- |
| Input atomic | 100,000,000 WSOL | 333,479,297,708 BONK |
| Output and minimum output atomic | 333,479,297,708 BONK each | 99,785,741 WSOL each |
| `priceImpact`, percentage points | -0.21923266086605678 | +0.004984588712532083 |
| Deprecated `priceImpactPct`, ratio | -0.0021923266086605678 | +0.00004984588712532083 |
| Slippage | 0 bps | 0 bps |
| `feeBps`, `platformFee.feeBps`, `feeMint` | 10, 10, WSOL | 10, 10, WSOL |
| Platform fee amount | No parseable atomic amount captured | No parseable atomic amount captured |
| Signature, prioritization and rent fees | 0 lamports each | 0 lamports each |
| `lastValidBlockHeight`, `expireAt`, `transaction` | Absent, absent, null | Absent, absent, null |

**OBSERVED.** Order atomic amounts and thresholds were strings. `routePlan` was a list of objects with numeric `percent`, integer `bps`, and object `swapInfo`. All sampled `swapInfo` entries exposed string AMM keys, labels, input/output mints and input/output amounts. Leg-level `feeAmount` and `feeMint` were absent in every row. Top-level `priceImpact` was a float and `priceImpactPct` a string. The numeric values agree after the ratio is multiplied by 100. Zero no-taker network fee fields are observations for these quotes.

| Observed order | AMM key | Direction | In atomic | Out atomic | percent / bps |
| --- | --- | --- | ---: | ---: | ---: |
| BUY 1 | `5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9` | WSOL → BONK | 66,865,564 | 223,175,823,614 | 66.87 / 6,687 |
| BUY 2 | `8FnX3xo2yYw3EUE6w3nQA4GfXGS9wpK6oj3veJpbFzLo` | WSOL → USDC | 15,652,823 | 1,150,655 | 15.65 / 1,565 |
| BUY 3 | `3UwfrdLTpAjxTRni1boc5HUWe6hzc4HgE5yLdvEp2Noc` | USDC → BONK | 1,150,655 | 52,256,119,238 | 100 / 10,000 |
| BUY 4 | `daob129AwBGn9Y5r91uLoWZeYiGzbPmksauMhFZKTze` | WSOL → Intermediate G | 17,481,613 | 13,952,054 | 17.48 / 1,748 |
| BUY 5 | `B2wsgubnY1vqbNCxDPn19Mpvi6kSD54Sa3uLf3X192uH` | Intermediate G → BONK | 13,952,054 | 58,381,167,966 | 100 / 10,000 |
| SELL 1 | `FcG27LiEyrtnUDg4FyXytcyFy2GwpDzN6AGcn16x9L84` | BONK → USDT | 333,479,297,708 | 7,349,000 | 100 / 10,000 |
| SELL 2 | `GPHRA3MJGT4ERmsq3sgt9Mcf3WVdG81oJia7yuLZ6ixU` | USDT → USDC | 7,349,000 | 7,342,899 | 100 / 10,000 |
| SELL 3 | `8FnX3xo2yYw3EUE6w3nQA4GfXGS9wpK6oj3veJpbFzLo` | USDC → WSOL | 7,342,899 | 99,885,626 | 100 / 10,000 |

**VERIFIED.** Offline arithmetic on the sanitized observations gives BUY source input of exactly 100,000,000 atomic and 10,000 bps across the three source legs. Their reported bps differ from actual input shares by less than 0.5 bps each. Each intermediary output matches its onward input atom for atom, including both SELL intermediates. The five-leg BUY is acyclic and has one direct and two intermediate branches. The SELL is one acyclic three-leg path. Every sampled percent equals the corresponding bps divided by 100. Summing allocation fields over the whole route would give 30,000 bps for each quote, because downstream legs each carry 100% of their own input group.

**INFERRED.** BUY terminal legs sum to 333,813,110,818 atomic BONK, a gap of 333,813,110 versus quoted output. SELL ends at 99,885,626 atomic WSOL, a gap of 99,885. Each gap equals the floor of 10 bps of the respective terminal total. SELL's fee mint agrees with that terminal denomination. BUY's reported fee mint is WSOL while the observed terminal gap is in BONK. These are consistent arithmetic patterns with an unresolved fee conversion or reporting convention. They do not independently establish charge denomination, rounding policy, or reconciliation for all Metis routes. Keep Metis gated pending documented or independently corroborated fee semantics and offline rejection tests. OKX stays gated because R2 supplied only a coarse OKX route summary and this run supplied no OKX legs.

**OBSERVED.** One BUY leg's AMM key matched the historical Orca pool. The other BUY branches and all SELL hops used different keys. This sample did not refresh that observation mark and cannot validate BUY price drift against it.

## Proposed protection budget for review

**INFERRED.** Keep the local protection loop at **5 s**, independent of model work. Fetch the exact pinned market mark from DexScreener every **10 s** while exposed. Allow one Jupiter protection/exit quote attempt per **15 s**, prioritizing a pending exit over previews and using a fresh quote at settlement. Aggregate the scheduled and event-triggered calls under the same admission limiter. The **15 s** mark TTL leaves a nominal **5 s** margin over the refresh cadence. Propose a **3 s** total deadline for mark and quote requests, with the **5 s** quote age starting at request initiation. The local loop can act on current evidence every 5 s but does not guarantee a new market sample or quote each tick. A 5 s external refresh for one data stream alone would require roughly **180 attempts** in 15 minutes.

| Proposed attempt cap | Rolling 60 s total | Protection slots within total | Session ordinary | Session protection |
| --- | ---: | ---: | ---: | ---: |
| Jupiter | 8 | 4 | 18 | 64 |
| DexScreener | 8 | 6 | 12 | 96 |
| RugCheck | 1 | 0 | 5 | 0 |
| GeckoTerminal | 1 | 0 | 5 | 0 |
| Gemini | 1 | 0 | 5 | 0 |
| Helius | 0 | 0 | 0 | 0 |
| Global | 19 | 10 | 45 | 160 |

**INFERRED.** Session ceiling **205** attempts including **160** dedicated protection attempts. At one market request every 10 s and one quote attempt every 15 s, an immediate entry can require up to **90 market + 60 Jupiter** attempts over the 15-minute window and **6 market + 4 Jupiter** over the one-minute shutdown allowance, counting half-open scheduling intervals. All failures count and there are zero automatic retries. The admission check must reserve enough per-provider rolling capacity and session capacity for the remaining time plus shutdown. Conservatively use `ceil(remaining_seconds / cadence) + 1` for each stream where an immediate tick and phase are uncertain, or lock a schedule with explicit half-open slots. If that requirement exceeds capacity, decline entry. Ordinary work cannot draw from protection allocations. On exhaustion, stale evidence, or 429, halt entries and surface degraded protection. An unavailable qualified exit quote leaves the lifecycle open and recoverable. Failed or delayed attempts can reduce effective coverage even when the cap has room. Actual provider quotas and latency remain unknown.

**INFERRED.** The proposed smoke test allows one concurrent position for a 15-minute operational smoke test plus a one-minute bounded shutdown. Retain 3 SOL starting balance, 0.1 SOL sizing, 10 configured slots, 1 SOL exposure ceiling, 0.5 SOL reserve, and the 0.03 SOL session entry halt. Preserve ratified quote and safety limits. Startup remains gated on qualified routes and required safety contracts, verification of effective budget capacity, restart/shutdown behavior, and operator approval. This smoke test would measure operability and accounting coverage. It cannot establish profitability.

## Next gate

Independent review of Shield availability, Metis fee reconciliation, missing OKX route evidence, and revised protection capacity. RugCheck severity, provider quotas, Gemini runtime integration, full regression and lint remain open. Further provider requests, implementation, and startup require separate authorization.
