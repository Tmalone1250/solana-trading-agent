# CDX-004B-IMPL-2 — Offline atomic adaptive paper settlement

**Outcome.** Synthetic Metis candidate BUY and full SELL now settle through the existing atomic ledger when the offline policy is explicitly selected. The runner, candidate resume, and provider-backed startup remain gated. [Directive](../../chatgpt/directives/CGPT-004B-IMPL-2_atomic_settlement.md)

**VERIFIED.** Class C offline implementation, tests and publication authorized. Directive source base `229fb563fcc8bf9337c67e8a8c030980a862b81d`. Synchronized worktree and implementation base `a881a182fbc37115a19556068e7fedc1e8f38937`. Implementation `989e5bbcb457099b15a9a23589da512d70178759` was developed and tested in a temporary Git archive copy. Zero external provider requests, actual credentials or database/WAL access, dependency installs, service launches, or real transactions. Strict routing, existing strict ownership hashes, and shared legacy/live source were preserved.

| Changed file | Implementation |
| --- | --- |
| [adaptive_candidate_settlement.py](../../../adaptive_candidate_settlement.py) | Immutable settlement binding, synthetic Shield/RugCheck evidence, entry impact/slippage/drift checks, quote timing, and versioned order/lifecycle provenance. |
| [adaptive_paper.py](../../../adaptive_paper.py) | Candidate path obtains receipts from the injected mock transport, rechecks binding, safety and freshness under the existing settlement lock, and writes candidate evidence in the existing atomic transaction. Maintains reservation cleanup and order replay and position CAS guards. |
| [adaptive_runner.py](../../../adaptive_runner.py) | Continues to reject the candidate in the runner. The fixture lifecycle uses the manual runtime. |
| [tests/test_adaptive_paper.py](../../../tests/test_adaptive_paper.py) | Split BUY and multi-hop SELL lifecycle with distinct observation and route, malformed safety, quote guard limits, lock-time expiry and quote age, CAS, replay, loss threshold, and rollback tests. |

**VERIFIED.** Receipt provenance includes exact mints, atomic input, decimals, side, order and lifecycle IDs, version, observation pool and DEX, approval timestamps and price when applicable, ordered route, fee fields and terminal, quoted, minimum and simulated output. The locked check enforces five seconds from monotonic request start and any supplied UTC expiry. A supplied block-height expiry is rejected because the candidate has no qualified height source. BUY requires exact-mint synthetic Shield and RugCheck evidence no older than 60 seconds. Missing Token v2 `isSus` remains unknown, and affirmative unsafe evidence vetoes BUY. BUY caps mark and approval age at 15 seconds and enforces 1% entry drift, 1.5% adverse simulated drift, 1% absolute impact and 50 bps provider slippage. SELL retains exact quantity, time and route integrity without BUY-specific safety or price tests.

**VERIFIED.** Settlement uses the lesser of the threshold and integer quoted output reduced by 25 bps. The simulated ledger assumes a fee-inclusive quote and a separate 0.00001 SOL network fee on each side. The provider and platform bps are retained without summing them. The extra 10 and 50 bps sensitivities are rounded up to a lamport, using BUY input SOL or SELL simulated output SOL as the respective basis, and excluded from primary cash or PnL. Actual denomination and network costs remain unknown. BUY fees enter daily and session PnL at BUY. SELL records its spread and exit cost. The existing closed-lifecycle read subtracts the entry fee once. Fixture cash and closed PnL both reconciled to a 0.00027 SOL loss inclusive of two assumed fees. The candidate entry halt checks 0.03 SOL cumulative session loss as well as existing daily, position, exposure and cash conditions. One-slot sizing was used in fixtures only.

## Verification

**VERIFIED.** The final run used cached dependencies, a stripped process environment, IPv4/IPv6 socket denial, and an isolated source copy with no `.env`. The existing network-denied launcher was pointed at the archive and given dedicated temporary capture and database paths. Its pytest invocation used `-q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated db path>` with these files under a 120-second process limit:

```text
tests/test_adaptive_paper.py
tests/test_adaptive_quote.py
tests/test_adaptive_runner.py
tests/test_e4a_approval_quote_integrity.py
tests/test_e4b_execution_pool_integrity.py
tests/test_e4c_reservation_risk.py
tests/test_e4d_transaction_reconciliation.py
tests/test_e4e_safety_freshness.py
```

**147 passed in 14.11 s.** An earlier E4-only run passed all 41 cases. The first combined run hit `/tmp` quota errors, and the workspace-backed retry timed out. After cleaning this run's temporary fixture directories, the same combined selection passed with dedicated temporary paths and automatic cleanup. No tests were altered to bypass an existing product failure. `git diff --cached --check` passed. Full repository regression and lint were not run.

## Remaining gates

Independent review is next. Production router and safety qualification, real provider transport, durable budgets, restart reconciliation, scheduling, telemetry and startup remain outside this pass. The implemented mock safety inputs and economic assumptions provide offline contract evidence only. Any subsequent phase requires separate authorization.
