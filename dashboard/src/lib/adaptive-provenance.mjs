const sessionSources = {
  mock: ["synthetic_fixture", "UNQUALIFIED"],
  offline_contract_fixture: ["offline_real_contract_fixture", "ACTIVATION_DISABLED"],
  actual_market_paper: ["actual_market_paper", "AUTHORIZED"],
};

export function hasAdaptiveProvenance(payload) {
  if (payload?.execution_mode !== "paper" || typeof payload.data_mode !== "string" || !Object.hasOwn(sessionSources, payload.data_mode) ||
      !Array.isArray(payload.positions) || !Array.isArray(payload.closed_trades)) return false;
  const session = payload.candidate_session;
  if (session == null) return payload.data_mode === "mock";
  const [provenance, activation] = sessionSources[payload.data_mode];
  return session.provenance === provenance && session.real_provider_status === activation;
}
