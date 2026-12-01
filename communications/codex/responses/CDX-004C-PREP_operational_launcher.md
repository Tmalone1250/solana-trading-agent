# CDX-004C-PREP — Gated launcher and Amaterasu preflight

**VERIFIED.** Startup remains **NO-GO**. Directive base `6ccebb31081ca42e37b58649ab39065d8e075743`, synchronized source `518c64527b732de14b4f7ae4a91114b32faafebb`, implementation `2ad0db5c1f3304d3d0ab1074c799656efb5d4826`. The operator approved offline implementation, bounded host inspection and publication. Actual session launch and provider spend require a separate gate. [Directive](../../chatgpt/directives/CGPT-004C-PREP_operational_launcher.md)

| Files | Verified change |
| --- | --- |
| [Launcher](../../../adaptive_actual_paper.py), [paper runtime](../../../adaptive_paper.py), [protection](../../../adaptive_candidate_protection.py), [runner](../../../adaptive_candidate_runner.py) | Explicit new versus exit-only selection, hard denial before reads or side effects, one runtime owner, SIGINT/SIGTERM entry halt, independent protection drain, and deterministic task and DB cleanup. Unresolved exit intent survives cancellation or cutoff. |
| [Restricted transport](../../../adaptive_contract_transport.py), [budget](../../../adaptive_budget.py), [adverse store](../../../adaptive_adverse_store.py) | Future one-session grant binds owner, plan/profile, startup mode, DB, session UUID and UTC horizon. Fresh startup consumes an exclusive durable claim before creating the DB. Requests use the bound journal and cap their deadlines by the remaining horizon. Wrong session journal and duplicate grant claims fail closed. |
| [Credentials](../../../adaptive_paper_credentials.py), [Linux clock](../../../adaptive_linux_clock.py) | Bounded owner-only parsing for `JUPITER_API_KEY` and `GEMINI_API_KEY`, presence-only inspection, guarded in-memory loader, and candidate clock-error ceilings of 250,000 µs each. Existing UTC/monotonic discontinuity threshold remains 0.25 s. |
| [Runbook](../../../dashboard/ACTUAL_PAPER_READINESS.md), [plan example](../../../dashboard/examples/session.actual-paper.json), [profile example](../../../dashboard/examples/profile.actual-paper.adaptive.json), [launcher tests](../../../tests/test_adaptive_004c_launcher.py), [readiness tests](../../../tests/test_adaptive_actual_readiness.py) | Read-only preflight and exact denied future invocation, provisioning and recovery instructions, nonsecret example files, and network-denied checks. |

## Amaterasu preflight

- **VERIFIED.** Hostname Amaterasu, clean linked `chibi-dev` worktree at synchronized source, and preserved separate original checkout. Linux 64-bit and 208-byte timex structure. Host Python 3.14.4, cached test Python 3.12.13, Node 26.11.1 and cached backend/dashboard dependencies. Linux CA bundle readable. The workspace filesystem showed 727 GiB available and 761,780,039 free inodes. Temporary private stores were verified in fixtures. The worktree directory is broadly accessible and an operational private storage path remains to be chosen and provisioned separately.
- **OBSERVED.** No listeners on TCP 3000 or 8002 were seen in the inspected local process network view. The `ss` netlink query was unavailable. No ports were bound or services started.
- **VERIFIED.** The linked worktree's `.env` is a regular file owned by the current user, ignored and untracked, with permissions 0777. The private-file check refused to read its contents. `JUPITER_API_KEY=UNREADABLE`, `GEMINI_API_KEY=UNREADABLE`. No secret values loaded, printed, copied, changed or validated against providers. No other credential location was searched.
- **OBSERVED.** Two local kernel samples showed TIME_OK, flags 0, maximum error 115,840 µs and estimated error 4,034 µs. UTC and monotonic elapsed time differed by about 0.00000669 s over the short sample. These readings were within the proposed ceilings. Service-level synchronization history was unavailable through the local bus. Kernel estimates and this short sample do not establish absolute clock accuracy. The proposed bound uses the same quarter-second scale as the existing discontinuity check and is small relative to the 15-second slot-age proxy margin. Operator ratification remains pending. [Linux adjtimex interface](https://www.man7.org/linux/man-pages/man2/adjtimex.2.html)

## Verification and readiness

**VERIFIED.** The offline launcher exercised both signals, partial startup cleanup, cancellation with durable exit intent, same-journal exit-only recovery with the BUY safety store absent, and an expired horizon with no further dispatch. The successful protected drain reconciled one lifecycle to 2.99973 SOL cash. The cutoff test retained the pending intent and 2.89999 SOL cash with the position unresolved. A late dispatch test charged the attempt durably and denied I/O after cutoff. These were fixture results.

**VERIFIED.** Cached Python 3.12 and verified IPv4/IPv6 socket denial, stripped environment, isolated temporary stores. `bash /tmp/chibi-004c-prep-shard.sh <arguments>` invoked `pytest -q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated>` under a per-shard 120-second limit.

| Exact arguments | Result |
| --- | --- |
| `tests/test_adaptive_004c_launcher.py` | 25 passed |
| `tests/test_adaptive_actual_readiness.py` | 10 passed |
| `tests/test_adaptive_contract_runtime.py` | 30 passed |
| `tests/test_adaptive_evidence_safety.py tests/test_adaptive_mint_evidence.py tests/test_adaptive_quote.py` | 85 passed |
| `tests/test_adaptive_paper.py -k 'not candidate'` | 42 passed |
| `tests/test_adaptive_paper.py -k candidate` | 43 passed |
| `tests/test_adaptive_runner.py` | 40 passed |
| `tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py` | 27 passed |
| `tests/test_e4e_safety_freshness.py` | 14 passed |

**VERIFIED.** 316 focused backend tests passed. Socket-denied `node --test --test-isolation=none dashboard/tests/adaptive-telemetry.test.mjs` passed five. Diff check passed. Full regression and lint were not rerun. The prior review recorded a 120-second full-suite timeout, an interactive ESLint setup prompt, and matching base/implementation failures in the insider exit, fee accounting and soak telemetry tests. Zero operational provider calls, service starts, actual session activation or existing DB/WAL access. [Prior verification](CDX-004B-REAL-IMPL-4_transport_readiness.md)

**UNKNOWN.** Account quotas, billable units and provider cost. The proposed fixed ceiling is one 900-second entry plus 60-second shutdown window, with 45 ordinary and 160 protected attempts. Per-provider totals are Jupiter 77, DexScreener 108, Gecko 5, Gemini 5 and RPC 10. These constrain attempt counts. They provide no dollar cap or evidence of profitability. Actual provider charges and actual network fees remain unknown. [Provider qualification](CDX-004B-QUAL_provider_contracts.md)

**Next gate.** Independent readiness review. Resolve private credential access, ratify the proposed clock bound, confirm provider quotas and authorized spend, and review a source-pinned grant for the exact session before a separately authorized 4C start. Dashboard listeners and deployment remain separate. [Runbook](../../../dashboard/ACTUAL_PAPER_READINESS.md)
