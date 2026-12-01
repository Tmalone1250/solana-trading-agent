# CDX-004B-REAL-IMPL-4 — Gated HTTPS and actual-paper readiness

**VERIFIED.** The operator approved bounded implementation, offline verification and publication. Directive base `0efa75faf10cbdd60fb58e64acf6390d99152780`, synchronized source `fbebc0b20837d03c37e41281c43f2d2cbbdd7cef`, backend implementation `d7550de8121b4ccf0512f83cadb3e8c7bde09fe1`, dashboard implementation `2b3800fcb09ca4462e7a42c547fe7e410b0594b6`. The fixed HTTPS adapter is implemented and actual activation is hard-disabled. [Directive](../../chatgpt/directives/CGPT-004B-REAL-IMPL-4_transport_readiness.md)

| Files | Verified change |
| --- | --- |
| [adaptive_contract_transport.py](../../../adaptive_contract_transport.py), [adaptive_quote_transport.py](../../../adaptive_quote_transport.py), [adaptive_mint_evidence.py](../../../adaptive_mint_evidence.py) | Actual and fixed fixture requests share endpoint, parameter, request-body, slot correlation, budget and response validation. The HTTPS adapter pins the Linux CA bundle, enables hostname and certificate checks, forbids external proxy settings, has zero retries and closes each client. Separate credential types limit Jupiter and Gemini headers to their scopes. Constructor, client and request entry points deny actual activation. |
| [adaptive_linux_clock.py](../../../adaptive_linux_clock.py), [adaptive_evidence_safety.py](../../../adaptive_evidence_safety.py), [adaptive_paper.py](../../../adaptive_paper.py) | Actual composition owns its Linux UTC/monotonic source and queries read-only LP64 `adjtimex`. It requires TIME_OK, eligible flags and available nonnegative kernel error estimates. The existing 0.25 s discontinuity policy and locked age checks are reused. The actual runtime accepts no fixture handler, arbitrary clock callback or provenance string. |
| [adaptive_actual_paper.py](../../../adaptive_actual_paper.py), [adaptive_adverse_store.py](../../../adaptive_adverse_store.py), [adaptive_budget.py](../../../adaptive_budget.py), [adaptive_candidate_runner.py](../../../adaptive_candidate_runner.py) | Separate plan, actual-paper budget, session marker and adverse-store identity. Structural preflight is read-only. Startup denies before reading the plan or credentials. The existing protection and exit-only recovery design carries forward. |
| [adaptive_candidate_session.py](../../../adaptive_candidate_session.py), [adaptive_telemetry.py](../../../adaptive_telemetry.py), [dashboard proxy](../../../dashboard/src/app/api/adaptive/telemetry/route.ts), [dashboard](../../../dashboard/src/components/AdaptiveDashboardClient.tsx), [telemetry types](../../../dashboard/src/lib/adaptive-telemetry.ts), [provenance validator](../../../dashboard/src/lib/adaptive-provenance.mjs) | The owned source sets mock, offline contract fixture, or authorized actual-market provenance. GET and the fixed loopback proxy remain read-only and uncached. The dashboard shows clock and evidence ages, the latest safety claim and persistent veto, supplemental unknowns, reserved/ordinary usage, pending or unresolved exits, and simulated fees. The synthetic wire shape remains compatible. |
| [Backend tests](../../../tests/test_adaptive_actual_readiness.py), [proxy tests](../../../dashboard/tests/adaptive-telemetry.test.mjs), [browser fixture](../../../dashboard/tests/adaptive-browser.tsx), [readiness guide](../../../dashboard/ACTUAL_PAPER_READINESS.md) | Offline HTTPS constructor, cancellation, closure, charge and denial checks, Linux status doubles, mode spoofing denial, adaptive telemetry, browser rendering, preflight fields and stop/recovery guidance. |

**VERIFIED offline trace.** With the activation function and HTTP network boundary substituted inside the isolated test, the actual-path adapter constructed a fixed Jupiter HTTPS request with its scoped dummy key after the durable charge. Its real SSL configuration required a trusted certificate and hostname. The injected boundary verified one dispatch and one close on success, redirect, rate limit and cancellation. The production activation checks independently rejected constructor, client, request, runtime and CLI attempts. The owned fixture completed its separate autonomous BUY/SELL in seven ordinary and two protected attempts. Final cash was 2.99973 SOL and simulated lifecycle PnL was −0.00027 SOL. The read-only API reported the owned fixture mode, an injected clock and a persistent veto. A forged actual source returned 503.

## Verification

**VERIFIED.** Cached Python 3.12, stripped environment, verified IPv4/IPv6 socket denial and separate temporary databases. Each `bash /tmp/chibi-real-impl4-shard.sh <arguments>` invocation used a 120-second timeout and `pytest -q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated>`.

| Exact arguments | Result |
| --- | --- |
| `tests/test_adaptive_actual_readiness.py` | 10 passed |
| `tests/test_adaptive_contract_runtime.py` | 30 passed |
| `tests/test_adaptive_evidence_safety.py tests/test_adaptive_mint_evidence.py tests/test_adaptive_quote.py` | 85 passed |
| `tests/test_adaptive_paper.py -k 'not candidate'` | 42 passed |
| `tests/test_adaptive_paper.py -k candidate` | 43 passed |
| `tests/test_adaptive_runner.py` | 40 passed |
| `tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py` | 27 passed |
| `tests/test_e4e_safety_freshness.py` | 14 passed |

**VERIFIED.** 291 focused tests passed. Earlier larger shards hit temporary storage quota or SQLite I/O errors. Smaller isolated shards completed. Early synthetic telemetry checks also caught a constructor and serialized payload regression. Both were corrected and rerun successfully. The bounded full run `bash /tmp/chibi-real-impl4-shard.sh tests --maxfail=5 --tb=line` reached the 120-second limit with exit 124 and no summary. The three historical cases below were rerun by node ID on the synchronized source and on the implementation. All three failed on both revisions with matching assertions.

- `tests/test_insider_scanner.py::test_unconditional_hard_stop_loss_on_leg2_reentry_chart_and_whale_positions_at_minus_11_75_pct` expected one fallback exit and saw zero.
- `tests/test_outcome_tracker.py::test_paper_tx_fee_sol_deducted_on_buy_partial_sell_and_sell` raised `KeyError('sol_balance')` after rejecting missing or invalid pool identity.
- `tests/test_soak_readiness.py::test_signal_and_telemetry_completeness_mc_usd_exact_quote_and_live_momentum_cache` expected a non-null observation and received null.

**VERIFIED.** Cached Node 26 with network denial. `node --test --test-isolation=none tests/adaptive-telemetry.test.mjs` passed five tests. `node node_modules/typescript/bin/tsc --noEmit --incremental false` and `node node_modules/next/dist/bin/next build` passed. The final build used a disposable workspace copy after an isolated temporary-directory rebuild failed. `env -i PATH=/usr/bin:/bin timeout 70 bash /tmp/chibi-real-impl4-browser.sh` passed local file rendering at 390×844 and 1280×900 with socket denial. `node node_modules/next/dist/bin/next lint </dev/null` exited 1 at the existing ESLint setup prompt. Diff check passed. Zero operational provider calls, actual credential access, existing DB/WAL access, services or listeners.

## Pending readiness

**UNKNOWN.** Actual provider quota and spend, real TLS connectivity, absolute host clock accuracy and synchronization history, true chain-state age and upstream market age. The proposed controlled ceiling remains one 900-second entry plus 60-second shutdown window with 45 ordinary and 160 reserved attempts. The read-only preflight command and plan fields are in the guide. Future activation requires a reviewed code change at the hard gate, authorized in-memory credential injection, host clock and CA verification, and a separately authorized spend and stop/recovery plan. [Readiness guide](../../../dashboard/ACTUAL_PAPER_READINESS.md) · [Provider qualification](CDX-004B-QUAL_provider_contracts.md) · [Paired RPC qualification](CDX-004B-SAFETY-QUAL-R2_paired_rpc.md)

**Next gate.** Independent readiness review. Actual requests, 4C startup, recurring spend and deployment remain separate approvals.
