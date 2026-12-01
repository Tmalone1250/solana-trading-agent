# CDX-004C-CONFIG — Private configuration prepared, startup NO-GO

**VERIFIED.** Operator-authorized Class C preparation for CGPT-004C-CONFIG. Directive base `0b546ef0e20404819e00caf55a01ec7f32b51975`, synchronized and tested source `426ec4f2a297c1e0a5b1847f56366f78d7a1a4b6`, launcher implementation `2ad0db5c1f3304d3d0ab1074c799656efb5d4826`. This report is the only repository change. The worktree was clean on Amaterasu before preparation. [Directive](../../chatgpt/directives/CGPT-004C-CONFIG_final_configuration.md) · [Launcher review](../../chatgpt/reviews/REV-004C-PREP_operational_launcher.md)

## Host and credentials

- **VERIFIED.** Amaterasu, Linux x86_64 LP64 with 208-byte timex, cached Python 3.12.13, DuckDB 2.0.0, HTTPX 0.28.1 and Pydantic 2.14.4. The local CA bundle loaded. The canonical private directory is on internal ext4, with about 216 GiB and 29.0 million inodes available. The private directory was owner-controlled, nonsymlinked, and mode 0700. The credential file was regular, single-link, nonsymlinked, current-user-owned, and mode 0600.
- **VERIFIED.** The existing presence checker returned Jupiter `UNREADABLE` and Gemini `UNREADABLE` in both executions, including the approved unsandboxed filesystem run. **UNKNOWN.** Which condition caused the checker to refuse the file. The operator can verify that the private file uses the two exact single-line, unique dotenv assignments supported by the parser. Credential values were never exposed, passed into transport, or sent to providers. **OBSERVED.** The prior prep recorded mode 0777 on the Toshiba copy. Treat potentially exposed credentials as candidates for rotation and securely retire the original copy after checking dependencies. The original was left untouched. [Credential checks](../../../adaptive_paper_credentials.py) · [Prior prep](CDX-004C-PREP_operational_launcher.md)
- **OBSERVED.** Two samples at 2026-12-01 15:19:01.445205–15:19:01.595416 UTC returned TIME_OK, flags 0, maximum error 110,477 µs and estimated error 5,341 µs. UTC/monotonic elapsed discrepancy was 0.000013177 s. The two kernel error limits passed the ratified 250,000 µs ceiling. Absolute UTC accuracy remains unknown. The local TCP view showed no listeners on 3000 or 8002 during the sample. No clock network requests or socket binds were made. [Clock guard](../../../adaptive_linux_clock.py)

## Provisional configuration on Amaterasu

| Item | Verified value |
| --- | --- |
| Actual adverse store | `/home/tmalone1250/.chibi/safety/owned.actual-safety` |
| Store owner UUID | `64f94b8a-8b67-4180-a767-4c4b5c5d45f8` |
| Plan | `/home/tmalone1250/.chibi/config/session.actual-paper.json` |
| Normalized plan SHA-256 | `29aeaf5fc27c062e31de4efd8e5d239089ea7fb0e3bbfc428413099eee707a57` |
| Profile | `/home/tmalone1250/.chibi/config/profile.actual-paper.adaptive.json` |
| Normalized profile SHA-256 | `0a2437130c775512305851bacf74b4120ee288865cc430bf00744f422c0b76dd` |
| Mode and session UUID | `paper`, `new`, `70aa0fed-bedb-4d58-9432-069df8da5a65` |
| Canonical intended DB | `/home/tmalone1250/.chibi/sessions/70aa0fed-bedb-4d58-9432-069df8da5a65/session.actual-paper.adaptive.duckdb` |

**VERIFIED.** `AdverseStore.provision` created one fresh `actual-market-paper-205-v1` store. The config and store files are 0600, directories are 0700, and the store directory contains only `safety.sqlite`. The session directory is absent. Keep the store and owner stable across sessions. The plan and profile use the reviewed fixture values with local paths and UUIDs. [Plan example](../../../dashboard/examples/session.actual-paper.json) · [Profile example](../../../dashboard/examples/profile.actual-paper.adaptive.json)

**VERIFIED.** The profile and fixed runtime contract carry 3 SOL simulated start, 0.1 SOL size, one position, 1 SOL nominal exposure, 0.5 SOL reserve, and 0.03 SOL session entry halt. Metadata, market and approval freshness are 15 s, quote freshness 5 s, estimated slot age 45 s and local mint evidence age 60 s. Drift limits are 1% and 1.5% worst case, impact 1%, and slippage 50 bps. Existing settlement and simulated quote treatment were carried forward, including 0.00001 SOL per side. [Approved runtime and evidence contract](../../chatgpt/directives/CGPT-004B-REAL-IMPL-3_transport_runtime.md) · [Settlement](../../../adaptive_candidate_settlement.py)

**Proposed for ratification.** The complete frozen plan is provisional. The values below come directly from the committed fixture, with no tuning. Some common `RunnerPolicy` fields are carried for schema compatibility. Actual runner cadence and request ceilings are independently enforced by the candidate protection and budget code.

| Policy fields | Proposed fixture values |
| --- | --- |
| Liquidity and protection | Minimum liquidity USD 1,000, hard loss 10%, tightened loss 5%, liquidity drop 50%, sell pressure 80%, minimum flow count 10, adverse confirmations 2 |
| Candidate queue and evidence | Capacity 4, residence 180 s, discovery/source batches 4/4, queue 4, AI/monitor/preview workers 1/1/1, history 120, material change 10%, evidence age 15 s |
| Runner throttles | Window 60 s, discovery/monitor/preview/entry/exit/model request settings each 5, request/model timeouts 3/3 s, discovery/monitor intervals 60/5 s, retry/max retry 1/60 s |
| Additional profile fields | Daily loss fraction 10%, minimum block headroom 5, safety age 60 s |

## Activation boundary and prospective smoke

**VERIFIED.** Credential validation stopped the inactive grant proposal. The source still hard-denies activation before startup reads or side effects. For the next review, the existing grant contract requires exact source-pinned owner, session UUID, canonical DB, normalized digests, startup mode, `start_before` and `stop_at`. Select the UTC deadline only after authorization. For a new grant, propose `stop_at = start_before + 960 s +` a separately reviewed bounded initialization allowance, and require the journal's actual cutoff to fit within that grant. The journal freezes entry and shutdown at its own start +900 s and +960 s. Preserve the pre-DB exclusive claim and transport cutoff checks. Recovery must bind the same original journal, DB, UUID and journal horizon, with separately reviewed exit-only mode and plan digest. The offline recovery exercised protected SELL independently of BUY safety, with no fresh-budget restart. [Grant binding](../../../adaptive_actual_paper.py) · [Runtime](../../../adaptive_paper.py) · [Runbook and future commands](../../../dashboard/ACTUAL_PAPER_READINESS.md)

**VERIFIED.** The future launcher command is `python -m adaptive_actual_paper --start PLAN --session-mode new --credentials-file FILE`. Recovery substitutes the separately reviewed recovery plan and `--session-mode exit-only`. Dashboard launch needs its own approval and orchestration. The launcher provides no HTTP listener, and the existing Next route expects loopback telemetry on port 8002.

1. **HYPOTHESIS.** One frozen actual-market paper session can obtain bounded evidence and settle simulated lifecycles through the quote and protection contracts.
2. **Cohort and horizon.** All candidates admitted by the frozen policy in one 900 s entry window, followed by 60 s shutdown. Record denied and missing observations and unresolved exposure.
3. **Metric.** Net simulated SOL per complete lifecycle and session reconciliation after quote-derived simulated fills and fees, within the approved capital and reserve constraints. Actual provider costs and executable real-money outcomes remain unknown. Actual SOL exposure is zero.
4. **Success.** Journal and account reconcile, quote and data identities match, limits hold, and any exercised exit respects reserved capacity and durable intent. Unexercised paths are INCONCLUSIVE.
5. **Stop rules.** Halt ordinary entry on integrity, clock or reserve failure, protection loss, unexpected 429 or unexpected or unverified spend. Preserve exit intent and permit only already-authorized bounded protection within the original cutoff.
6. **Maximum effort.** One session with no strategy changes or automatic renewal. The contract permits 45 ordinary and 160 protected attempts, 205 total. Rolling limits are ordinary 9 and global 19. Ordinary provider caps per session are Jupiter 13, DexScreener 12, Gecko 5, Gemini 5, RPC 10, with rolling caps 4/2/1/1/2 respectively. Protected Jupiter and DexScreener have 64/96 session and 4/6 rolling caps. Combined provider limits are Jupiter 77, DexScreener 108, Gecko 5, Gemini 5 and RPC 10. Protection cadence is 15 s quotes and 10 s market with a 5 s local polling target. These are proposed attempt ceilings for the smoke. **UNKNOWN.** Account quotas, credit consumption and spend.

## Verification and next gate

- **VERIFIED.** In a clean source archive with stripped environment, cached dependencies and IPv4/IPv6 socket creation denied and tested, `python -m adaptive_actual_paper --check-config /home/tmalone1250/.chibi/config/session.actual-paper.json` via the module runner returned `ACTUAL_PAPER_CONFIG_STRUCTURE_VALID; ACTIVATION_DISABLED`. A separate read-only check confirmed normalized digests, owner/session identity, absent session directory and filesystem modes. No existing DB/WAL was opened.
- **VERIFIED.** Under a 90-second timeout, `pytest -q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=/tmp/chibi-004c-config.B8DHh9jZ/tests tests/test_adaptive_004c_launcher.py tests/test_adaptive_actual_readiness.py` in the same network-denied archive passed 35 tests in 2.52 s. **OBSERVED** in prior prep, 316 focused backend and five frontend tests passed. Full regression and lint remain open, including the prior timeout, three matching historical failures, and lint setup blocker. [Prior checks](CDX-004C-PREP_operational_launcher.md)
- **Next gate.** Independent review of the provisional policy and host evidence. Resolve both credential presence statuses, confirm provider account quotas and maximum acceptable cost, ratify remaining policy and approve the exact single-session grant before separate authorization for provider usage, startup and dashboard launch. Startup remains **NO-GO**. No provider calls, active grant, claim, session DB, service or listener were created.
