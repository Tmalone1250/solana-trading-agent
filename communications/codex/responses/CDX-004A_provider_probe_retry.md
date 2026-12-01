# CDX-004A — Follow-up provider contract probe

**Outcome.** Jupiter Token v2 returned HTTP 200 with the replacement key after HTTP 401 in the prior run. Gemini returned the expected Decision 1 choice. BONK/WSOL pool verification remains open, so the Jupiter Order check was gated out. Nine of ten authorized requests were attempted, with zero retries. Independent review is the next gate.

**VERIFIED.** Class A provider probe under [CGPT-004A](../../chatgpt/directives/CGPT-004A_provider_readiness.md) and the operator’s follow-up authorization. Report base and matching remote `dev_3` were `aa53b15b43ba5d39cd55cbcdac01d37a1ec42401`. Adaptive implementation source was `a2491e44041c44cdae1c12541158b7a20db6bc28`. This response is the sole repository change. [Prior probe](CDX-004A_provider_readiness.md)

**VERIFIED.** The ignored, untracked local `.env` supplied the three named credentials. The preflight confirmed explicit paper mode and presence of the required settings. The standalone standard-library probes ran with only `PATH` in the inherited environment and enforced TLS certificate validation, bounded response reads, and zero redirects or retries. No secrets or raw response bodies were emitted. No agent runtime, services, databases, signing, execution, or broadcast paths were used.

## Provider observations

| # | Read-only contract | OBSERVED result |
| --- | --- | --- |
| 1 | Jupiter `GET /tokens/v2/search?query=BONK` with replacement key | HTTP 200. Authentication worked for this request. The exact identity and decimals check failed against the inherited fixture. |
| 2 | DexScreener `GET /tokens/v1/solana/{mint}` with inherited fixture | HTTP 200. No row passed the exact BONK/WSOL, positive price, and positive liquidity checks. The invalid fixture prevents a pool conclusion. |
| 3 | Gemini `POST /v1beta/decisions`, model `gemini-decision-1` | HTTP 200. Synthetic evidence fixture yielded the exact requested answer key, `type=choice`, and expected `INSUFFICIENT_EVIDENCE`. The answer exposed string choice, float confidence, and dict probabilities. The envelope exposed dict answers and usage. |
| 4 | Helius mainnet `getBlockHeight`, confirmed | HTTP 200, integer result `453998982`, no JSON-RPC error. Sample predates any Order check. |
| 5 | Jupiter `GET /ultra/v1/shield` with inherited fixture | HTTP 307. Redirect was left unfollowed. Shield payload and destination compatibility remain unknown. |
| 6 | RugCheck `GET /v1/tokens/{mint}/report/summary` with inherited fixture | HTTP 400. Cause and schema remain unknown. The fixture makes this unsuitable for drawing safety conclusions. |
| 7 | Jupiter `GET /tokens/v2/toptrending/5m` | HTTP 429. Payload, account quota, and sustained request capacity remain unknown. |
| 8 | GeckoTerminal `GET /api/v2/networks/solana/trending_pools?include=base_token` | HTTP 200. Twenty pools, twenty included records with address-shaped token identifiers, and a base-token relationship on the first pool. Candle eligibility and freshness were outside this sample. |
| 9 | DexScreener `GET /token-pairs/v1/solana/{mint}` with the repository candidate | HTTP 200. No row passed the combined exact address, base symbol `BONK`, quote mint WSOL, pair identifier, DEX identifier, positive native price and liquidity filter. The sanitized output did not distinguish an empty result from rows rejected by individual predicates. |
| — | Jupiter no-taker `GET /swap/v2/order` | Zero attempts. Both initial quotes were gated on Jupiter identity and decimals. The conditional 0.1 SOL BUY was gated on the alternate pair check. One request remained unused. |

**VERIFIED.** The inherited mint `DezXAZ8z7PnrnRJjz3wXBoRgixCa6qQcauK1pPB263` decodes from base58 to 31 bytes, so it is invalid as a Solana mint public key. The distinct ninth request used `DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263`, a 32-byte candidate from the repository’s extraction test. This establishes the fixture correction at the address-format level. Canonical mint, decimals, and exact priced pool are still unverified by this run. [Repository fixture](../../../tests/test_x_discovery_worker.py#L34)

## Verification and limitations

**VERIFIED.** Both probe scripts compiled before execution. The first ran at `2026-12-01T01:51:31Z` and recorded eight attempts. The second ran at `2026-12-01T01:52:29Z` and recorded one attempt. Execution used `env -i PATH=/usr/bin:/bin python3 -I` with the temporary scripts below. Only these sanitized observations are published.

| Temporary script | SHA-256 |
| --- | --- |
| `/tmp/chibi-cdx004a-followup.py` | `4d23ef7a149bb1ca61003befae7520c32283abcaf22d31046a2cedc29f534840` |
| `/tmp/chibi-cdx004a-conclude.py` | `044398c58315e4bd655ef5ef4a3f499ce6003911d0412f04a588357f3b0dc26d` |

**UNKNOWN.** Quote schema, output denomination, fee and expiry fields, pinned route compatibility, and executable price remain untested. The Gemini result covers the direct REST choice contract for one fixture. SDK adapter behavior, production decision semantics, costs, full regression and lint remain open.

## Next gate

Independent review of the sanitized findings and fixture limitations. Step 4B implementation and Step 4C startup remain pending separate operator authorization.
