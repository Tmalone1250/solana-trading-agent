import type { ClosedTrade } from "./types";

export type AdaptiveDataMode = "mock" | "offline_contract_fixture" | "actual_market_paper";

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

export interface CandidateSession {
  provenance: "synthetic_fixture" | "offline_real_contract_fixture" | "actual_market_paper";
  real_provider_status: "UNQUALIFIED" | "ACTIVATION_DISABLED" | "AUTHORIZED";
  clock_status?: "unavailable" | "injected_fixture" | "linux_kernel_reported" | null;
  safety?: {
    mint: string;
    status: "UNKNOWN" | "UNAVAILABLE" | "UNSAFE" | "VALID_BOUNDED";
    reason: string;
    persistent_veto: boolean;
    freshness: Freshness;
    estimated_slot_age_seconds: number | null;
    account_observation_age_seconds: number | null;
    market_observation_age_seconds: number | null;
    token_supplemental_status: string;
    historical_supplemental_status: string;
    upstream_market_age_seconds: null;
    true_chain_state_age_seconds: null;
  } | null;
  status: "READY" | "RUNNING" | "COMPLETED" | "CANCELLED" | "FAILED";
  recovered_exit_only: boolean;
  configured_positions: number;
  session_pnl_sol: number;
  entry_halt: string | null;
  protection: string;
  protection_degraded: boolean;
  pending_exit: "HARD_STOP" | "SESSION_SHUTDOWN" | null;
  unresolved_exposure: boolean;
  actual_costs_sol: null;
  budget: {
    session_id: string;
    phase: "ENTRY" | "SHUTDOWN" | "ENDED" | "CLOCK_UNAVAILABLE";
    started_at: string;
    entry_ends_at: string | null;
    shutdown_ends_at: string | null;
    usage: { provider: string; lane: "ordinary" | "reserved"; used: number; remaining: number }[];
    ordinary_halted: boolean;
    providers_in_backoff: string[] | null;
  };
  events: {
    status: string; observed_at: string; mint: string | null; pool: string | null;
    dex: string | null; version: number | null; evidence_at: string | null;
    evidence_status: Freshness; evidence_source: "synthetic_request" | "offline_real_contract_fixture" | "actual_market_paper" | null; reason: string | null;
  }[];
  latest_settlement: {
    lifecycle_id: string; side: "BUY" | "SELL"; quoted_output: number; minimum_output: number;
    simulated_output: number; assumed_network_fee_sol: number;
    extra_cost_10_bps_lamports: number; extra_cost_50_bps_lamports: number;
  } | null;
}

export interface AdaptiveTelemetry {
  execution_mode: "paper";
  data_mode: AdaptiveDataMode;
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
  candidate_session?: CandidateSession | null;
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
