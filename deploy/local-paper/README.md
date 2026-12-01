# Local actual-market paper on Amaterasu

CGPT-005 runs two manually started systemd user services. The paper owner serves read-only telemetry directly from its own runtime. The dashboard proxies the API and shows unavailable when the owner is offline.

- Dashboard at `http://127.0.0.1:3000/`
- Owned telemetry at `http://127.0.0.1:8002/api/adaptive/telemetry`
- Logs via `journalctl --user -u chibi.service -u chibi-dashboard.service -f`

Build `dashboard` with the cached Node dependencies and `NEXT_TELEMETRY_DISABLED=1`. Render the unit templates with the absolute release, Python, Python dependencies and Node paths. Install them under `~/.config/systemd/user` and run `systemctl --user daemon-reload`. Both services are manual and have automatic restart disabled. The installed release should contain the dashboard build and its corresponding source commit.

From the installed release, run the cached Python in a clean environment with its verified dependency path, using `-sB -m adaptive_local_paper initialize` once. Initialization uses the approved private plan and paper profile under `~/.chibi/config`, checks previous session and claim metadata, and binds a new session ID to the original adverse-store owner. Preserve any earlier session or claim for reconciliation before initialization.

From the same release and clean Python environment, run `-sB -m adaptive_local_paper credentials` in a local terminal once. The two keys are entered with echo disabled and written to `~/.chibi/config/local-paper.credentials.env` with mode 0600. A missing or invalid scoped file prevents startup before provider dispatch.

```sh
systemctl --user start chibi-dashboard.service chibi.service
systemctl --user status chibi.service chibi-dashboard.service
systemctl --user stop chibi.service chibi-dashboard.service
```

The deployment has one durable authorization, ledger and provider allowance. Service starts reuse the cumulative 205 attempts and the simulated book, including the 0.03 SOL entry loss halt and existing adverse observations. The ordinary pools total 45 attempts and the protected pools total 160. Provider totals are Jupiter 77, DexScreener 108, GeckoTerminal 5, Gemini 5 and RPC 10. The 60-second rate windows and cross-lane spacing still apply. A provider 429 halts ordinary dispatch and retains Retry-After on the protected lane. The rate or request caps may halt entry within minutes. Actual provider acceptance and account charges depend on account and provider behavior.

The process remains available for observation while entry is halted. The 900-second boundary now applies to an open position, when protection requests a full simulated exit. The reserve covers 900 seconds of monitoring and 60 seconds of drain at the existing protected cadences. Full reserve is required at entry. With this allowance, any protected use prevents admission of another position. Continued trading after exhaustion requires an explicitly authorized revision that carries forward used counts and the existing book. The current profile fixes the caps in `adaptive_budget.py`. A revision must include replay verification and a matching update to the private authorization format.

Stopping the paper service halts entries immediately and allows up to 60 seconds of protected drain. If a valid fill is unavailable, the owner writes the unresolved exit intent before closing and reports an unresolved outcome to the journal. Starting again with exposure reconciles the same ledger and runs exit-only for that process. To roll back the deployment, stop the units and preserve `~/.chibi` in place.
