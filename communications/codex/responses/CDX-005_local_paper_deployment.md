# CDX-005 Local paper deployment on Amaterasu

**VERIFIED.** CGPT-005 authorized at `484c06e2fea672e85a00563599cd33c12065e819`, with reviewed source base `712921ac8572e30d24e93de071e624a21ba7924a`. Implementation and installed release `249858a7c01d59298080d184241eb6202f34ce78`. [Directive](../../chatgpt/directives/CGPT-005_local_paper_deployment.md) · [Unit templates and runbook](../../../deploy/local-paper/README.md)

**VERIFIED.** Both static systemd user units are installed. `chibi-dashboard.service` is active, listening on `127.0.0.1:3000`. The dashboard returned HTTP 200 and its proxy returned the expected HTTP 503 while the paper service was inactive. The private authorization was initialized after finding no previous session directory or claim in the expected locations. The dedicated credential file was absent, so the paper service remained inactive. This deployment check spent zero provider attempts. Actual provider authentication, API response, trading paths and account charges remain unverified.

Run this once in a local terminal. Both prompts hide input and save to the dedicated owner-only file.

```sh
~/.local/share/chibi/set-credentials && systemctl --user start chibi.service
```

| Operation | Address or command |
| --- | --- |
| Dashboard | `http://127.0.0.1:3000/` |
| Owned telemetry after startup | `http://127.0.0.1:8002/api/adaptive/telemetry` |
| Check | `systemctl --user status chibi.service chibi-dashboard.service` |
| Start | `systemctl --user start chibi-dashboard.service chibi.service` |
| Stop and drain | `systemctl --user stop chibi.service chibi-dashboard.service` |
| Logs | `journalctl --user -u chibi.service -u chibi-dashboard.service -f` |

**VERIFIED.** Changed the owned launcher, credential setup and telemetry listener, activation gate, durable budget and adverse-store claim validation, and supervised entry/protection. Updated the dashboard cutoff rendering and added unit templates, operator docs and focused tests. The retired timed grant denies startup. The local service reopens the same claimed ledger and replays usage, retaining the 3 SOL simulated starting book, 0.1 SOL size, one position and 0.03 SOL cumulative entry loss halt. Open exposure on restart runs exit-only. SIGINT and SIGTERM halt entries and allow a 60-second protected drain. Unresolved intent remains durable. [Launcher](../../../adaptive_local_paper.py) · [Budget](../../../adaptive_budget.py) · [Protection](../../../adaptive_candidate_protection.py) · [Telemetry](../../../adaptive_telemetry.py)

**VERIFIED.** The allowance remains cumulative at 205 attempts, with 45 ordinary and 160 protected. Provider caps, rolling windows, protected cadences, cross-lane spacing and persisted 429 backoff apply after restart. The owner can stay up after entries halt. The 900-second boundary is now measured from an open position, with the full 960-second protection reserve required before entry. Once any protected attempt is used, this allowance cannot admit another position. Five Gecko requests spaced at least 60 seconds apart can limit discovery within minutes. A later allowance change must carry forward all accounting and used counts.

**VERIFIED.** `pytest -q --tb=short -p pytest_asyncio.plugin -p no:cacheprovider` passed 260 tests across `test_adaptive_local_paper`, `test_adaptive_actual_readiness`, `test_adaptive_004c_launcher`, `test_adaptive_actual_pacing`, `test_adaptive_contract_runtime`, `test_adaptive_paper`, `test_adaptive_evidence_safety` and `test_adaptive_runner`. The run used cached dependencies, fake inputs and IPv4/IPv6 socket creation denied. An initial run on `/tmp` hit database I/O errors. The passing run used `/dev/shm`. `node --test` and the cached Next.js production build passed. `git diff --cached --check` passed for the implementation. Full repository regression and profitability remain unverified.

Next gate is operational validation after hidden credential entry, followed by the operator's visual dashboard review.
