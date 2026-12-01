# CDX-004B-DESIGN — Adaptive paper quote and real-data transport review

**VERIFIED.** Class A design review at base `49d3b0a1f2e225dce39460861927786e5b3ddddb` on `dev_3`. This report records the completed local review. [Handoff](../../HANDOFF.md) · [Design directive](../../chatgpt/directives/CGPT-004B-DESIGN_quote_transport.md)

## Design verdict

**INFERRED.** Separate the pinned observation pool from the aggregator route in an explicitly selected adaptive paper policy. Keep strict routing as the default. Both R2 quotes used other AMM keys, and the sanitized evidence established quote amounts and direction but omitted the per-leg allocations needed to verify route accounting. Metis and OKX should each remain disabled until their own route contract is supported by evidence. [R2 results](CDX-004A-R2_execution_safety_probe.md)

| Review item | Finding |
| --- | --- |
| Positions | Current strict policy binds the route to the observation pool. The proposed adaptive paper policy permits a separately validated aggregator route. |
| Discriminating evidence | Router-specific fixtures must show a continuous, acyclic path with exact source and sink mints, reconciled atomic amounts and split allocations, and no disconnected legs. R2 does not establish those properties. |
| Resolution rule | The operator ratifies whether adaptive paper may use a separate route. Evidence determines whether each router qualifies. |
| Current status | Design awaiting ratification. Both routers remain unqualified for the proposed policy. |

## Proposed contract

- **Quote and settlement.** Add the policy at `_quote` and apply it in `_buy`, `_sell`, and `_settle`. The existing code requires `lastValidBlockHeight` when persisting a fill, so relaxing the receipt check alone would still fail settlement. For no-taker paper quotes, record UTC provenance, allow at most **5 seconds** of monotonic age from request start through the final check under the settlement lock, and enforce any supplied expiry. Reject a non-null transaction, malformed errors, invalid atomic amounts or thresholds, and unsupported routes. Persist observation pool, route, quoted output, threshold, and simulated output as distinct fields. Keep existing transaction expiry and route checks in the shared executor. [Adaptive quote](../../../adaptive_paper.py#L373) · [Settlement](../../../adaptive_paper.py#L568) · [Executor](../../../executor_node.py#L240)
- **Simulation and safety.** Settle at the lower of the provider threshold and quoted output reduced by **25 bps**, rounded down in atomic units. Propose a separate **0.00001 SOL per leg** network-cost assumption. Treat the quoted amount as fee-inclusive for the primary simulation, retain fee provenance, and report sensitivity to an additional **10 and 50 bps** while inclusion is unresolved. Count `platformFee` within `feeBps`. Normalize impact to percentage points once and test dual-field consistency. Apply BUY drift and safety gates to entries. SELL still requires a fresh, valid route and exact lifecycle quantity. Require well-formed Shield and RugCheck evidence for BUY. A missing Token v2 `isSus` stays unknown and can be treated as optional only by ratified policy. The proposed `/swap/v2/shield` path remains unverified. [Safety validators](../../../safety_gate_node.py#L296) · [Provider review](../../chatgpt/reviews/REV-004A_provider_contract_review.md)
- **Transport and monitoring.** Add the global attempt counter at the outbound HTTP boundary. Existing runner limits are keyed by lane and source and can be per lifecycle, so they cannot enforce a provider-wide cap. Use fixed HTTPS hosts, paths, methods and query keys, scoped credentials, bounded responses and timeouts, and zero retries. On `429`, honor `Retry-After`, halt entries, and surface degraded protection if quotes are unavailable. Cached `google-genai` 3.6.1 exposes `client.aio.decisions`. The default interpreter lacks the package, and installed runtime compatibility remains unverified. Prefer a validated REST adapter behind the same budget if SDK networking cannot be confined. Use a new paper database, persist protection state for restart, and distinguish real-data paper from mock in telemetry. Keep the startup entry point disabled. [Runner budget](../../../adaptive_runner.py#L160) · [Telemetry](../../../adaptive_telemetry.py#L71) · [Startup guard](../../../main.py#L200)

## Proposed first smoke test

Preserve the 3 SOL starting balance, 0.1 SOL sizing, 10 configured slots, 1 SOL exposure ceiling, and 0.5 SOL reserve. Cap the smoke test at **one concurrent position**. Propose **15 s** approval and mark age, **60 s** safety TTL, **5 s** quote age, **1%** entry drift, **1.5%** worst-case drift, **1%** absolute impact, **50 bps** provider slippage, and a **0.03 SOL** session entry halt. Poll protection every **15 s** independently of model work.

For a **15-minute** session, propose rolling one-minute caps of Jupiter **6** (3 reserved for protection), DexScreener **4** (2 reserved), RugCheck **1**, GeckoTerminal **1**, Gemini **1**, and Helius **0** for quote expiry. That is at most **13 attempts/minute**, with a tighter **100-attempt session cap**, including **30 reserved** for protection. At four protection polls per minute, continuous full-rate protection could consume 60 attempts, so entries must stop early enough to preserve coverage through the rest of the session. These are proposed limits. Provider quotas remain unknown.

The six-point experiment brief is operational.

1. **Hypothesis.** The bounded transport can supply fresh entry and protection evidence within budget.
2. **Cohort.** Every eligible candidate in one frozen 15-minute session.
3. **Metric.** Net simulated lifecycle PnL after specified costs, with incomplete lifecycles disclosed and excluded from completed-lifecycle expectancy.
4. **Success.** Evidence traceability, accounting reconciliation, and exercised entry and exit paths.
5. **Kill.** Unavailable protection, inability to preserve the reserve, or any invariant failure.
6. **Effort.** One session, 100 attempts, zero retries, and zero in-window changes.

An unexercised path is inconclusive. Profitability requires a separate prospective evaluation.

## Next gate

Independent review and operator ratification of the route, freshness, and safety policy. Before implementation, authorize any targeted evidence budget separately. The minimum proposed evidence is one canonical Shield sample and one route-field sample per router still under consideration. After implementation approval, verify with offline fixtures covering malformed splits, route mismatch, stale settlement, fee and impact normalization, safety outages, denied network writes, and exhausted reserves. Full regression and lint remain open. No provider calls, implementation, configuration changes, or startup occurred during the review or its publication.
