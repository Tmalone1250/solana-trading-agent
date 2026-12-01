# CDX-004B-IMPL-3C — Synthetic restart recovery

**Outcome.** Explicitly opted-in synthetic sessions can reopen the same budget and reconcile existing exposure and pending exits. A resumed runtime is exit-only. [Directive](../../chatgpt/directives/CGPT-004B-IMPL-3C_durable_recovery.md)

**VERIFIED.** Directive source base `eb5099fa9f330501432f02f13c12a70b4d19d7e5`. Synchronized development base `92a0e871d6f11739a258b49fec322142f32c404e`. Implementation `cefb799d463969e2fbefdd01396997d80b8d33c2`. Development and verification ran from an isolated Git archive. The operator approved offline implementation, testing, commits, push and report publication.

| Changed file | Evidence |
| --- | --- |
| [adaptive_budget.py](../../../adaptive_budget.py) | Replays the original session and validates identity, deadlines, journal head, sequence, prior charges, clock bounds, provider caps and 429 records. Writes each charge and its journal-head advance in one transaction before I/O. Reconstructs ordinary and reserved counts, rolling windows, cadence, backoff and budget entry halt. |
| [adaptive_paper.py](../../../adaptive_paper.py) | Requires synthetic opt-in, an injected UTC clock and exclusive ownership to reopen. Reconciles synthetic fills with the trades ledger, cash, position quantity/version and pending intent. Rejects contradicting records. Clears only an already-settled matching intent. Resumed BUY is blocked and approvals, quotes and claims start empty. |
| [adaptive_candidate_protection.py](../../../adaptive_candidate_protection.py) | Restores the original hard-stop threshold when present, prioritizes pending exits and fetches fresh quotes. When the threshold is absent, the scheduler preserves pending and bounded shutdown exits and reports degraded protection during the entry window. |
| [db.py](../../../db.py) | Adds an opt-out from schema creation and state initialization so synthetic recovery validates the existing schema without silently creating missing tables. Strict resume uses the original default. |
| [tests/test_adaptive_paper.py](../../../tests/test_adaptive_paper.py) and [tests/test_adaptive_quote.py](../../../tests/test_adaptive_quote.py) | Cover abrupt process loss and replay, journal truncation and invalid events, duplicate session, rollback and discontinuity, restored limits, exclusive ownership, ordinary exhaustion, retry with a fresh quote, settled versus contradictory intents, entry denial and bounded shutdown. |

## Clock and recovery policy

**VERIFIED.** Replay uses durable elapsed intervals. A new process anchors them to its own monotonic clock; time between process runs gives no credit toward rolling limits, cadence or backoff. Original UTC deadlines remain in force. The recovered monotonic deadline also accounts for the wall-clock age at reopening. A forward gap at reopen can only shorten the horizon. UTC rollback behind durable evidence rejects resume, and a UTC/monotonic discrepancy exceeding two seconds in the resumed process blocks further activity in that process. Without an independent trusted clock, an unobserved clock change during downtime cannot be distinguished from a genuine gap. The policy assumes the explicitly injected UTC clock gives a usable current UTC bound and retains the stricter throttle evidence regardless.

**VERIFIED.** The prior fixture schema lacks the journal-head and protection metadata required for this recovery path. Such databases require a separately designed migration and fail closed. Resumed sessions are exit-only because protection or entry state during the interruption cannot be re-established from process-local approvals and health. Claims and reservation bookkeeping are process-local. A resumed owner starts without claims, rejects any surviving same-process reservation, and gets a new receipt before settlement. The synthetic crash test exercises the durable journal itself. The open-position and pending-exit tests exercise a close and reopen of the fixture runtime.

## Verification

**VERIFIED.** `bash /tmp/chibi-impl3c-verify.sh` used cached Python 3.12 dependencies, a stripped environment, isolated temporary databases, seccomp network denial verified for IPv4 and IPv6, and a 120-second process bound. The focused invocation used:

```text
-q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated temporary directory>
tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_runner.py
tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py
tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py
tests/test_e4e_safety_freshness.py
```

**177 passed in 16.51 seconds.** Earlier verification runs passed 165 and 176. The staged implementation passed `git diff --cached --check`. Zero external provider calls and zero production credentials or databases accessed. Full regression and lint remain open.

**Next gate.** Independent review of the exit-only recovery policy and its clock assumptions. Remaining provider adapters, autonomous entry, IMPL-4, actual qualification, provider spend, real startup and deployment remain gated.
