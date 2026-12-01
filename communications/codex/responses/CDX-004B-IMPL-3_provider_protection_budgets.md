# CDX-004B-IMPL-3 — Offline attempt accounting and reserved exits

**Outcome.** A bounded offline subset is ready for independent review. Candidate SELL settlement uses protected Jupiter capacity. The isolated candidate database records session and attempt evidence. Protection scheduling and recovery remain open. [Directive](../../chatgpt/directives/CGPT-004B-IMPL-3_provider_protection_budgets.md)

**VERIFIED.** The directive's source baseline is `5161960e27452d567937a0eddd1b7233a3f0688b`. The synchronized development base is `e9d943d5781abbb57caa043658b832c7af40a14e`. The implementation is `2476351dc9d0493db48ad687ed1dfcc269ed1c7c`. Developed and tested in an isolated Git archive. The operator approved offline implementation, tests, commits, push, and report publication.

| Changed file | Evidence |
| --- | --- |
| [adaptive_budget.py](../../../adaptive_budget.py) | Writes a session UUID and UTC start, entry cutoff, and shutdown cutoff to a new candidate DB. Journals charges and provider backoff under the shared DB lock. Charges commit before handler invocation. A monotonic clock enforces cadence and rolling limits during the process lifetime. UTC rollback denies the request and the earlier clock cutoff applies. |
| [adaptive_quote_transport.py](../../../adaptive_quote_transport.py) | Routes synthetic Jupiter no-taker Order, Token v2 search and trending, and exact DexScreener SOL-quoted pool evidence through a mock-only, fixed-endpoint GET boundary. The boundary charges before I/O, has a three-second timeout and 128 KiB decoded body limit, disables redirects and environment configuration, applies 429 backoff, and rejects duplicate keys and nonstandard JSON constants. Missing Token v2 `isSus` remains unknown. |
| [adaptive_paper.py](../../../adaptive_paper.py) | Uses ordinary capacity for previews and BUY, and reserved capacity for SELL settlement. Declines previews while an exit is claimed. Limits candidate admission to one slot and checks the half-open remaining protection reserve before BUY reservation and at settlement. |
| [tests/test_adaptive_quote.py](../../../tests/test_adaptive_quote.py) and [tests/test_adaptive_paper.py](../../../tests/test_adaptive_paper.py) | Cover refused non-mock transport, malformed replies, exact market identity, Token v2 flags, cancellation charge persistence after reopening an isolated DB, duplicate journal rejection, UTC rollback and shutdown cutoff, exit cadence, and full SELL settlement under ordinary rolling exhaustion. |

## Verification

**VERIFIED.** Final focused run used `bash /tmp/chibi-impl3-verify.sh`, a stripped environment with cached Python 3.12 dependencies, a 120-second process limit, and isolated temporary DB paths. The launcher denied non-local sockets with seccomp and verified IPv4 and IPv6 denial. Pytest arguments and selection:

```text
-q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated temporary directory>
tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_runner.py
tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py
tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py
tests/test_e4e_safety_freshness.py
```

**158 passed in 14.53 seconds.** An earlier iteration passed 156 tests in 15.04 seconds. `git diff --cached --check` passed for the implementation. Full regression and lint remain outstanding. The tests made zero external provider requests and used zero production credentials or existing databases. Service startup and deployment were outside this pass.

## Remaining gates

**VERIFIED.** The budget journal records evidence but has no recovery/replay implementation. Cancellation was followed by a clean close and reopen of a temporary database. Abrupt process loss, open-position recovery, durable pending exits, and backoff reconstruction across process restart remain unverified. Candidate resume stays disabled. The reservation check proves per-provider capacity under the proposed half-open fixture cadence. It does not verify timely callbacks or fresh external evidence.

**VERIFIED.** The standalone Token v2 and pinned market adapters await runner integration. GeckoTerminal, RugCheck and Gemini adapters, sanitized Shield redirect capture, a five-second independent protection loop, persistent exit intent priority, stale-mark degraded status, and automatic shutdown exits remain outstanding. Shield/RugCheck safety and actual router behavior remain unqualified. Actual provider spend is unapproved. Candidate runner/startup, IMPL-4, and deployment remain gated.

**Next gate.** Independent review of this subset, followed by a separately scoped decision on scheduler integration and restart recovery.
