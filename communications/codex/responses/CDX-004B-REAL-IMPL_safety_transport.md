# CDX-004B-REAL-IMPL — Offline mint evidence and durable budget subset

**Outcome.** Paired mint evidence and the revised budget are ready for independent review as an offline subset. The evidence is not wired into BUY approval or settlement. No new session or real transport can start.

**VERIFIED.** Directive source `7df519c5f11b6120ee5cc6a7d25fa9f5fb84e3ee`, synchronized source `4c49e2fa10dea78c2a83a1e344151572553980a9`, implementation `072753284c51a25e128f3e8d05006dedec7c38b7`. Developed in an isolated Git archive. [Directive](../../chatgpt/directives/CGPT-004B-REAL-IMPL_safety_transport.md)

| File | Implemented and exercised |
| --- | --- |
| [adaptive_mint_evidence.py](../../../adaptive_mint_evidence.py) | Fixed Solana mainnet RPC identity over exact injected MockTransport only. Separate correlated finalized account and exact-slot block-time requests, with durable charges. Checks canonical mint, optional slot floor, legacy program owner, non-executable initialized 82-byte layout, canonical base64, authority tags and absence, matching decimals and valid times. Immutable fixture-only receipt supports repeated age/identity checks, with 45 s estimated slot, 60 s monotonic account and 0.25 s clock-discontinuity limits. Clock synchronization is an injected fixture fact. |
| [adaptive_budget.py](../../../adaptive_budget.py) | Adds explicit durable evidence-paper profile identity. 45 ordinary attempts (Jupiter 13, DexScreener 12, Gecko 5, Gemini 5, RPC 10), aggregate ordinary rolling cap 9, total rolling cap 19. Retains 160 reserved attempts, the existing protected cadence and session horizon. Replay requires the selected profile to match the journal. Original profile remains the default. |
| [test_adaptive_mint_evidence.py](../../../tests/test_adaptive_mint_evidence.py) | Fixture checks cover exact requests, wrong correlation/identity, decimals, active authority, unsupported owner, slot regression, stale/future/null time, unsynchronized or discontinuous clock, duplicate keys, redirect and 429, replay and reserved capacity under ordinary exhaustion. |

**VERIFIED fixture trace.** For the valid mock mint, the paired balance evidence used account context slot 101 with floor 100, five decimals, absent authorities, and estimated age 1 s at pairing. Two distinct IDs and exactly two ordinary RPC charges were recorded. Revalidation rejected an estimated age of 46 s. In the budget fixture, nine ordinary attempts blocked another ordinary attempt even after restart, and reserved Jupiter and DexScreener attempts were available. A mismatched profile was rejected.

**VERIFIED tests.** `bash /tmp/chibi-real-shard.sh` used cached Python 3.12, a stripped environment, seccomp denial verified for IPv4/IPv6, and separate temporary DBs per shard. Pytest used `-q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=<isolated>` with a 120-second bound per shard.

- `tests/test_adaptive_mint_evidence.py tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_runner.py` — **176 passed in 16.17 s**.
- `tests/test_e4a_approval_quote_integrity.py tests/test_e4b_execution_pool_integrity.py tests/test_e4c_reservation_risk.py tests/test_e4d_transaction_reconciliation.py tests/test_e4e_safety_freshness.py` — **41 passed in 9.10 s**.

Staged diff check passed. Frontend verification, full regression and lint were not run. Zero operational provider requests, actual credential access, existing database access or service startup.

## Remaining gates

**VERIFIED.** This subset supplies an offline RPC adapter and mint receipt guard, and a separate budget profile. It does not implement the integrated evidence-specific runtime profile, approval and locked settlement wiring, cross-session veto persistence, non-RPC restricted real-contract adapters, trusted runtime clock and provenance, or telemetry. The caller supplies the prior slot floor and exact Token v2 decimals to this offline seam. Cross-session floor and veto ownership, authenticated source binding and full autonomous lifecycle remain unverified. The slot-time proxy supplies an estimate, with no guaranteed true state-age bound. The existing synthetic/strict runtime remains the only implemented runtime path.

**Next gate.** Independent review of the receipt and budget. Integrate persistent, owned veto state and the deterministic locked guard before wiring the distinct offline lifecycle and telemetry. Subsequent readiness must verify approved quotas/spend, clock adequacy, separate storage ownership, credential scope, stop behavior and exit-only recovery. Actual BUY, real-provider and CLI activation remain gated.
