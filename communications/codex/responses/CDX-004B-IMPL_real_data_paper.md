# CDX-004B-IMPL — Offline Metis candidate receipts and attempt limits

**Outcome.** A bounded offline subset is ready for independent review. The explicitly selected Metis candidate policy can inspect a synthetic no-taker quote and calculate conservative simulated output. Candidate settlement, scheduling, and provider-backed startup remain gated. [Directive](../../chatgpt/directives/CGPT-004B-IMPL_real_data_paper.md) · [Evidence review](../../chatgpt/reviews/REV-004B-EVIDENCE_router_shield.md)

**VERIFIED.** The operator authorized Class C offline implementation, tests, and publication. The directive's evidence baseline was `bed5b729678b0666322ce17a566a7188f0f27606`. The clean synchronized implementation base was `6917f01a14c4946ec36a67dbe3c477789f7ebd76`. Implementation commit `abda5dede02276a5ecc11c1d8be5373ce1adcc9f` was developed and tested in a temporary archive of the base. Zero provider requests, credential access, existing database or WAL access, dependency installations, transactions, or service launches.

## Implementation

| File | Change |
| --- | --- |
| [adaptive_quote.py](../../../adaptive_quote.py) | Validates the Metis ExactIn candidate shape, exact amounts and mint identity, directed acyclic routes, per-input-group splits, bounded rounding, and exact integer terminal reconciliation. Keeps terminal, quoted, minimum and simulated output distinct and records fee metadata. Normalizes impact, rejects inconsistent representations, and exposes monotonic age and UTC expiry checks. |
| [adaptive_quote_transport.py](../../../adaptive_quote_transport.py) | One synthetic Jupiter GET through an injected mock transport. Fixed query keys, bounded response, three-second total timeout, sanitized failures, no redirects or retries, and 429 backoff. |
| [adaptive_budget.py](../../../adaptive_budget.py) | Atomic rolling and session attempt caps, separate ordinary and protection allocations, deadline and cadence checks, and conservative remaining-horizon reserve calculation. |
| [adaptive_paper.py](../../../adaptive_paper.py) | Explicit `metis_candidate` receipt-inspection seam. Strict execution is the default and retains its ownership-marker hashing. The candidate rejects unverifiable block-height expiry, settlement, and resume. |
| [adaptive_runner.py](../../../adaptive_runner.py) | Rejects the inspection-only candidate profile before constructing the runner runtime. |
| [tests/test_adaptive_quote.py](../../../tests/test_adaptive_quote.py), [tests/test_adaptive_paper.py](../../../tests/test_adaptive_paper.py) | Sample-shaped split BUY and multi-hop SELL, invalid quote cases, expiry and age, attempt concurrency and shutdown horizon, redirect and 429 handling, and integration with candidate settlement disabled. |

**INFERRED.** The accepted fee calculation is limited to the sampled integer pattern. The BUY terminal difference is in BONK while the reported fee mint is WSOL, leaving the charge denomination and general fee inclusion unresolved. The validator rejects unsupported router and leg-fee shapes. Simulated output is the smaller of the threshold and the quoted output reduced by 25 bps, rounded down in atomic units. Candidate output stays outside the position and ledger paths.

## Verification

**VERIFIED.** Tests used cached dependencies, a stripped environment, archived source without `.env`, temporary test directories, and a launcher that denies IPv4/IPv6 sockets. The temporary launchers impose a 120-second limit.

- `bash /tmp/chibi-004b-tests.sh candidate -q tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_runner.py` — **90 passed** in 6.12 s.
- `bash /tmp/chibi-004b-tests.sh candidate -q tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_runner.py tests/test_e[1-4]*.py tests/test_scanner_and_safety.py` — exit 124 after partial progress.
- `bash /tmp/chibi-004b-tests.sh candidate -q tests/test_e1_pool_identity.py tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py` — exit 1 with partial progress and no summary captured.
- `bash /tmp/chibi-004b-tests.sh candidate -q` — exit 124 after two failure markers. The two historical E1 report tests were rerun on the base and candidate with `-q --tb=line`, using `/tmp/chibi-004b-baseline.sh` and `/tmp/chibi-004b-tests.sh` respectively. Both revisions reproduced both failures. In `reports/phase_e1_pool_identity/test_e1_pool_identity.py`, `test_e1_pool_identity_full_lifecycle_watchlist_to_settlement` had no pending order, and `test_e1_missing_or_invalid_pair_address_rejects_breakout_ignition` reached the ineligible OHLCV source guard before the expected identity rejection. Full regression remains incomplete.
- `git diff --cached --check` — passed for the implementation. Frontend typecheck, build, and lint were not run. The frontend had no changes.

## Remaining gates

Candidate atomic settlement and lock-time revalidation, BUY safety and drift integration, fee sensitivity and ledger provenance, additional real-data provider contracts, and candidate data-mode telemetry remain incomplete. The attempt counter currently charges receipt inspection only. Protection polling, exit priority, entry admission, durable session accounting, and restart and shutdown reconciliation require integration and verification. Candidate execution and resume stay disabled while those gates are open. Shield remains unavailable, RugCheck severity unverified, and no router is qualified for real provider entry or exit.

Independent review of the offline subset is next. Startup, provider qualification, smoke-test spend, and deployment require separate authorization.
