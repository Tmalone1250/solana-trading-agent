# CDX-004B-IMPL-4 — Offline synthetic runtime and dashboard

**Outcome.** The existing read-only dashboard telemetry contract now carries the autonomous synthetic lifecycle from readiness through open exposure, pending exit and closed PnL. The real-provider and CLI startup gates remain closed. [Directive](../../chatgpt/directives/CGPT-004B-IMPL-4_runtime_dashboard.md)

**VERIFIED.** Directive source base `f2ba75a75c923939a47238ff325436f85d8d787f`. Synchronized development base `5355d4cd5e6e97f065075c2fb424f2042658bb90`. Implementation `6b10d40f02c494293bfe907136159dba154802e3`. Development and verification used an isolated Git archive. The operator approved the offline implementation, tests, commits, push and report publication.

| Changed file | Evidence |
| --- | --- |
| [adaptive_candidate_session.py](../../../adaptive_candidate_session.py) | Explicit ownership of a fresh or exit-only recovered synthetic runtime, task supervision, drained cancellation and database cleanup. Projects the ledger, events, protection and budget on the owning loop without changing the journal. Reports sanitized task failure and unresolved exposure at cutoff. |
| [adaptive_candidate_runner.py](../../../adaptive_candidate_runner.py) | Timestamped bounded evidence events. Separates ENTER, approval, blocked BUY and settled BUY. Suppresses an automatic second attempt for that mint, including after expiry. |
| [adaptive_budget.py](../../../adaptive_budget.py), [adaptive_paper.py](../../../adaptive_paper.py) | Read-only clock/cutoff, provider and lane accounting, backoff and ledger session PnL. |
| [adaptive_telemetry.py](../../../adaptive_telemetry.py) | Optional typed candidate session, immutable nested lifecycle evidence and explicit mock/unqualified provenance. Strips stale marks and keeps unavailable candidate exit previews and their derived valuations null. |
| [AdaptiveDashboardClient.tsx](../../../dashboard/src/components/AdaptiveDashboardClient.tsx), [adaptive-telemetry.ts](../../../dashboard/src/lib/adaptive-telemetry.ts) | Read-only session panel for protection, budget, decisions and simulated costs, using the existing dashboard and same-origin proxy. Preserves strict mock and legacy views. |
| [test_adaptive_paper.py](../../../tests/test_adaptive_paper.py), [adaptive-browser.tsx](../../../dashboard/tests/adaptive-browser.tsx) | In-process endpoint lifecycle, cancellation, failure, blocked BUY, exit-only cutoff and desktop/mobile dashboard coverage. |

**VERIFIED.** Through the in-process GET endpoint, the fixture showed 3 SOL and zero positions at readiness, then DISCOVERED, ENTER, APPROVED and BUY_SETTLED events, a 997,500-atom simulated BUY receipt and open exposure. A stale observation cleared the mark and the open position had no executable quote preview or unrealized PnL. While a protected SELL quote was suspended, the snapshot showed one open position and pending HARD_STOP. Closure reconciled one lifecycle at **−0.00027 SOL** and cash **2.99973 SOL**. Telemetry matched **nine durable attempts**, six ordinary and three reserved, and POST returned 405. The browser fixtures independently checked that the optional candidate panel renders the unqualified-provider label, pending exit and reserved attempt counts, and verified existing scroll/selection behavior.

## Verification

**VERIFIED.** `bash /tmp/chibi-impl4-shard.sh` used cached Python 3.12 dependencies, a stripped environment, dedicated temporary databases, a 120-second limit per batch and seccomp socket denial verified for IPv4 and IPv6. Pytest arguments were `-q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated directory>`.

- **162 passed in 15.71 s** across `tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_runner.py`.
- **41 passed in 8.69 s** across `tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py tests/test_e4e_safety_freshness.py`.
- An earlier combined run passed 202 before the final test was added. A subsequent combined run completed with 184 passes and 19 temporary database quota failures. All 203 cases passed when split into two isolated batches. Full regression remains open given the quota constraint.
- With network-denied execution and cached Node 26/Next.js 15.5.29, `node --test --test-isolation=none tests/adaptive-telemetry.test.mjs` passed 4 tests. `node node_modules/typescript/bin/tsc --noEmit --incremental false` and `npm run build` passed.
- Offline `/tmp/chibi-impl4-browser.sh` passed at **390×844 and 1280×900** using local files. The initial browser invocation failed on a sandbox socket shutdown restriction. The approved retry retained the network-denial filter.
- `npm run lint` exited 1 at the existing interactive ESLint setup prompt. `git diff --cached --check` passed for the implementation.

Zero external provider requests, production credential or database access, dependencies installed, or services started.

## Disabled real-data boundary and separate qualification proposal

**VERIFIED.** The transport still accepts only an injected `httpx.MockTransport` and fixed synthetic endpoints. The ASGI app receives its source in-process. No real-market label can be emitted by this implementation. Candidate protection retains a five-second local target, and sequential market/quote awaits can still overrun one tick. Early context cancellation preserves unresolved exposure in the owned fixture ledger for recovery. Natural shutdown uses the original bounded reserved exit interval.

**PROPOSED for separate operator approval.** At most **eight one-shot requests**, zero retries, redirects, wallet/taker, signing or submission. Use a single exact mint and pinned pool for consistent correlation. Confirm endpoint, authentication, status/body, request time and sanitized schema for each. Authentication requirements listed here are candidates for review. Credentials remain provider-scoped and unavailable to IMPL-4.

| Attempt budget | Candidate endpoint and evidence still needed |
| --- | --- |
| 1 | GeckoTerminal `api.geckoterminal.com/api/v2/networks/solana/trending_pools`, public endpoint/auth tier to confirm. Verify pool, base/quote relationship, WSOL and DEX identifiers. |
| 1 | DexScreener `api.dexscreener.com/latest/dex/pairs/solana/{pool}`, public endpoint/auth tier to confirm. Verify exact pool and WSOL denomination, market fields and missing-data behavior. |
| 1 | Jupiter `api.jup.ag/tokens/v2/search`, reviewed scoped Jupiter API key. Verify exact mint, decimals and `isSus` presence/type. |
| 2 | Jupiter `api.jup.ag/swap/v2/order`, reviewed scoped Jupiter API key and no-taker quote in each direction. Verify absence of executable transaction, exact quantities, Metis split and route continuity, output reconciliation, fee denomination, slippage and expiry. |
| 1 | Shield canonical endpoint must be verified before a request. Prior `/swap/v2/shield` returned 307. Review host, auth and exact mint-keyed warning/severity response. Shield unavailable continues to block BUY. |
| 1 | RugCheck `api.rugcheck.xyz/v1/tokens/{mint}/report/summary`, endpoint/auth tier to confirm. Qualify exact request-to-response identity, risk severity and absent versus empty risks. |
| 1 | Gemini `generativelanguage.googleapis.com/v1beta/decisions`, reviewed scoped Gemini API key. Confirm exact keyed choice contract, confidence and probability fields and usage on bounded synthetic evidence. |

**Next gate.** Independent review of the offline runtime/dashboard. A future real-market paper capability requires qualified endpoint/auth/schema/route/safety contracts, verified quotas and operator-approved spend, a separate isolated database and configuration review, readiness review and explicit startup authorization. The eight probes proposed above were neither authorized nor run in this pass.
