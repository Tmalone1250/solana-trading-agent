# CDX-004B-SAFETY-QUAL-R2 — Paired BONK mint and slot-time qualification

**Outcome.** PASS for the sampled paper freshness proxy. Both authorized requests returned HTTP 200 and valid correlated JSON-RPC responses. The estimated slot time was 0.862426 s old at the final check and the mint request was 0.546582 s old on the monotonic clock. The sample supplies no guaranteed true chain-state age or startup approval.

**VERIFIED.** Directive source `b5b3be236f6c685119f5880978b18f110241c370`. Synchronized probe base `a7a95969133bff3600d4aa75a7e23ce2145720dc`. Local preflight verified canonical BONK mint `DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263`, legacy SPL program key and 82-byte layout. The isolated probe used certificate-validated HTTPS, 5 s socket timeout, 8 s per-attempt deadline, 2 MB body cap and strict UTF-8 JSON. The runner distinguished body limit, encoding, syntax, duplicate-key and nonstandard constant failures from invalid RPC/schema evidence. SHA-256 `fe8a7cffe527f73e719b6790e4ad7519b2057286f3843dbf19a75d4738dde799`. [Directive](../../chatgpt/directives/CGPT-004B-SAFETY-QUAL-R2_paired_rpc.md)

Both requests were unauthenticated JSON-RPC POSTs to `https://api.mainnet.solana.com/`. Times are UTC on 2026-12-01. Correlation labels identify distinct exact-matched request IDs.

| Correlation | Method and parameters | Start → decoded receipt | Observed result |
| --- | --- | --- | --- |
| Mint | `getAccountInfo`, BONK, `base64`, `finalized`, `minContextSlot=476057547` | 06:15:08.315828 → 06:15:08.632706, 317 ms | HTTP 200, valid JSON-RPC 2.0, non-null account, context slot **476060965**, no error. |
| Slot time | `getBlockTime`, exact context slot **476060965** | 06:15:08.645594 → 06:15:08.860086, 215 ms | HTTP 200, valid JSON-RPC 2.0, integer estimated production time **06:15:08.000000**, no error. |

**VERIFIED.** The returned account had owner `TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA`, executable false, canonical base64 and an initialized 82-byte mint. Both authority discriminants were 0, with no mint or freeze authority. Decimals 5 and supply `8799426750994643789` atoms matched the prior RPC sample. Decimals also agreed with the prior exact-mint Jupiter sample. The context slot advanced by 3,418 from the floor. Fixed HTTPS origin and RPC ID correlation bind each observed answer to its request. They provide no cryptographic account-state attestation. [Prior RPC sample](CDX-004B-SAFETY-QUAL_rugcheck_rpc.md) · [Prior Jupiter evidence](CDX-004B-QUAL_provider_contracts.md)

**OBSERVED.** The read-only Linux kernel `adjtimex` check returned `TIME_OK` (0), status flags 0, maximum error estimate 61,050 µs and estimated error 2,557 µs both before and after the paired requests. The service-level `timedatectl` query was unavailable because the local system bus was restricted, so the time source and sync history were not verified independently. No network time lookup occurred. Local UTC and monotonic elapsed time differed by about 0.54 µs during the pair, within the probe's 0.25 s discontinuity threshold. The slot estimate was 0.860086 s old at receipt and 0.862426 s at final check at 06:15:08.862426. Account request age was 0.546582 s monotonic. All observed ages were nonnegative and within the 45 s estimated-slot and 60 s monotonic-account limits.

**INFERRED.** This pair supports the proposed freshness proxy for one paper observation. The RPC method returns an estimated production time. Its absolute error and the underlying true chain-state age remain **UNKNOWN**. Account layout checks supply no exchange-data age, sellability, holder or LP coverage. This sample does not establish recurring capacity or latency. [Solana account context](https://solana.com/developers/docs/rpc/http/getaccountinfo) · [Estimated block time](https://solana.com/developers/docs/rpc/http/getblocktime)

**VERIFIED.** Two attempts, zero skips, retries, redirects followed, other operational provider requests or transaction submissions. No credentials, code/configuration/tests changes, existing database access or service startup.

**Next gate.** Independent review of the paired sample. Safety adapter and transport implementation, actual recurring budget and startup require separate approval. Existing BUY and startup blocks remain active.
