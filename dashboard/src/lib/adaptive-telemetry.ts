import type { ClosedTrade } from "./types";

type Freshness = "current" | "stale" | "unavailable";

export interface AdaptivePosition {
  lifecycle_id: string;
  symbol: string;
  mint: string;
  pair_address: string;
  dex_id: string;
  opened_at: string;
  entry_sol: number;
  entry_fee_sol: number;
  remaining_cost_basis_sol: number;
  holding_seconds: number;
  mark_sol: number | null;
  mark_status: Freshness;
  mark_source: string | null;
  mark_observed_at: string | null;
  price_status: "SOL" | "DENOMINATION_UNAVAILABLE" | "PRICE_UNAVAILABLE" | null;
  exit_gross_sol: number | null;
  exit_net_sol: number | null;
  quote_status: Freshness;
  quote_source: string | null;
  quote_observed_at: string | null;
  net_unrealized_sol: number | null;
  net_unrealized_pct: number | null;
  assessment: { action: string; observed_at: string; stale: boolean } | null;
  protection: string;
}

export interface AdaptiveTelemetry {
  execution_mode: "paper";
  data_mode: "mock";
  cash_sol: number;
  nominal_exposure_sol: number;
  open_count: number;
  max_positions: number;
  daily_pnl_sol: number;
  daily_loss_limit_sol: number;
  daily_loss_halted: boolean;
  valuation_coverage: "complete" | "partial" | "unavailable";
  portfolio_net_exit_value_sol: number | null;
  net_unrealized_sol: number | null;
  positions: AdaptivePosition[];
  closed_trades: ClosedTrade[];
}

export function selectLifecycle(
  rows: Pick<AdaptivePosition, "lifecycle_id" | "opened_at">[],
  selected: string | null,
): string | null {
  if (rows.some((row) => row.lifecycle_id === selected)) return selected;
  const ordered = [...rows].sort(
    (a, b) => Date.parse(a.opened_at) - Date.parse(b.opened_at) ||
      a.lifecycle_id.localeCompare(b.lifecycle_id),
  );
  return ordered[0]?.lifecycle_id ?? null;
}

export function displayPercent(value: number | null): string {
  if (value === null) return "Unknown";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

export function displayDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 1) return `${Math.floor(seconds)}s`;
  if (minutes < 60) return `${minutes}m`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

export function displayStatus(status: string): string {
  return status.toLowerCase().replaceAll("_", " ");
}
