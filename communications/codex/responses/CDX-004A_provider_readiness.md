# CDX-004A — Provider contract probe

**Outcome.** Blocked at the Jupiter Token v2 authentication gate. One request attempted out of the 11 authorized, zero retries. BONK identity and the pinned BONK/WSOL pool could not be established by this probe. Stop at independent review.

**VERIFIED.** Source implementation `a2491e44041c44cdae1c12541158b7a20db6bc28`. Branch and report base `61c8e6d876dd37343de3f5dc7963be063be113c7`, verified against `origin/dev_3` before the probe. The operator authorized the bounded BONK probe using the Jupiter, Gemini and Helius configuration in the local `.env`, plus publication of this response. [Directive](../../chatgpt/directives/CGPT-004A_provider_readiness.md) · [Milestone 3 review](../../chatgpt/reviews/REV-003_milestone_3_review.md)

## Preflight

**VERIFIED.** `git check-ignore -v -- .env` matched the repository's `.gitignore`. `git ls-files -- .env` returned no paths. A local preflight confirmed one explicit `EXECUTION_MODE=paper` setting and populated named Jupiter, Gemini and Helius credentials. No credential values were printed or written to results. The probe retained only those three credential settings and the mode. It used the repository's Helius mainnet host, `mainnet.helius-rpc.com`, because no `SOLANA_RPC_URL` setting was present. The Helius configuration was unused after the stop.

The standalone Python standard-library probe ran with an empty process environment apart from its command path. It allowed a maximum of 11 attempts, used TLS with certificate validation, followed no redirects and retried no requests. It did not load the legacy runtime, open a database, start a service, sign, execute, or broadcast a transaction.

## Sanitized results

| Contract | Attempted | Result |
| --- | ---: | --- |
| Jupiter Token v2 search | 1 | `GET https://api.jup.ag/tokens/v2/search?query=BONK`, with the configured `x-api-key` header. HTTP **401**. The probe stopped before reading the error body. This response yields no token payload, decimals, or audit evidence. |
| DexScreener exact mint and pool | 0 | Skipped after authentication failure. No BONK/WSOL pool was verified. |
| Jupiter no-taker Order | 0 | BUY and reverse quote skipped. Pinned route, native-price comparison, fees and expiry remain unknown. |
| Helius `getBlockHeight` | 0 | Both reads skipped. |
| Jupiter Shield, RugCheck, Jupiter trending, GeckoTerminal, Gemini Decisions | 0 | Skipped. Authentication and payload compatibility remain unknown for these contracts. |
| **Total** | **1 / 11** | **Zero retries. Ten requests unused.** |

**OBSERVED.** HTTP 401 is the response of the exact Jupiter lookup above. **UNKNOWN.** The probe did not establish the reason for rejection or whether the same credential works for a different endpoint. The canonical mint candidate `DezXAZ8z7PnrnRJjz3wXBoRgixCa6qQcauK1pPB263` was supplied to the probe for corroboration and remains unverified by this run. The 401 provides no evidence about BONK safety, tradability, pool identity or account quotas.

## Next gate

Independent review. The operator should verify the Jupiter credential and Token v2 endpoint access, then explicitly authorize any follow-up probe, including its remaining request budget. Real quote behavior, exact denomination and route semantics, SDK and account compatibility, costs, full regression and lint remain open. Step 4B implementation and Step 4C startup remain pending separate authorization.
