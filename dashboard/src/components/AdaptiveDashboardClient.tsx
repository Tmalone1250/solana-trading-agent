"use client";

import { useEffect, useState } from "react";
import { AdaptivePositionHero } from "@/components/ActivePositionHero";
import { RecentTradesTable } from "@/components/RecentTradesTable";
import {
  type AdaptiveTelemetry,
  displayDuration,
  displayPercent,
  displayStatus,
  selectLifecycle,
} from "@/lib/adaptive-telemetry";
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
        if (payload.execution_mode !== "paper" || payload.data_mode !== "mock" ||
            !Array.isArray(payload.positions) || !Array.isArray(payload.closed_trades)) {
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
          PAPER · MOCK · {connection}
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
