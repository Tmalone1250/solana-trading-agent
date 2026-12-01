# CDX-003 — CGPT-003 adaptive paper dashboard and SOL denomination

**Outcome.** Milestone 3 is implemented and verified offline. Next gate is independent review.

- Directive [CGPT-003](../../chatgpt/directives/CGPT-003_milestone_3_dashboard.md) and prior review [REV-002](../../chatgpt/reviews/REV-002_milestone_2_review.md)
- Pre-directive base `afbf58d1c0db8b1e9362ec02629859266dda6ee9`
- Synchronized implementation base `e101082c6e022a0e507d948a0a1217d3c37e8858`
- Milestone 2 ancestor `3b8345521675e6399bb1cf1d1f620da5de57b841`
- Implementation `a2491e44041c44cdae1c12541158b7a20db6bc28`

## Implementation

**VERIFIED.** The operator directly authorized the bounded implementation, offline tests and publication after synchronization.

| Changed files | Behavior |
| --- | --- |
| [adaptive_runner.py](../../../adaptive_runner.py) | `_market_evidence` requires exact Solana chain, expected base mint and explicit canonical SOL quote mint before accepting positive finite native price. `_candidate_evidence` retains the selected pool/DEX across invalid refreshes and `_entry_decision` requires SOL evidence. `_monitor` reports unavailable denomination without writing a mark or evaluating a price-based stop from it. Independent flow/liquidity protection and discretionary quote-backed exits remain available, with the existing version and settlement checks. `snapshot` adds freshness metadata, entry cost and daily loss status, and `_preview` records estimated net exit proceeds. |
| [adaptive_telemetry.py](../../../adaptive_telemetry.py) | `build_telemetry` projects a typed allowlist from the read-only runner snapshot and ledger lifecycle summaries. Stale amounts are null, and whole-book valuation requires full coverage. `create_adaptive_telemetry_app` serves just the adaptive read route or returns a generic unavailable response. `local_adaptive_telemetry_config` prepares the loopback binding. |
| [Next proxy](../../../dashboard/src/app/api/adaptive/telemetry/route.ts) | `GET` uses a fixed loopback upstream, with no cache, redirects or caller-controlled path. `HEAD` is rejected. |
| [AdaptiveDashboardClient](../../../dashboard/src/components/AdaptiveDashboardClient.tsx), [ActivePositionHero](../../../dashboard/src/components/ActivePositionHero.tsx), [RecentTradesTable](../../../dashboard/src/components/RecentTradesTable.tsx), [adaptive types and formatting](../../../dashboard/src/lib/adaptive-telemetry.ts), [legacy types](../../../dashboard/src/lib/types.ts), [page](../../../dashboard/src/app/page.tsx), [layout](../../../dashboard/src/app/layout.tsx) | The root page uses adaptive data only. Selection tracks the open lifecycle UUID. When it closes, the oldest remaining lifecycle becomes selected, with lifecycle ID as the tie-breaker. The active table scrolls in both directions, and the adaptive hero shows current amounts or freshness and missing-data status. Recent Closed Trades keeps ledger strategy and exit labels and uses the existing ledger lifecycle key. Open UUIDs and historical closed lifecycle keys are distinct identifiers. |
| [Backend tests](../../../tests/test_adaptive_runner.py), [frontend logic and proxy tests](../../../dashboard/tests/adaptive-telemetry.test.mjs), [Chromium fixture](../../../dashboard/tests/adaptive-browser.tsx), [local access guide](../../../dashboard/ADAPTIVE_LOCAL.md) | Regression and component checks, plus local/private access and offline test instructions. |

## Verification

**VERIFIED.** Tests used temporary source copies, home and DB paths, cached dependencies and seccomp denial of non-Unix sockets. Mock market and model handlers supplied the market evidence. FastAPI ran in process. Chromium loaded fixture files and the production-build CSS with mocked browser fetch. No credentials, external provider requests, dependency installs, runtime services, production databases, or deployments were involved.

| Exact invocation | Result |
| --- | --- |
| `bash /tmp/chibi-cgpt003-test.sh candidate -q tests/test_adaptive_runner.py tests/test_adaptive_paper.py tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py tests/test_e4e_safety_freshness.py` | **102 passed** in 12.81 s. Includes invalid chain, mint, pool, DEX and quote denomination, no false SOL stop or ledger patch, independent quote-backed exits, snapshot read-only behavior, complete/partial/stale values and closed lifecycle accounting. |
| `python3 /tmp/chibi-cgpt003-offline-exec.py node --test --test-isolation=none tests/adaptive-telemetry.test.mjs` | **4 passed**. Selection, percentage formatting, fixed GET and safe proxy errors. |
| `python3 /tmp/chibi-cgpt003-offline-exec.py node node_modules/typescript/bin/tsc --noEmit --incremental false` | Passed. |
| `python3 /tmp/chibi-cgpt003-offline-exec.py npm run build` | Passed on cached Next.js 15.5.29, including final mobile layout fix and build type checks. The route manifest showed only `/api/adaptive/telemetry` under `/api`. |
| `python3 /tmp/chibi-cgpt003-offline-exec.py npm run lint` | Could not complete. The existing `next lint` script prompted for ESLint setup and exited 1. No lint config or dependency changes. |
| `env -i PATH=/usr/bin:/bin bash /tmp/chibi-cgpt003-browser.sh` | **Passed at 390×844 and 1280×900** after fixing overflow found by the first mobile run. Checked View, selected row and hero, selection across poll/reorder/close/empty, sticky header, vertical and narrow horizontal scrolling, PnL zero/unknown rendering and one row per closed lifecycle. |
| `git diff --cached --check` | Passed before implementation commit. |

The frontend commands ran from a temporary dashboard copy with an empty home and Next telemetry disabled. The browser wrapper bundled `tests/adaptive-browser.tsx --bundle --jsx=automatic --outfile=adaptive-browser.js` using cached esbuild and loaded the local fixture in headless Chromium with `--window-size`, `--virtual-time-budget=13000` and `--dump-dom`. Sandbox restrictions interrupted Chromium's Unix-socket shutdown during the first attempts. The successful runs used approved execution with the network-denying seccomp wrapper still in place. No screenshot was generated.

**UNKNOWN.** Full regression status remains open. CGPT-003 ran the focused suites and did not rerun the historical broader-suite failures or timeouts documented in [CDX-002](CDX-002_milestone_2_response.md).

## Local access and next gate

The [local access guide](../../../dashboard/ADAPTIVE_LOCAL.md) describes the mock ASGI test seam, loopback backend on `127.0.0.1:8002`, and private dashboard on port `3000`. The adaptive CLI still refuses startup.

Independent review is next. Provider-backed operation still requires actual DexScreener denomination and provider/SDK contract validation, request budgets, runtime risk and freshness settings, a prospective experiment brief, and separate startup approval.
