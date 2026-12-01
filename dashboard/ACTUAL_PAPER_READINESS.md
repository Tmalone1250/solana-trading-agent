# Actual-market paper runbook

**Startup is NO-GO.** The committed launcher denies actual credential loading and HTTPS before reading the plan. Run only the read-only config check at this gate. It checks paths and policy structure without opening an existing session DB, querying providers, or binding a listener.

```sh
python -m adaptive_actual_paper --check-config /absolute/private/session.actual-paper.json
```

The [plan example](examples/session.actual-paper.json) and [profile example](examples/profile.actual-paper.adaptive.json) use placeholder UUIDs and paths. The runner policy values illustrate the offline fixture. Use the exact reviewed liquidity and protection policy for an authorized session. The plan requires `mode=paper`, an explicit `startup` choice, distinct owner and session UUIDs, and absolute canonical safety, profile and session paths. Keep the profile outside the session directory. The safety directory suffix is `.actual-safety`, the adaptive profile suffix is `.actual-paper.adaptive.json`, and the DB suffix is `.actual-paper.adaptive.duckdb`. Fresh entry needs an absent session directory and the original independently owned safety directory. Exit-only requires the exact original session DB, marker and journal UUID.

## Before an authorized 4C run

1. Confirm the host, reviewed source revision, private path ownership, local CA bundle and Linux LP64 clock evidence. The proposed rule requires TIME_OK and eligible flags, maximum error at most 250,000 µs, and estimated error at most 250,000 µs. This uses the same quarter-second scale as the existing UTC/monotonic discontinuity guard and is small relative to the 15-second freshness margin. The kernel estimates establish neither absolute accuracy nor upstream data age. The numerical bound needs operator ratification. [Linux adjtimex interface](https://www.man7.org/linux/man-pages/man2/adjtimex.2.html)
2. Confirm the Jupiter and Gemini account limits and spend explicitly. The maximum one-session attempts are Jupiter 77, DexScreener 108, Gecko 5, Gemini 5 and RPC 10. The 45 ordinary and 160 protected attempts total 205. The ordinary/global rolling caps are 9 and 19. These are attempt caps. Account quotas, billable units and dollar exposure are unknown. Continuous renewal or fresh budgets on restart are outside this authorization.
3. Under separate authorization, choose a private owner-controlled path. Provision one actual-profile adverse store and retain its UUID. The operation creates a fresh directory and cannot reopen or initialize an existing one. Preserve the directory, claim files and adverse evidence across sessions. Do not provision an operational store during prep.

   ```sh
   python -c 'from pathlib import Path; from adaptive_adverse_store import AdverseStore; from adaptive_budget import ACTUAL_PROFILE; print(AdverseStore.provision(Path("/absolute/private/owned.actual-safety"), profile=ACTUAL_PROFILE))'
   ```

4. Choose one credential source. `--prompt-credentials` requires a foreground controlling terminal and requests Jupiter and Gemini keys with hidden input. The launcher checks the grant before prompting and rechecks it after input, including the clock for a new session. With `--credentials-file`, provide a regular canonical owner-only file (0400 or 0600) with the two exact names `JUPITER_API_KEY` and `GEMINI_API_KEY`. Use plain single-line values and avoid duplicates, placeholders and interpolation. Keep values out of the plan, terminal arguments and artifacts.
5. Review the exact plan, adaptive profile, credential source, expected start deadline and fixed original shutdown horizon. A separately authorized code change must supply one `ActualSessionGrant` for the reviewed owner, canonical session DB, session UUID, selected mode, normalized plan/profile digests and UTC limits. Retain the constructor, request and session checks. A new grant is consumed by an exclusive claim in the owned store before the session DB is created. Preserve a partial startup and its claim for review. Exit-only recovery requires a separately reviewed grant for the same session UUID and original horizon. A config or environment toggle cannot supply this grant.
6. For the proposed 120-second launch window, agree on a future UTC opening and review the exact activation commit before it opens. Stage the reviewed checkout and controlling terminal in advance. Start at the agreed UTC time and finish both hidden prompts before the grant's start deadline. If review or hidden entry misses the window, obtain a newly reviewed exact grant before starting. The proposed 15-second initialization allowance fits between the last eligible start and the original 960-second session horizon.

## Future invocation, stop and recovery

These commands describe the future invocation and currently return a hard denial. The actual listener and dashboard launch require their own authorization.

```sh
python -m adaptive_actual_paper --start /absolute/private/session.actual-paper.json --session-mode new --prompt-credentials
python -m adaptive_actual_paper --start /absolute/private/session.actual-paper.json --session-mode new --credentials-file /absolute/private/credentials.env
python -m adaptive_actual_paper --start /absolute/private/recovery.actual-paper.json --session-mode exit-only --credentials-file /absolute/private/credentials.env
```

The launcher owns one runtime and budget journal. The simulated envelope is 3 SOL starting cash, one effective position, 0.1 SOL per entry, 1 SOL exposure cap, 0.5 SOL reserve and a 0.03 SOL session entry halt. Its original window is 900 seconds for entry and 60 seconds for shutdown. A stop via SIGINT or SIGTERM immediately halts ordinary attempts and cancels the entry worker. Independent protection can request a fresh reserved full SELL during the original horizon. Five seconds is a local polling target, with 10-second market and 15-second quote cadence. A stop triggers an exit attempt, with fill subject to quote and settlement checks. At cutoff no further provider attempt or settlement can proceed.

The actual transport shares one dispatch limit per provider across both lanes. After an attempt finishes, the minimum delays are Jupiter 1.25 s, DexScreener 1 s, Gecko 6 s, Gemini 30 s and RPC 1 s. A waiting protection request has priority at the next slot. Local deferrals consume no attempts. An attempt that reaches dispatch is charged before I/O, including failed or cancelled attempts. A resumed journal starts a fresh cooldown for previously attempted providers and retains its original attempts and deadlines. These are internal pacing intervals. The operator controls the $0 additional spend ceiling through account settings.

Before close, the launcher drains tasks and reports cash, closed lifecycles, pending intent and unresolved exposure. Preserve the session DB and any journals, ownership marker, approval claim, and adverse store. On exit-only resume the original budget and exact ledger are reconciled, with no dependency on BUY safety storage or reuse of any approval or quote. Expired horizons preserve unresolved exposure without dispatching. Simulated network fees remain separate from unknown actual provider charges and actual network fees.

The existing Next route only reads `127.0.0.1:8002` with no cache. Use the authorized loopback dashboard for phase/deadlines, estimated evidence age, request lanes, pending exits and unknown outcomes. The launcher creates no listener. See [the local dashboard guide](ADAPTIVE_LOCAL.md) for the fixture workflow.
