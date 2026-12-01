# CDX-004C-PACING — Actual-paper dispatch pacing ready for review

**VERIFIED.** CGPT-004C-PACING was authorized and synchronized at `dad664ad8df11f7b3c786a87f46ab4716ad50608`, a direct child of directive base `9f77972e771dd99193c1442ac3c1f84441767cfa`. Implementation `c902ff6542f3584c9aba57ebe67701c33b571bf6` changes `adaptive_budget.py`, `adaptive_contract_transport.py`, `tests/test_adaptive_actual_pacing.py` and `dashboard/ACTUAL_PAPER_READINESS.md`. Actual startup remains hard-disabled. [Directive](../../chatgpt/directives/CGPT-004C-PACING_free_tier.md) · [Transport](../../../adaptive_contract_transport.py) · [Runbook](../../../dashboard/ACTUAL_PAPER_READINESS.md)

## Dispatch and replay

- **VERIFIED.** The actual transport serializes requests per provider across both lanes. Monotonic cooldown starts when the response context closes or the dispatched attempt fails or is cancelled. Minimum intervals are Jupiter 1.25 s, DexScreener 1 s, Gecko 6 s, Gemini 30 s and RPC 1 s. Different providers have independent slots. A waiting protection request takes priority at the next slot. Ordinary requests usually defer immediately. The sequential RPC block-time lookup and ordinary BUY quote can wait for the cooldown when the provider is idle. A shared three-second per-request timeout bounds queueing and I/O, and the lane and grant cutoffs can shorten it. Protection retries through the existing runner if a wait exhausts the deadline.
- **VERIFIED.** Local deferrals consume no durable attempts. The transport rechecks lane and grant cutoffs after waiting and before dispatch, durably charges before I/O, and rejects expired responses. A dispatch remains charged on failure or cancellation. Existing quote, evidence and settlement checks use the original timestamps, so waiting uses part of their freshness window. The 429 path still persists Retry-After and halts ordinary attempts. The budget journal restores prior usage and backoff. Rebinding conservatively applies a full cooldown to every previously attempted provider because a recorded charge may have reached the network just before shutdown. Replay uses the same journal format and remaining allocations.
- **VERIFIED.** The 45 ordinary, 160 protected and 205 total attempt ceilings, rolling allocations, frozen plan/profile digests, safety ownership, simulated economics and 900+60 s horizon are unchanged. **OBSERVED.** The operator confirmed free-tier capacity, no paid overage and a $0 additional spend ceiling. **UNKNOWN.** Provider authentication, billing and actual account behavior. Attempt caps and these intervals are internal controls. The monetary ceiling depends on the operator's account settings.

## Offline verification

**VERIFIED.** The eight new fake-clock tests passed in 2.00 s. The combined suite passed **303 tests in 30.52 s** with cached dependencies and a clean source archive, temporary stores, a stripped environment, and a seccomp harness that verifies AF_INET and AF_INET6 socket creation is denied. Coverage includes same-provider simultaneous ordinary/protected attempts, priority, independent providers, queued and in-flight cancellation, entry and shutdown cutoffs, response expiry, 429 replay, charge-before-dispatch, RPC pairing, and the existing file and prompt startup denial. The first worktree creation hit the `/tmp` quota. The first combined test run used the Toshiba filesystem and timed out after private-file checks failed on mode-0777 fixtures. The successful run placed both source and fixtures on Linux tmpfs. No tests were changed to accommodate the filesystem. `git diff --cached --check` passed. The manual command's interpreter/import path was checked with `--help` in the clean source archive. [Tests](../../../tests/test_adaptive_actual_pacing.py)

```sh
bash /mnt/toshiba/Dev/Web3_Dev/chibi-dev/.pytest_cache/cdx-004c-pacing/verify
# The runner used this exact test selection (archive and basetemp as below).
env -i PATH=/usr/bin:/bin PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  OPENBLAS_NUM_THREADS=1 TMPDIR=/dev/shm/chibi-004c-pacing.jed0Nfuh timeout 90 \
  /home/tmalone1250/.local/share/uv/python/cpython-3.12.13-linux-x86_64-gnu/bin/python3.12 -IB \
  /tmp/chibi-004c-auth.veeFJPy9/offline.py /home/tmalone1250/.cache/uv/archive-v0 \
  /dev/shm/chibi-004c-pacing.jed0Nfuh/source pytest -q -p pytest_asyncio.plugin -p no:cacheprovider \
  --basetemp=/dev/shm/chibi-004c-pacing.jed0Nfuh/test-focused \
  tests/test_adaptive_actual_pacing.py tests/test_adaptive_004c_launcher.py \
  tests/test_adaptive_actual_readiness.py tests/test_adaptive_contract_runtime.py \
  tests/test_adaptive_quote.py tests/test_adaptive_paper.py tests/test_adaptive_mint_evidence.py \
  tests/test_adaptive_evidence_safety.py tests/test_adaptive_runner.py
```

**UNKNOWN.** Real terminal behavior, actual HTTPS, full regression and lint, and dashboard listener orchestration remain open. This verification used no provider requests, private configuration reads, secret input, actual session DB/claim, safety store, service or listener. Existing Pi and account confirmations were taken from the handoff.

## Inactive exact grant proposal

For separate authorization and independent review, base the activation commit on the reviewed pacing revision and this report. The sole source change would replace the hard denial in `adaptive_contract_transport._require_actual_activation` with a return of this literal grant, using UTC datetimes chosen for the separately authorized launch. Keep the existing checks and exclusive claim. The original adverse store remains at `/home/tmalone1250/.chibi/safety/owned.actual-safety`. [Prior frozen configuration](CDX-004C-CONFIG_final_configuration.md)

```python
ActualSessionGrant(
    owner=UUID("64f94b8a-8b67-4180-a767-4c4b5c5d45f8"),
    session_id=UUID("70aa0fed-bedb-4d58-9432-069df8da5a65"),
    plan_digest="29aeaf5fc27c062e31de4efd8e5d239089ea7fb0e3bbfc428413099eee707a57",
    profile_digest="0a2437130c775512305851bacf74b4120ee288865cc430bf00744f422c0b76dd",
    session_db=(
        "/home/tmalone1250/.chibi/sessions/70aa0fed-bedb-4d58-9432-069df8da5a65/"
        "session.actual-paper.adaptive.duckdb"
    ),
    startup="new",
    start_before=reviewed_start_deadline_utc,
    stop_at=reviewed_stop_deadline_utc,
)
```

Set `start_before` to the agreed UTC opening plus 120 seconds. Set `stop_at` to `start_before + 15 s + 960 s`. The 15 seconds are initialization headroom. The journal still fixes entry at +900 s and shutdown at +960 s from its recorded start. Stage the exact reviewed activation SHA in a clean local checkout without a `.env`, and stage the foreground controlling terminal before the agreed opening. The current grant type enforces the upper bounds. The operator observes the agreed opening time. Pick a future opening with enough lead time to review and verify the exact SHA before the window. At opening, run the following locally and finish both hidden prompts before `start_before`. If the window is missed, obtain a newly authorized and reviewed exact grant. Preserve any claim or partial state if initialization has begun.

```sh
env -i PATH=/usr/bin:/bin \
  PYTHONPATH=/mnt/toshiba/Dev/Web3_Dev/solana-trading-agent/venv/lib/python3.12/site-packages \
  /home/tmalone1250/.local/share/uv/python/cpython-3.12.13-linux-x86_64-gnu/bin/python3.12 -sB \
  -m adaptive_actual_paper --start /home/tmalone1250/.chibi/config/session.actual-paper.json \
  --session-mode new --prompt-credentials
```

**Next gate.** Independent pacing review, then separate operator authorization and review of the exact one-session grant before any local launch.
