# CDX-002 — CGPT-002 adaptive trading intelligence

**Outcome.** The mock-only adaptive runner is implemented and ready for independent review. Its offline tests exercise discovery, evidence, Decision 1, entry, position monitoring, exit and atomic accounting. Provider-backed startup and the dashboard remain separate gates.

- Synchronized implementation base `ed551b8592fba52247547ca5d03bf2213d69ea40`
- Milestone 1 financial foundation `46df18edb2651605c11333175eabb119d29f9c55`
- Implementation commit `3b8345521675e6399bb1cf1d1f620da5de57b841`
- [CGPT-002 directive](../../chatgpt/directives/CGPT-002_milestone_2_adaptive_intelligence.md) · [Milestone 1 review](../../chatgpt/reviews/REV-001_milestone_1_review.md)

**VERIFIED.** Before implementation, the clean linked `dev_3` worktree matched the fast-forwarded origin revision. The operator directly approved the directive. The separate unfinished dashboard checkout and its modified and untracked files were preserved.

## Implementation and design choices

| File and functions | Verified at the implementation commit |
| --- | --- |
| [adaptive_runner.py](../../../adaptive_runner.py) `discover_once`, `_refresh_candidates`, `_candidate_evidence` | Rotates Jupiter Token v2 and GeckoTerminal discovery, reuses their repository parsers and the DexScreener pair parser, and refreshes due mints in batches. Canonical mint, pool, DEX, exact-pool native price and Jupiter decimals come from provider-shaped evidence. Preserves incumbent identity while present. New, lost or invalid evidence revokes pending approval. Distinguishes capacity misses, data failures, malformed or stale evidence, unsafe token flags, liquidity rejection and risk or queue deferral. Scheduler bounds candidate residence, capacity, request windows and batch size. There is no slot-age eligibility gate. |
| [adaptive_runner.py](../../../adaptive_runner.py) `explicit_choice`, `_worker`, `_decide`, `_entry_decision`; [decision_client.py](../../../decision_client.py) `GeminiDecisionClient.request` | Shares the wire contract with Decision 1 and inspects raw keyed responses before legacy normalization. Explicit ENTER, WATCH, PASS and INSUFFICIENT_EVIDENCE are bound to the queued version and expiry with a unique question key and a freshness recheck. Duplicate raw JSON keys, inconsistent or missing choices and unknown keys abstain. Confidence is uncalibrated and has no execution threshold. PASS waits for a meaningful change. ENTER can only request a typed, deterministic order through the existing reservation and safety boundary. Bounded input and assessment events correlate with the entry order ID. |
| [adaptive_runner.py](../../../adaptive_runner.py) `start`, `stop`, `monitor_once`, `_monitor`, `_protection`, `_dispatch_exit`, `_exit` | Discovery, AI workers, per-position monitoring, previews and exits have separately owned tasks or quotas. Protection has a slot per permitted lifecycle and reserved request budgets. An adverse fresh mark can dispatch a hard-stop attempt. Adverse flow or liquidity needs consecutive observations. A later emergency can cancel in-flight discretionary execution for the same position. The bounded exit retry delay applies when a fresh observation still supports the protective action. Failed quote attempts leave accounting unchanged. HOLD keeps the position, PROTECT tightens its preset stop, and EXIT requires matching live lifecycle, version and fresh evidence. |
| [adaptive_paper.py](../../../adaptive_paper.py) `estimate_exit`, `_check_exit_evidence`, `_sell`, `portfolio`; [db.py](../../../db.py) `AgentDatabase.get_state` | Integration changes add an injected clock and expiry checks before exit claim and settlement. A quote preview checks the full quantity and pinned route without a claim or settlement. The snapshot read can calculate UTC rollover without storing it. Existing legacy callers retain rollover persistence, and the E1–E4F checks and atomic trade write path remain in use. |
| [adaptive_runner.py](../../../adaptive_runner.py) `snapshot`; [tests/test_adaptive_runner.py](../../../tests/test_adaptive_runner.py) | Read-only view exposes lifecycle identity, holding duration, mark, separately timed executable quote estimate, net unrealized PnL, return peak/drawdown, market evidence and latest assessment/protection. Quote valuation and market marks expire independently. Tests verify no provider or rollover write is triggered by snapshot reads. |

The test policy used a five-second monitor cadence, eight-second market evidence TTL, ten-second quote TTL, two-second per-request timeout and three-second model timeout. The protection test measured dispatch within five **simulated** seconds from adverse market observation while discovery and model calls were stalled, the assessment queue was full and another lifecycle's exit quote was blocked. It also verified the unblocked position could settle. This is neither a live latency benchmark nor a guarantee of execution. The budget limits and thresholds in the tests are synthetic.

## Offline verification

**VERIFIED.** Source copies, temporary home and database paths under `/tmp`, a clean process environment and existing cached dependencies were used. The Milestone 1 seccomp runner confirmed IPv4/IPv6 socket creation was denied before importing pytest. Both provider and Decision 1 handlers were mocked. No credentials, external market or AI requests, dependency installs, real service launches or production databases were used.

| Run | Result |
| --- | --- |
| Final adaptive and E4C/E4D/E4E suites | **82 passed** in 9.64 s, including all 20 new runner cases and 31 Milestone 1 adaptive cases. |
| Baseline selected E1–E4 contracts, historical cases and Milestone 1 | **119 passed, 3 failed, 3 deselected** in 16.85 s. |
| Final candidate with same selection plus runner cases | **139 passed, 3 failed, 3 deselected** in 14.12 s. Same three failure IDs as baseline. |
| Bounded full-suite attempts | Baseline and candidate each reached the 25-second timeout with exit code 124. Full-suite green status remains **UNKNOWN**. |
| Static checks | Five changed Python files compiled from source and `git diff --check` passed. |

Exact local verification invocations follow. The shell wrapper launches Python 3.12.13 with the existing cache, seccomp runner, disabled plugin autoload, explicit pytest-asyncio plugin and a temporary `--basetemp`. The selected-contract and exclusion lists are the ones described in [CDX-001](CDX-001_milestone_1_response.md). The three selected TestClient cases were deselected in both comparison runs.

```bash
bash /tmp/chibi-cgpt002-test.sh candidate -q tests/test_adaptive_runner.py tests/test_adaptive_paper.py tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py tests/test_e4e_safety_freshness.py
bash /tmp/chibi-cgpt002-test.sh baseline -q -k "$(cat /tmp/chibi-cgpt001-no-testclient-filter)" $(cat /tmp/chibi-cgpt001-contract-list) tests/test_adaptive_paper.py
bash /tmp/chibi-cgpt002-test.sh candidate -q -k "$(cat /tmp/chibi-cgpt001-no-testclient-filter)" $(cat /tmp/chibi-cgpt001-contract-list) tests/test_adaptive_paper.py tests/test_adaptive_runner.py
bash /tmp/chibi-cgpt002-bounded-baseline.sh baseline -q
bash /tmp/chibi-cgpt002-bounded-candidate.sh candidate -q
```

The unchanged failures are the insider-scanner fallback hard-stop case, outcome-tracker paper fee deduction case and soak-readiness telemetry/reentry case. No legacy fixture was edited to change those results.

## Limits and next gate

- Market samples use local request timestamps where the provider contract exposes no sample timestamp. Candle-derived volatility and social narrative remain unknown in the initial runner. Closed-candle checks in the execution boundary remain available for candle-bearing approvals.
- The scheduler, assessment history and protective policy state are in memory. Restart can resume the financial book and durable fills, but requires new market evidence and reconstructs monitoring state. The bounded runner event history is distinct from the durable trade and exit-attempt records. Provider response body caps and persistent retention policy need separate runtime design.
- Timeouts and priority tests cover cooperative asynchronous handlers and the injected clock. Provider quotas, actual timing, paper risk and quote settings, experiment design and startup await separate approval. No market edge was assessed.
- Rollback is a revert of the implementation commit on `dev_3`, preserving the experimental DB and review evidence. No deployment or production migration occurred.

Stop at **independent review**. Milestone 3 and provider-backed operation remain pending.
