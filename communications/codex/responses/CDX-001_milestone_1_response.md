# CDX-001 — CGPT-001 paper runtime and financial integrity

**Outcome.** Class C Milestone 1 implementation and offline verification are complete within the scope below. The next gate is independent review. No provider-backed readiness or profitability was evaluated.

- Audited application source: `e64c5dd13d11204150ee432c26eec7857196979e`
- Implementation base: `d5e337db6834bf95dc5aad0c3934f92d72e14e72`
- Implementation commit: `46df18edb2651605c11333175eabb119d29f9c55`
- Directive: [CGPT-001](../../chatgpt/directives/CGPT-001_milestone_1_paper_runtime.md)

**VERIFIED.** The clean linked `dev_3` worktree matched origin at the implementation base. Fast-forward-only synchronization reported up to date. Relative to the audited source, the base changed only communication files and the collaboration command protocol in AGENTS.md. The operator directly approved the directive after the branch check. The separate dashboard worktree was preserved.

## Implementation

| File and entry points | Result |
| --- | --- |
| [adaptive_paper.py](../../../adaptive_paper.py) `load_adaptive_profile`, `AdaptivePaperRuntime.__init__`, `_open_database` | An explicit strict JSON paper profile uses init-only settings and accepts no credentials or endpoints. It requires canonical absolute config and experimental database paths. First initialization uses a fresh directory. Explicit offline resume requires the ownership marker, matching profile and exclusive directory lock. The approved sizing defaults are 3 SOL cash, 0.10 SOL per trade, 10 positions, 1 SOL nominal exposure and 0.50 SOL cash reserve. Fee, daily loss, approval, safety and quote policy limits require explicit inputs. Linux directory locking and a single runtime owner are design choices. |
| [main.py](../../../main.py) `_entrypoint` | An adaptive CLI opt-in requires both paths, validates paper configuration, and stops before database initialization or service startup. The executable seam requires an injected mock handler mapped to synthetic endpoints. The ordinary legacy entrypoint retains its prior startup path. |
| [adaptive_paper.py](../../../adaptive_paper.py) `approve`, `invalidate_approval`, `execute`, `_buy`, `_quote` and [executor_node.py](../../../executor_node.py) E4A/E4E validation helpers | Typed BUY and full SELL dispatch excludes whale, reentry, legacy and partial exits. The legacy executor rejects the adaptive order label. Each entry binds order ID, amount, mint, pool/DEX, evidence version, price and timestamps. New evidence can replace or revoke in-flight approval. When candle evidence is supplied, closure and provenance are checked against the pinned pool and approval time. The adaptive entry explicitly invokes existing E4 approval, quote and safety controls. Execution checks fresh RugCheck/Shield and Jupiter v2 evidence, distinguishes unavailable from confirmed unsafe, and checks the quoted mints/quantity, drift, slippage, impact, expiry and verifiable Metis pinned route. A buy also rechecks approval, safety age, daily loss and reserved cash at settlement. |
| [adaptive_paper.py](../../../adaptive_paper.py) `observe`, `_sell`, `_settle` and [state_ledger.py](../../../state_ledger.py) `reserve_buy_slot`, `apply_trade_settlement` | The chart collection is the authoritative adaptive book. Observations update only existing lifecycle/versions under the ledger lock. BUY reservation counts open and pending exposure and fees, checks slots, cash reserve, daily loss and duplicate mint. A prior settled BUY prevents reentry. Full exits use a lifecycle-wide claim and revalidate quantity/version. Unavailable or invalid quotes leave the position and accounting intact, record retryable attempts, and release the claim. Quote evidence, order ID, trade row, cash, fees, PnL and position changes are written in the same transaction. The durable order key prevents replay after reopening the experimental database. Legacy readers and live reconciliation remain intact. |
| [tests/test_adaptive_paper.py](../../../tests/test_adaptive_paper.py) | Mocked profile checks, unsafe/unavailable safety, quote guards, collateral and exposure races, stale approvals and observations, exit retry and cancellation, restart/replay, exact fee reconciliation and fault-injected rollback. |

The runtime accepts deterministic entry evidence from its caller. Candidate acquisition, authoritative provider-bound evidence construction, discretionary decisions, and independent monitor scheduling belong to the later milestones. Failed exit attempts remain open for a later retry. An exit attempt is distinct from a fill.

## Offline verification

**VERIFIED.** Test commands used tracked-source copies under `/tmp`, a clean process environment and temporary home, an explicit temporary database root, and existing cached Python dependencies. No dependency install was performed. The Python 3.12.13 launcher loaded a Linux seccomp filter rejecting non-Unix socket creation and probed that IPv4 and IPv6 socket creation returned EPERM before importing pytest. Adaptive tests used `httpx.MockTransport`. No service, real provider request, production database, or credential was used. The regression comparison selected cached FastAPI 0.120.4, Starlette 0.49.3, AnyIO 4.13.0, pytest 9.0.3 and pytest-asyncio 1.4.0.

| Run | Result |
| --- | --- |
| Final focused adaptive and E4C/E4D/E4E command | **62 passed** in 9.21 s, including 31 adaptive cases. |
| Baseline selected E1–E4 and three historical cases | **88 passed, 3 failed, 3 deselected** in 13.07 s. |
| Final candidate, same selection plus adaptive cases | **119 passed, 3 failed, 3 deselected** in 14.06 s. Same three failed cases as baseline. |
| Full suite attempts | Verification incomplete. Baseline and candidate stalled in the offline harness. A traced baseline timeout reached the FastAPI TestClient/AnyIO blocking portal in E1 historical export. The selected contract reruns deselected the direct TestClient cases. Broader attempts with those cases filtered also did not finish within their time limit. |
| Static checks | Changed Python files parsed and `git diff --check` passed. |

Exact focused and regression commands executed on the laptop are below. The local launcher installed the network guard, set `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, then invoked pytest with `-p pytest_asyncio.plugin -p no:cacheprovider` and a fresh `--basetemp` per run.

```bash
bash /tmp/chibi-cgpt001-test.sh candidate -q tests/test_adaptive_paper.py tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py tests/test_e4e_safety_freshness.py
bash /tmp/chibi-cgpt001-test.sh baseline -q -k "$(cat /tmp/chibi-cgpt001-no-testclient-filter)" $(cat /tmp/chibi-cgpt001-contract-list)
bash /tmp/chibi-cgpt001-test.sh candidate -q -k "$(cat /tmp/chibi-cgpt001-no-testclient-filter)" $(cat /tmp/chibi-cgpt001-contract-list) tests/test_adaptive_paper.py
```

The contract list contains `test_e1_pool_identity.py`, `test_e2a_exit_integrity.py`, `test_e2a_watching_reentry.py`, `test_e2b_fee_accounting.py`, `test_e3a_candle_eligibility.py`, `test_e3b_cache_provenance.py`, `test_e3c_parser_cache_admission.py`, `test_e4a_approval_quote_integrity.py`, `test_e4b_execution_pool_integrity.py`, `test_e4c_reservation_risk.py`, `test_e4d_transaction_reconciliation.py`, `test_e4e_safety_freshness.py`, and the following exact node IDs. The filter was generated from top-level test functions containing direct `TestClient` references. Three selected tests matched it, covering E1 historical export and two E2B telemetry cases. Historical lifecycle accounting code remains unchanged.

- `tests/test_insider_scanner.py::test_unconditional_hard_stop_loss_on_leg2_reentry_chart_and_whale_positions_at_minus_11_75_pct` — the expected fallback sell count failed.
- `tests/test_outcome_tracker.py::test_paper_tx_fee_sol_deducted_on_buy_partial_sell_and_sell` — BUY result lacked `sol_balance` after pool identity rejection.
- `tests/test_soak_readiness.py::test_signal_and_telemetry_completeness_mc_usd_exact_quote_and_live_momentum_cache` — reentry did not produce a pending order.

No legacy fixtures were changed. Full-suite green status remains **UNKNOWN**.

## Rollback and review

If independent review requires rollback, revert the implementation commit on `dev_3` and preserve the experimental DB and evidence separately. There is no production migration or deployment to roll back. Operator approval for this milestone covers the offline seam, tests and publication only. Provider keys, quotas, runtime risk settings, monitor deadlines, service startup and Milestones 2–3 remain outside the approval. The next gate is independent review of financial invariants, remaining regression coverage, and the timeout reproducer.
