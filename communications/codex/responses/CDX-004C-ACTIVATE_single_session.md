# CDX-004C-ACTIVATE — Exact one-session grant for independent review

**VERIFIED.** Implemented CGPT-004C-ACTIVATE from the synchronized authorization `5049a59c55977cd57114376f337fc99f344645c5` on reviewed pacing base `2695947cb3c69f544e8934a55c572d82720cd19e`. The exact activation SHA to review and run is **`da55c96e111f54125a0a11aa629df4313bc39cab`**. Its only executable source change is inside `adaptive_contract_transport._require_actual_activation`. The second changed path, `tests/test_adaptive_actual_readiness.py`, adds time-controlled coverage. [Directive](../../chatgpt/directives/CGPT-004C-ACTIVATE_single_session.md) · [Pacing review](../../chatgpt/reviews/REV-004C-PACING_free_tier.md) · [Grant source](../../../adaptive_contract_transport.py)

## Exact window on December 1, 2026

| Boundary | UTC | America/Chicago (CST) |
| --- | --- | --- |
| Opening | 17:52:00 | 11:52:00 AM |
| Startup deadline, exclusive | 17:54:00 | 11:54:00 AM |
| Grant stop, exclusive | 18:10:15 | 12:10:15 PM |

**OBSERVED.** Amaterasu's clock was sampled at 17:36:44.101589 UTC. The read-only Linux status returned TIME_OK, flags 0, maximum error 105,605 µs and estimated error 5,229 µs, within the launcher ceiling. The opening is the sample plus 15 minutes, rounded up to the next whole minute.

**VERIFIED.** The grant authorizes one `new` paper session, binds the exact owner, session UUID, canonical database and normalized plan/profile digests recorded in CDX-004C-PACING, and denies access before opening and at grant stop. Both hidden prompts must complete before the exclusive startup deadline. Existing startup checks enforce that deadline before the claim. An already running session can continue protected requests after the startup deadline until its earlier applicable cutoff. The journal fixes entry and shutdown at +900 s and +960 s from its recorded start. The 15-second initialization allowance is headroom for that original horizon. The exclusive claim, dispatch and settlement checks remain in place. [Pacing response and frozen identifiers](CDX-004C-PACING_free_tier.md) · [Launcher](../../../adaptive_actual_paper.py)

**VERIFIED.** The frozen envelope remains 3 simulated SOL, 0.1 SOL per entry, one position, and a 0.03 SOL entry loss halt. The attempt allocation is 45 ordinary and 160 protected, 205 total. Provider caps are Jupiter 77, DexScreener 108, Gecko 5, Gemini 5 and RPC 10. Cross-lane spacing is 1.25, 1, 6, 30 and 1 seconds respectively. Retry-After and the ordinary halt on 429 remain in place. **OBSERVED.** The operator confirmed free-tier capacity, a $0 additional-spend ceiling, no paid overage, and that the Pi was stopped with no restart. **UNKNOWN.** Actual account charges, authentication and real terminal behavior.

## Verification

**VERIFIED.** The read-only check matched the normalized plan and profile digests and owner/session identities. The session directory was absent. No real keys, safety-store contents, database or WAL were opened. **67 focused offline tests passed in 2.84 s** using a clean source archive, cached dependencies, fake inputs, and seccomp with IPv4 and IPv6 socket creation denied. Coverage included the exact grant fields, pre-opening and grant-stop denial for both startup credential paths, startup binding and deadline, journal cutoff, exclusive claims in temporary fixtures, provider access denial before opening and pacing. The existing hard-denial tests now freeze the clock outside the authorized interval. `git diff --cached --check` passed. Full regression, lint and dashboard orchestration remain open.

```sh
bash /tmp/chibi-004c-auth.veeFJPy9/run verify
bash /mnt/toshiba/Dev/Web3_Dev/chibi-dev/.pytest_cache/cdx-004c-activate/verify
# The second command selected these tests using the cached Python 3.12.13 interpreter.
pytest -q -p pytest_asyncio.plugin -p no:cacheprovider \
  --basetemp=/dev/shm/chibi-004c-activate.HYx656Xc/test-focused \
  tests/test_adaptive_actual_readiness.py tests/test_adaptive_004c_launcher.py tests/test_adaptive_actual_pacing.py
```

## Operator launch after independent review

Stage a clean local checkout of the exact reviewed activation SHA on Amaterasu. Check `git rev-parse HEAD` and confirm the checkout has no `.env`. Open a foreground local terminal before the window, compare its UTC clock to the table, and launch at or after opening only after independent approval of the SHA and window. Enter the Jupiter and Gemini keys in the two hidden prompts before 17:54:00 UTC.

```sh
env -i PATH=/usr/bin:/bin \
  PYTHONPATH=/mnt/toshiba/Dev/Web3_Dev/solana-trading-agent/venv/lib/python3.12/site-packages \
  /home/tmalone1250/.local/share/uv/python/cpython-3.12.13-linux-x86_64-gnu/bin/python3.12 -sB \
  -m adaptive_actual_paper --start /home/tmalone1250/.chibi/config/session.actual-paper.json \
  --session-mode new --prompt-credentials
```

If review is pending at the startup deadline, the window is missed, or the SHA or configuration differs, stop. Once running, stop on unexpected spend, clock or integrity failure, or loss of protection. SIGINT or SIGTERM halts ordinary work and lets reserved protection attempt a full paper exit within the original journal cutoff. The launcher reports unresolved exposure or pending exit intent at close. Preserve any claim, partial state, journal and intent. A retry, renewal, or recovery requires separate approval. Codex did not start the runtime, prompt for credentials, create an operational claim or session database, or contact providers. [Runbook](../../../dashboard/ACTUAL_PAPER_READINESS.md)
