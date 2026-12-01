# CDX-004B-IMPL-3B — Synthetic protection and durable exit intents

**Outcome.** The bounded offline scheduler and shutdown subset is ready for independent review. Candidate restart recovery, the remaining mock adapters, and runtime startup are open. [Directive](../../chatgpt/directives/CGPT-004B-IMPL-3B_scheduler_recovery.md)

**VERIFIED.** The directive source base is `2bd1208968bfb01d52f8870c02f9b95fc7b4c270`. Development and verification used an isolated archive from synchronized commit `9baeee38c08ea4cb53523f415a6f29e870abab5c`. The implementation commit is `56ece4010589e275dc5d0dbe47953fa5ca67ede2`. The operator approved offline implementation, tests, commit, push and report publication.

| Changed file | Evidence |
| --- | --- |
| [adaptive_candidate_protection.py](../../../adaptive_candidate_protection.py) | Explicitly synthetic, single-owner task with a five-second local evaluation target. Refreshes exact pinned market evidence at ten-second intervals during normal monitoring. The 15-second mark lifetime uses UTC and monotonic age. A hard stop creates a durable exit intent. Pending exits skip market refreshes while awaiting a fresh protected quote. Degraded protection blocks entries. |
| [adaptive_paper.py](../../../adaptive_paper.py) | Journals exit lifecycle, order ID, version, quantity and trigger before quote I/O. Keeps the order ID and exact quantity while rebinding the version on retry. Blocks previews and other exits while an intent is pending. Clears the intent after confirming an atomic SELL fill and closed exposure. Rejects settlement at or beyond shutdown cutoff. |
| [adaptive_budget.py](../../../adaptive_budget.py) | Exposes entry, shutdown and ended phases using the existing earliest UTC or monotonic cutoff. |
| [tests/test_adaptive_paper.py](../../../tests/test_adaptive_paper.py) | Exercises a fixture BUY followed by an autonomous protected SELL while unrelated entry work is stalled, refresh cadence and stale marks, failed exit retry and version rebinding, and shutdown settlement inside and at the exclusive deadline. |
| [tests/test_adaptive_quote.py](../../../tests/test_adaptive_quote.py) | Terminates a child process from inside its mock handler and confirms the pre-I/O attempt charge and single session record after reopening the isolated DB. |

**VERIFIED.** The scheduler accepts entry from the existing explicitly approved synthetic BUY seam. The fixture exercises a complete lifecycle with manual entry and autonomous exit. Pending protection retries use the existing reserved Jupiter cadence and quote-age checks. An unavailable shutdown exit leaves both exposure and intent recorded. The local loop targets five seconds. A market refresh followed by an exit quote can overrun one tick because each request has its own three-second limit. A mark triggers an exit attempt and the fresh quote determines simulated settlement.

## Verification

**VERIFIED.** `bash /tmp/chibi-impl3b-verify.sh` used cached Python 3.12 dependencies, an empty inherited environment, a 120-second process bound and isolated temporary DB paths. The offline launcher applied seccomp socket denial and verified IPv4 and IPv6 rejection. The abrupt-exit test inherited that filter. Pytest selection and arguments:

```text
-q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated temporary directory>
tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_runner.py
tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py
tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py
tests/test_e4e_safety_freshness.py
```

**165 passed in 15.49 seconds.** Earlier iterations passed 163 and 164 tests. The staged diff passed `git diff --cached --check`. Full regression and lint remain open. The run made zero external provider requests and accessed zero production credentials or existing databases.

## Remaining gates

**VERIFIED.** Candidate resume stays disabled. The abrupt-exit test establishes pre-I/O durability for the attempt charge. Open lifecycle recovery, intent replay, rolling/cadence and backoff reconstruction, and clock discontinuity validation remain unimplemented. There is no validated elapsed-time reconstruction in this pass. GeckoTerminal, RugCheck and Gemini adapters and sanitized Shield redirect capture remain open. Actual router and safety qualification, provider spend, CLI startup, IMPL-4 and deployment remain gated.

**Next gate.** Independent review of the scheduler, exit intent and cutoff behavior. Recovery and the remaining adapters require a subsequent scoped pass.
