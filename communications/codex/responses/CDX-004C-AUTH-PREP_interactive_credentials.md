# CDX-004C-AUTH-PREP — Hidden credential input prepared, startup NO-GO

**VERIFIED.** Directive base `19798a089877d1ad40d819696e9f3a3ea00fd677`, synchronized source `df723a5a3cf0504f18540a606aeabaf9a76c3abb`, implementation `2bfad45f1ad29385eb6ac1e094e1a4136db338b1`. Changes are scoped to the actual-paper launcher and credential module, focused launcher tests, and the readiness runbook. The operator approved the implementation, publication, and the existing frozen fixture policy for one prospective paper-functionality smoke. [Directive](../../chatgpt/directives/CGPT-004C-AUTH-PREP_interactive_credentials.md) · [Configuration review](../../chatgpt/reviews/REV-004C-CONFIG_final_configuration.md)

## Credential entry and verification

- **VERIFIED.** `--prompt-credentials` and `--credentials-file` are mutually exclusive. The actual activation gate executes before startup plan reads and credential or runtime work. The optional prompt path checks the plan, grant, mode and applicable clock first. It requires a foreground controlling terminal, uses hidden `getpass` input, converts its echo fallback warning to an error, and temporarily disables its input fallback to stdin. The two fixed prompts have no automatic retry. Invalid, placeholder and duplicate credentials, terminal failures, EOF and cancellation yield a generic error. Keys are scoped to process memory during startup and runtime. Secure erasure of Python strings is unverified. The existing private-file path and permission checks remain intact. [Launcher](../../../adaptive_actual_paper.py) · [Credential module](../../../adaptive_paper_credentials.py)
- **VERIFIED.** After both prompts, the launcher checks the grant again and, for a new session, compares fresh kernel clock evidence to the pre-prompt sample. An elapsed deadline or clock failure stops startup before the claim and session DB. The deadline is checked upon return from input. A blocked terminal read does not automatically time out at the deadline. No real credentials were read, prompted for, loaded into transport, or sent. The previous private-file presence result was `UNREADABLE` for both keys. Provider authentication remains **UNKNOWN**. [Prior configuration report](CDX-004C-CONFIG_final_configuration.md)
- **VERIFIED.** On the isolated source copy, stripped environment, cached Python 3.12.13, and verified socket denial for IPv4/IPv6, the following command passed **55 tests in 2.54 s**. The tests used fake keys and mock terminal behavior, including a lost controlling terminal, echo-fallback warning, EOF, interruption, redaction, no file creation during interactive credential input, compatible file-mode startup, grant expiry and failed clock revalidation. Actual terminal interaction was not exercised. [Focused tests](../../../tests/test_adaptive_004c_launcher.py)

  ```sh
  timeout 90 bash /tmp/chibi-004c-auth.veeFJPy9/run pytest -q -p pytest_asyncio.plugin -p no:cacheprovider --basetemp=/tmp/chibi-004c-auth.veeFJPy9/tests tests/test_adaptive_004c_launcher.py tests/test_adaptive_actual_readiness.py
  bash /tmp/chibi-004c-auth.veeFJPy9/run cli --check-config /home/tmalone1250/.chibi/config/session.actual-paper.json
  bash /tmp/chibi-004c-auth.veeFJPy9/run verify
  ```

- **VERIFIED.** The module check returned `ACTUAL_PAPER_CONFIG_STRUCTURE_VALID; ACTIVATION_DISABLED`. A separate read-only check matched the normalized plan/profile digests and owner/session IDs, and confirmed the fresh session directory is absent. The safety store was neither reopened nor recreated. `git diff --cached --check` passed for the implementation. **OBSERVED.** Earlier prep reported 316 focused backend and five frontend passes, and configuration prep reported 35 targeted passes. Full regression and lint remain open after the earlier timeout, three matching historical failures and interactive lint setup blocker. Dashboard listener orchestration remains open. [Earlier launcher checks](CDX-004C-PREP_operational_launcher.md) · [Earlier configuration checks](CDX-004C-CONFIG_final_configuration.md)

## Inactive one-session grant proposal

**VERIFIED.** The reviewed source still hard-denies actual activation. The following is documentation for a future separately authorized source change. It binds the exact configuration from the prior report. The original adverse store remains owned by the same UUID at `/home/tmalone1250/.chibi/safety/owned.actual-safety`. The profile remains `/home/tmalone1250/.chibi/config/profile.actual-paper.adaptive.json`. The authorized freeze adopts all RunnerPolicy and profile values from CDX-004C-CONFIG for this single smoke, including the USD 1,000 liquidity floor and 10% hard loss. No tuning was performed. [Frozen policy](CDX-004C-CONFIG_final_configuration.md) · [Grant type and hard denial](../../../adaptive_contract_transport.py)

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

**PROPOSED.** Base the activation delta on the reviewed launcher implementation `2bfad45f1ad29385eb6ac1e094e1a4136db338b1` with this report as a documentation-only descendant. A separate reviewed commit would replace the hard denial with a return of that one literal grant, retaining all constructor, plan, clock, journal, claim and per-request checks. Review and record the resulting activation commit SHA before running it. Use UTC literals selected only for the approved launch. Set `start_before` to 120 s after the operator-approved launch-window opening, and `stop_at` to `start_before + 15 s + 960 s`. The proposed 15 s allowance is headroom for initialization after the final start check. It neither extends the journal horizon nor supplies an initialization timeout. An initialized journal cutoff beyond the grant is rejected before provider dispatch. Preserve the exclusive claim and any partial session state on failure. The journal fixes entry cutoff at its recorded start +900 s and shutdown cutoff at +960 s. A later exit-only grant must bind the original journal, session, DB, and cutoff. Protected SELL remains independent of BUY safety and no restart gets a fresh budget. [Startup checks](../../../adaptive_actual_paper.py) · [Claim](../../../adaptive_adverse_store.py) · [Journal](../../../adaptive_budget.py) · [Runtime](../../../adaptive_paper.py)

**VERIFIED.** The smoke envelope remains 205 attempts, split into 45 ordinary and 160 protected, with ordinary rolling 9 and global rolling 19. Per-provider maxima are Jupiter 77, DexScreener 108, Gecko 5, Gemini 5, and RPC 10. **UNKNOWN.** Account quotas, billable units, provider authentication and dollar cost. No actual SOL exposure or provider attempts occurred in preparation.

The exact future launcher command below is currently denied. Dashboard launch requires separate approval and a telemetry listener.

```sh
python -m adaptive_actual_paper --start /home/tmalone1250/.chibi/config/session.actual-paper.json --session-mode new --prompt-credentials
```

**Next gate.** Independent review of the implementation and the proposed timing values. Obtain explicit confirmation of provider account capacity, acceptable usage and maximum monetary cost before authorizing an exact grant and a single startup. Dashboard launch is separate. [Runbook](../../../dashboard/ACTUAL_PAPER_READINESS.md)
