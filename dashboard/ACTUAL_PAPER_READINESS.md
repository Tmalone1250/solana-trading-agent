# Actual-market paper readiness

Actual HTTPS and runtime construction currently fail with `ACTUAL_PAPER_ACTIVATION_DISABLED`. The separate module exposes a read-only structural preflight for an explicitly named isolated plan. The start command exercises the denial before reading that plan.

```sh
python -m adaptive_actual_paper --check-config /absolute/isolated/fixture.actual-paper.json
python -m adaptive_actual_paper --start /absolute/isolated/fixture.actual-paper.json
```

The plan requires `mode` set to `paper`, `startup` set to `new` or `exit-only`, the established `owner` UUID, separate absolute canonical `safety_directory`, `profile_path` and `session_db` paths, and the existing `RunnerPolicy` fields under `runner_policy`. The required suffixes are `.actual-safety`, `.actual-paper.adaptive.json` and `.actual-paper.adaptive.duckdb`. A new session needs a fresh session directory and the explicitly provisioned actual-profile safety directory. Preflight validates paths and the fixed paper profile. Runtime open is responsible for DB and safety schema, journal, ownership, and integrity checks. Exit-only recovery requires the exact original session DB and marker. It can operate with the adverse store unavailable.

No secret fields exist in these files. A future authorized launcher must inject an `ActualProviderCredentials` value in memory using distinct provider-scoped Jupiter and Gemini values. Actual credential retrieval, permission checks against provider accounts, and launch-time spend reporting need separate review. The adapter pins the local Linux CA bundle at `/etc/ssl/certs/ca-certificates.crt` and requires certificate and hostname verification. Confirm that bundle and the Linux LP64 timex ABI on the proposed host. The read-only kernel query reports TIME_OK, flags and kernel error estimates. Those observations do not establish absolute accuracy or sync history. The plan introduces no additional ratified numerical clock bound beyond the existing 0.25 s elapsed-time discontinuity policy. [Linux adjtimex interface](https://www.man7.org/linux/man-pages/man2/adjtimex.2.html)

## Controlled startup and stop

A future launcher must explicitly select one owned runtime and either a new fixed 900-second entry window plus 60 seconds of shutdown or exit-only recovery of the original budget and deadlines. The proposed upper bound for one controlled session is 45 ordinary and 160 protected attempts. Ordinary allocations are Jupiter 13, DexScreener 12, Gecko 5, Gemini 5 and RPC 10. Protected allocations are Jupiter 64 and DexScreener 96. Operator approval of those provider quotas, charges and any recurring budget is still required. Actual costs and account quotas are unknown.

Use the controlled cutoffs to stop entry and let the independent protection task drain towards the shutdown deadline. The five-second polling target is local and sequential requests can delay it. A termination or cancellation drains running tasks before closing database ownership. It cannot guarantee a fill and cannot force a new quote past cutoff. After interruption, preserve the session DB and journals and reconcile cash, exact fill quantities, stable lifecycle IDs, simulated fees and pending exit state on isolated exit-only reopen. Unconfirmed exposure remains unresolved, with no fresh budget or stale approval replay. Preserve the adverse store and any durable pending safety gate for review rather than reprovisioning data.

## Read-only dashboard

The existing same-origin Next route fetches only loopback `127.0.0.1:8002` and uses no-store responses. The backend's owned source determines synthetic mock, offline contract fixture or authorized actual-market paper provenance. No listener is started by preflight or by importing the implementation. Consult [the local dashboard guide](ADAPTIVE_LOCAL.md) for the separate existing fixture workflow. Actual launch, signal handling in an operational launcher, and any dashboard exposure require subsequent authorization.
