import { createRoot } from "react-dom/client";
import { DashboardClient } from "../src/components/AdaptiveDashboardClient";
import type { AdaptivePosition, AdaptiveTelemetry } from "../src/lib/adaptive-telemetry";

const rows: AdaptivePosition[] = Array.from({ length: 10 }, (_, index) => ({
  lifecycle_id: String(index), opened_at: "2026-11-30T12:00:00Z",
  symbol: `Token ${index}`, mint: String(index).repeat(32),
  pair_address: "fixture-pool", dex_id: "fixture-dex",
  entry_sol: 0.1, entry_fee_sol: 0.001, remaining_cost_basis_sol: 0.1, holding_seconds: 120,
  mark_sol: null, mark_status: "unavailable", mark_source: null, mark_observed_at: null,
  price_status: "DENOMINATION_UNAVAILABLE",
  quote_status: index === 1 ? "current" : "stale", quote_observed_at: null, quote_source: null,
  exit_gross_sol: index === 1 ? 0.102 : null, exit_net_sol: index === 1 ? 0.101 : null,
  net_unrealized_sol: index === 1 ? 0 : null, net_unrealized_pct: index === 1 ? 0 : null,
  assessment: null, protection: "MONITORING",
}));
const closed = {
  lifecycle_id: "closed-1", mint: "closed", symbol: "Closed fixture",
  entry_sol: 0.1, exit_sol: 0.11, pnl_sol: null, pnl_pct: null, net_pnl_known: false,
  exit_reason: "PROTECTION", strategy: "ADAPTIVE_PAPER", closed_at: "2026-11-30T12:00:01Z",
};
const scenarios = [rows, [...rows].reverse(), rows.slice(2), []];
let requests = 0;
globalThis.fetch = async (input) => {
  assert(input === "/api/adaptive/telemetry", "fetch uses the same-origin route");
  const positions = scenarios[Math.min(requests++, scenarios.length - 1)];
  const evidenceMode = requests === 2;
  const result: AdaptiveTelemetry = {
    execution_mode: "paper", data_mode: evidenceMode ? "offline_contract_fixture" : "mock", cash_sol: 2,
    nominal_exposure_sol: 0.1 * positions.length, open_count: positions.length, max_positions: 10,
    daily_pnl_sol: 0, daily_loss_limit_sol: 0.3, daily_loss_halted: false,
    valuation_coverage: "partial", portfolio_net_exit_value_sol: null, net_unrealized_sol: null,
    positions, closed_trades: [closed],
    candidate_session: requests <= 2 ? {
      provenance: evidenceMode ? "offline_real_contract_fixture" : "synthetic_fixture",
      real_provider_status: evidenceMode ? "ACTIVATION_DISABLED" : "UNQUALIFIED", status: "RUNNING",
      clock_status: evidenceMode ? "injected_fixture" : null,
      safety: evidenceMode ? {
        mint: "fixture-mint", status: "UNSAFE", reason: "TOKEN_V2_IS_SUS", persistent_veto: true,
        freshness: "unavailable", estimated_slot_age_seconds: null,
        account_observation_age_seconds: null, market_observation_age_seconds: null,
        token_supplemental_status: "UNKNOWN", historical_supplemental_status: "UNKNOWN",
        upstream_market_age_seconds: null, true_chain_state_age_seconds: null,
      } : null,
      recovered_exit_only: false, configured_positions: 10, session_pnl_sol: -0.00027,
      entry_halt: "PROTECTION_DEGRADED", protection: "EXIT_PENDING", protection_degraded: true,
      pending_exit: "HARD_STOP", unresolved_exposure: false, actual_costs_sol: null,
      budget: {
        session_id: "fixture", phase: "ENTRY", started_at: "2026-11-30T12:00:00Z",
        entry_ends_at: "2026-11-30T12:15:00Z", shutdown_ends_at: "2026-11-30T12:16:00Z",
        usage: [{ provider: "jupiter", lane: "reserved", used: 1, remaining: 63 }],
        ordinary_halted: false, providers_in_backoff: [],
      },
      events: [{
        status: "BUY_BLOCKED", reason: "CANDIDATE_RESPONSE_TOO_LARGE", mint: "fixture-mint",
        pool: "fixture-pool", dex: "fixture-dex", version: 1, observed_at: "2026-11-30T12:00:00Z",
        evidence_at: null, evidence_status: "unavailable", evidence_source: null,
      }],
      latest_settlement: null,
    } : null,
  };
  return Response.json(result);
};

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

async function until(predicate: () => boolean) {
  for (let elapsed = 0; elapsed < 2800; elapsed += 25) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  throw new Error("Timed out waiting for component update");
}

const activeTable = () => document.querySelector('[aria-label="Active trades table"]') as HTMLElement;
const selected = () => document.querySelector("main h3")?.textContent;
const firstSymbol = () => activeTable()?.querySelector("tbody td span")?.textContent;

async function run() {
  const mount = document.createElement("div");
  document.body.append(mount);
  createRoot(mount).render(<DashboardClient />);
  await until(() => selected() === "Token 0");
  const summary = document.querySelector('[aria-label="Synthetic session"]');
  assert(summary?.textContent?.includes("Real providers unqualified"), "fixture qualification is explicit");
  assert(summary?.textContent?.includes("Pending exit hard stop"), "pending exit is surfaced");
  assert(summary?.textContent?.includes("1 used, 63 remaining"), "reserved attempt usage is shown");
  const table = activeTable();
  assert(table.scrollHeight > table.clientHeight, "active rows scroll vertically");
  const header = table.querySelector("thead");
  assert(header && getComputedStyle(header).position === "sticky", "table header is sticky");
  table.scrollTop = 100;
  assert(header.getBoundingClientRect().top <= table.getBoundingClientRect().top + 1, "header stays at the top");
  assert(document.querySelectorAll("main section:last-child table tbody tr").length === 1,
    "one recent closed row per lifecycle");
  if (window.innerWidth <= 500) {
    assert(table.scrollWidth > table.clientWidth, "narrow viewport scrolls table horizontally");
    assert(document.documentElement.scrollWidth <= window.innerWidth, "dashboard fits viewport");
  }
  const view = table.querySelector<HTMLButtonElement>('button[aria-label^="View Token 1 "]');
  assert(view, "second lifecycle has a View button");
  view.scrollIntoView({ block: "nearest", inline: "end" });
  const bounds = view.getBoundingClientRect();
  assert(bounds.left >= 0 && bounds.right <= window.innerWidth, "View can be reached in the viewport");
  view.click();
  await until(() => selected() === "Token 1");
  assert(view.getAttribute("aria-pressed") === "true", "View updates the selected state");
  assert(mount.textContent?.includes("0.0000 SOL / 0.00%"), "known zero PnL is rendered");
  assert(mount.textContent?.includes("Unknown"), "unknown PnL is rendered");
  await new Promise((resolve) => setTimeout(resolve, 450));
  await until(() => firstSymbol() === "Token 9");
  assert(selected() === "Token 1", "selected lifecycle survives reorder");
  const evidencePanel = document.querySelector('[aria-label="Offline contract session"]');
  assert(evidencePanel?.textContent?.includes("Actual transport disabled"), "offline provenance is explicit");
  assert(evidencePanel?.textContent?.includes("Persistent mint veto"), "persistent veto is visible");
  assert(mount.textContent?.includes("OFFLINE CONTRACT FIXTURE"), "fixture gets a distinct mode label");
  await new Promise((resolve) => setTimeout(resolve, 450));
  await until(() => selected() === "Token 2");
  await new Promise((resolve) => setTimeout(resolve, 450));
  await until(() => mount.textContent?.includes("No open positions.") === true);
  assert(selected() === undefined, "empty state clears the hero selection");
  document.body.dataset.result = "passed";
}

void run().catch((error: Error) => {
  document.body.dataset.result = "failed";
  const output = document.createElement("pre");
  output.textContent = error.message;
  document.body.append(output);
});
