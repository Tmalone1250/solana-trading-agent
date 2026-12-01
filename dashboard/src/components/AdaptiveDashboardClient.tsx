"use client";

import { useEffect, useState } from "react";
import { AdaptivePositionHero } from "@/components/ActivePositionHero";
import { RecentTradesTable } from "@/components/RecentTradesTable";
import {
  type AdaptiveTelemetry,
  type CandidateSession,
  displayDuration,
  displayPercent,
  displayStatus,
  selectLifecycle,
} from "@/lib/adaptive-telemetry";
import { hasAdaptiveProvenance } from "@/lib/adaptive-provenance.mjs";
import { formatSol } from "@/lib/types";

export function DashboardClient() {
  const [telemetry, setTelemetry] = useState<AdaptiveTelemetry | null>(null);
  const [connection, setConnection] = useState("Connecting");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const response = await fetch("/api/adaptive/telemetry", {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!response.ok) throw new Error("Telemetry unavailable");
        const payload: AdaptiveTelemetry = await response.json();
        if (!hasAdaptiveProvenance(payload)) {
          throw new Error("Invalid adaptive telemetry");
        }
        if (controller.signal.aborted) return;
        setSelectedId((previous) => selectLifecycle(payload.positions, previous));
        setTelemetry(payload);
        setConnection("Connected");
      } catch {
        if (controller.signal.aborted) return;
        setTelemetry(null);
        setConnection("Unavailable");
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(refresh, 3000);
      }
    }
    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, []);

  const selected = telemetry?.positions.find((row) => row.lifecycle_id === selectedId);
  return (
    <main className="mx-auto grid min-w-0 max-w-7xl grid-cols-1 gap-4 px-4 py-6 text-slate-200 sm:px-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-lg font-semibold text-slate-100">CHIBI Adaptive Paper</h1>
        <p role="status" className="font-mono text-xs text-slate-300">
          PAPER · {telemetry?.data_mode === "mock" ? "MOCK · " :
            telemetry?.data_mode === "offline_contract_fixture" ? "OFFLINE CONTRACT FIXTURE · " :
            telemetry?.data_mode === "actual_market_paper" ? "ACTUAL MARKET DATA · " : ""}{connection}
        </p>
      </header>
      {telemetry ? (
        <>
          <dl className="grid grid-cols-2 gap-3 rounded-2xl border border-slate-800 bg-slate-900/60 p-4 text-xs sm:grid-cols-4">
            <div><dt className="text-slate-400">Cash</dt><dd>{formatSol(telemetry.cash_sol)}</dd></div>
            <div><dt className="text-slate-400">Nominal exposure</dt><dd>{formatSol(telemetry.nominal_exposure_sol)}</dd></div>
            <div><dt className="text-slate-400">Open positions</dt><dd>{telemetry.open_count} / {telemetry.max_positions}</dd></div>
            <div>
              <dt className="text-slate-400">Daily PnL / loss limit</dt>
              <dd>{formatSol(telemetry.daily_pnl_sol, true)} / {formatSol(telemetry.daily_loss_limit_sol)}</dd>
              {telemetry.daily_loss_halted && <dd className="text-amber-300">Entries halted</dd>}
            </div>
            <div className="col-span-2">
              <dt className="text-slate-400">Cash + net exit estimates</dt>
              <dd>{telemetry.portfolio_net_exit_value_sol === null
                ? `Unknown (${telemetry.valuation_coverage} quote coverage)`
                : formatSol(telemetry.portfolio_net_exit_value_sol)}</dd>
            </div>
          </dl>
          {telemetry.candidate_session && <CandidateSessionPanel session={telemetry.candidate_session} />}
          <AdaptivePositionHero position={selected} />
          <section className="min-w-0 rounded-2xl border border-slate-800 bg-slate-900/60">
            <h2 className="border-b border-slate-800 px-5 py-3 text-sm font-semibold">Active Trades</h2>
            <div className="h-72 overflow-auto" role="region" aria-label="Active trades table" tabIndex={0}>
              <table className="w-full min-w-[48rem] whitespace-nowrap text-left text-xs">
                <thead className="sticky top-0 z-10 bg-slate-950 text-slate-400">
                  <tr>
                    {["Token", "Entry SOL", "Est. net exit SOL", "Net unrealized SOL / %", "Held", "Decision / protection", "Position"].map((label) => (
                      <th key={label} scope="col" className="px-4 py-3 font-medium">{label}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800 font-mono">
                  {telemetry.positions.map((row) => (
                    <tr key={row.lifecycle_id} className={row.lifecycle_id === selectedId ? "bg-sky-950/40" : undefined}>
                      <td className="px-4 py-3">
                        <span className="block max-w-32 truncate font-semibold" title={row.symbol}>{row.symbol}</span>
                        <span className="block max-w-32 truncate text-slate-400" title={row.mint}>{row.mint}</span>
                      </td>
                      <td className="px-4 py-3">{formatSol(row.entry_sol)}</td>
                      <td className="px-4 py-3">{row.exit_net_sol === null ? displayStatus(row.quote_status) : formatSol(row.exit_net_sol)}</td>
                      <td className={`px-4 py-3 ${row.net_unrealized_sol === null ? "text-slate-400" : row.net_unrealized_sol > 0 ? "text-emerald-400" : row.net_unrealized_sol < 0 ? "text-rose-400" : "text-slate-200"}`}>
                        {row.net_unrealized_sol === null
                          ? "Unknown"
                          : `${formatSol(row.net_unrealized_sol, true)} / ${displayPercent(row.net_unrealized_pct)}`}
                      </td>
                      <td className="px-4 py-3">{displayDuration(row.holding_seconds)}</td>
                      <td className="px-4 py-3">
                        {row.assessment && <div>{displayStatus(row.assessment.action)}{row.assessment.stale ? " (stale)" : ""}</div>}
                        <div className="text-slate-400">{displayStatus(row.protection)}</div>
                      </td>
                      <td className="px-4 py-3">
                        <button type="button" aria-label={`View ${row.symbol} (${row.mint})`}
                          aria-pressed={row.lifecycle_id === selectedId}
                          className="rounded border border-slate-700 px-2 py-1 aria-pressed:border-sky-500 aria-pressed:text-sky-300"
                          onClick={() => setSelectedId(row.lifecycle_id)}>View</button>
                      </td>
                    </tr>
                  ))}
                  {telemetry.positions.length === 0 && (
                    <tr><td colSpan={7} className="px-4 py-6 text-slate-400">No open positions.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
          <RecentTradesTable
            trades={telemetry.closed_trades}
            historyLabel="Recent lifecycles from DuckDB (up to 15 newest first)"
          />
        </>
      ) : (
        <p className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4 text-sm text-slate-400">
          {connection === "Connecting" ? "Waiting for adaptive telemetry." : "Adaptive paper telemetry is unavailable."}
        </p>
      )}
    </main>
  );
}


function CandidateSessionPanel({ session }: { session: CandidateSession }) {
  const quote = session.latest_settlement;
  const safety = session.safety;
  const synthetic = session.provenance === "synthetic_fixture";
  const title = synthetic ? "Synthetic session" : session.provenance === "offline_real_contract_fixture"
    ? "Offline contract session" : "Actual-market paper session";
  const providerStatus = synthetic ? "Real providers unqualified" :
    session.real_provider_status === "ACTIVATION_DISABLED" ? "Actual transport disabled" : "Authorized provider data";
  const age = (seconds: number | null) => seconds === null ? "Unknown" : `${seconds.toFixed(1)}s`;
  return (
    <section aria-label={title} className="min-w-0 rounded-2xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
      <h2 className="text-sm font-semibold">{title}</h2>
      <p className="mt-1 text-slate-300">{providerStatus} · {displayStatus(session.status)} · {displayStatus(session.budget.phase)}</p>
      <p className="mt-2">Simulated PnL {formatSol(session.session_pnl_sol, true)} · {session.configured_positions} configured slots</p>
      <p className={session.protection_degraded ? "mt-1 text-amber-300" : "mt-1"}>
        Protection {displayStatus(session.protection)}
        {session.pending_exit && ` · Pending exit ${displayStatus(session.pending_exit)}`}
        {session.unresolved_exposure && " · Unresolved exposure"}
      </p>
      {session.entry_halt && <p className="mt-1 text-amber-300">Entries paused · {displayStatus(session.entry_halt)}</p>}
      {session.budget.entry_ends_at && session.budget.shutdown_ends_at && <dl className="mt-3 grid gap-2 sm:grid-cols-2">
        <div><dt className="text-slate-400">Entry cutoff</dt><dd>{new Date(session.budget.entry_ends_at).toISOString()}</dd></div>
        <div><dt className="text-slate-400">Shutdown cutoff</dt><dd>{new Date(session.budget.shutdown_ends_at).toISOString()}</dd></div>
      </dl>}
      {session.clock_status && <p className="mt-2">Clock · {displayStatus(session.clock_status)}</p>}
      {safety && (
        <details className="mt-3">
          <summary>Last entry safety · {displayStatus(safety.status)} · {safety.freshness}</summary>
          <p className="mt-2 break-all">{safety.mint} · {displayStatus(safety.reason)}</p>
          {safety.persistent_veto && <p className="text-amber-300">Persistent mint veto</p>}
          <p>Estimated slot age {age(safety.estimated_slot_age_seconds)} · Local account age {age(safety.account_observation_age_seconds)} · Local market age {age(safety.market_observation_age_seconds)}</p>
          <p>Supplemental token intelligence {displayStatus(safety.token_supplemental_status)} · Historical intelligence {displayStatus(safety.historical_supplemental_status)}</p>
          <p>True chain-state age, upstream market age, and sellability coverage unknown</p>
        </details>
      )}
      <details className="mt-3">
        <summary>{synthetic ? "Mock request attempts" : "Provider request attempts"}</summary>
        <ul className="mt-2 grid gap-1 sm:grid-cols-2">
          {session.budget.usage.map(({ provider, lane, used, remaining }) => (
            <li key={`${provider}-${lane}`}>{provider} · {lane} · {used} used, {remaining} remaining</li>
          ))}
        </ul>
        <p className="mt-2">Backoff · {session.budget.providers_in_backoff?.join(", ") || (session.budget.providers_in_backoff ? "None" : "Unknown")}</p>
      </details>
      {quote && (
        <details className="mt-3">
          <summary>Latest simulated {quote.side} settlement</summary>
          <p className="mt-2 break-words">Provider output {quote.quoted_output}, minimum {quote.minimum_output}, simulated {quote.simulated_output} atomic units</p>
          <p>Assumed fee {quote.assumed_network_fee_sol} SOL · Actual costs unknown</p>
          <p>Additional cost sensitivity · {quote.extra_cost_10_bps_lamports} lamports at 10 bps, {quote.extra_cost_50_bps_lamports} at 50 bps</p>
        </details>
      )}
      {session.events.length > 0 && (
        <details className="mt-3">
          <summary>Candidate decisions</summary>
          <ul className="mt-2 max-h-40 space-y-2 overflow-auto">
            {[...session.events].reverse().map((event, index) => (
              <li className="break-all" key={`${event.observed_at}-${index}`}>
                {displayStatus(event.status)} · <time dateTime={event.observed_at}>{new Date(event.observed_at).toLocaleTimeString()}</time>
                {event.reason && ` · ${displayStatus(event.reason)}`}
                {event.mint && ` · ${event.mint}`}
                {event.evidence_at && ` · Evidence ${event.evidence_status}`}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
