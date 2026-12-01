# CDX-004B-IMPL-3D — Autonomous synthetic candidate lifecycle

**Outcome.** The fresh synthetic runner discovered a token, assessed it, approved and settled a BUY, then independently monitored and settled a protected SELL. The lifecycle fixture supplied provider responses and clock advances. The runner generated the approval and both orders. [Directive](../../chatgpt/directives/CGPT-004B-IMPL-3D_autonomous_entry.md)

**VERIFIED.** The directive source base is `b54d4a5cab09b773237d7ad14a7ddea190e7594f`. Development and verification used an isolated archive of synchronized `0680c66fb4b6ff4080519d17a69880cb4bcc3f7a`. Implementation `96623b973c5ff4cfa68316c73d210e14e989803d`. The operator approved offline implementation, tests, commits, push and report publication.

| Changed file | Evidence |
| --- | --- |
| [adaptive_candidate_runner.py](../../../adaptive_candidate_runner.py) | Adds a fresh-only synthetic runner with a bounded, serial candidate worker and independent protection task. Deterministically pins canonical market identity, versions decision evidence, and applies current evidence, safety, budget, slot, cash and loss checks before approval. Uses the existing runtime for reservation and exact settlement. |
| [adaptive_quote_transport.py](../../../adaptive_quote_transport.py) | Adds fixed GeckoTerminal GET, RugCheck summary GET and Gemini Decision 1 POST adapters at the charged mock boundary. Gemini requires the exact answer key, explicit allowed choice, numeric confidence, and a complete probability map summing to one within 1e-6. Adds exact Token v2 decimals and optional market flow/return data. Provides a standalone sanitized Shield redirect metadata parser. |
| [adaptive_paper.py](../../../adaptive_paper.py) | Binds explicit synthetic safety to the approval snapshot so the same evidence is checked at reservation and locked settlement. The runtime retains existing quote guards and exit-only recovery. |
| [adaptive_runner.py](../../../adaptive_runner.py) | Shares the existing material-evidence predicate with the synthetic runner. Strict runner behavior is preserved. |
| [tests/test_adaptive_paper.py](../../../tests/test_adaptive_paper.py) and [tests/test_adaptive_quote.py](../../../tests/test_adaptive_quote.py) | Verify the lifecycle, scheduled protection task, exact requests, durable lane counts, stale/wrong market data, missing/unsafe safety, malformed or non-ENTER model results, 429 halt and redirect metadata rules. |

## Fixture trace

**VERIFIED.** In `test_autonomous_candidate_discovery_through_protected_sell`, GeckoTerminal supplied a pool identity. Token v2 supplied six decimals and omitted `isSus`, which remained unknown. DexScreener confirmed the exact base mint, WSOL quote, DEX and pool identity, a 0.1 native mark and $15,000 liquidity. The Shield fixture and RugCheck summary supplied explicit synthetic safety. The keyed Gemini fixture returned ENTER. The runner recorded DISCOVERED, ENTER, APPROVED and BUY_SETTLED, then protection recorded MONITORING and EXIT_SETTLED after the mark fell to 0.03. The BUY spent 0.1 SOL and settled 997,500 atomic tokens. The SELL used a fresh Metis quote for the exact quantity. One closed lifecycle reconciled to **−0.00027 SOL** after two assumed fees, and cash moved from **3.00000 to 2.99973 SOL**.

**VERIFIED.** The durable journal recorded **nine attempts**, six ordinary and three reserved. Ordinary attempts were GeckoTerminal 1, Jupiter 2, DexScreener 1, RugCheck 1 and Gemini 1. Reserved attempts were DexScreener 2 and Jupiter 1. A second test exercised the supervised entry and protection tasks through settlement.

## Verification

**VERIFIED.** `bash /tmp/chibi-impl3d-verify.sh` used an isolated archive, temporary databases, cached Python 3.12 dependencies, a stripped environment, seccomp socket denial verified for IPv4 and IPv6, and a 120-second limit. Pytest selection and arguments:

```text
-q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated temporary directory>
tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_runner.py
tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py
tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py
tests/test_e4e_safety_freshness.py
```

**199 passed in 22.90 seconds.** Earlier runs passed 194 and 199 tests. The staged diff passed `git diff --cached --check`. Tests made zero external provider requests and accessed zero production credentials or databases. Full regression and lint remain open.

## Limits and next gate

**VERIFIED.** The sampled Gemini contract established the keyed envelope and field types. The complete probability distribution and tolerance are mock validation assumptions. GeckoTerminal quote/DEX relationships and RugCheck exact mint echo and severity levels are fixture assumptions. Shield remains unqualified and uses only an injected fixture. The metadata parser is standalone and performs no request.

The runner uses GeckoTerminal for discovery and exact Token v2 search for enrichment. It uses one serial entry worker, request-time market samples, and deterministic protection exits. Discretionary model exits remain deferred. Candle and social inputs are explicitly unknown, and the sequential protected market/quote awaits can still overrun a five-second tick. The fixture demonstrates functionality. Economic performance remains unknown.

**Next gate.** Independent review of the lifecycle and fixture assumptions. IMPL-4, actual provider/router/safety qualification, spend, CLI or real-provider startup, and deployment remain gated.
