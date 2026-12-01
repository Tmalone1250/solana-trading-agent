"""Read-only ASGI telemetry for an injected offline adaptive paper runner."""

from typing import Literal, Protocol
from uuid import UUID

from fastapi import FastAPI, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, FiniteFloat, model_serializer
from uvicorn import Config

HOST = "127.0.0.1"
PORT = 8002
PATH = "/api/adaptive/telemetry"
Freshness = Literal["current", "stale", "unavailable"]
DataMode = Literal["mock", "offline_contract_fixture", "actual_market_paper"]
_PROVENANCE = {
    "mock": ("synthetic_fixture", "UNQUALIFIED"),
    "offline_contract_fixture": ("offline_real_contract_fixture", "ACTIVATION_DISABLED"),
    "actual_market_paper": ("actual_market_paper", "AUTHORIZED"),
}


class SnapshotSource(Protocol):
    def snapshot(self) -> dict: ...


class Assessment(BaseModel):
    action: Literal["HOLD", "PROTECT", "EXIT", "INSUFFICIENT_EVIDENCE"]
    observed_at: AwareDatetime
    stale: bool


class Position(BaseModel):
    lifecycle_id: str
    symbol: str
    mint: str
    pair_address: str
    dex_id: str
    opened_at: AwareDatetime
    entry_sol: FiniteFloat
    entry_fee_sol: FiniteFloat
    remaining_cost_basis_sol: FiniteFloat
    holding_seconds: FiniteFloat
    mark_sol: FiniteFloat | None
    mark_status: Freshness
    mark_source: Literal["DEXSCREENER_PINNED_PAIR"] | None
    mark_observed_at: AwareDatetime | None
    price_status: Literal["SOL", "DENOMINATION_UNAVAILABLE", "PRICE_UNAVAILABLE"] | None
    exit_gross_sol: FiniteFloat | None
    exit_net_sol: FiniteFloat | None
    quote_status: Freshness
    quote_source: Literal["JUPITER_ORDER"] | None
    quote_observed_at: AwareDatetime | None
    net_unrealized_sol: FiniteFloat | None
    net_unrealized_pct: FiniteFloat | None
    assessment: Assessment | None
    protection: str


class ClosedTrade(BaseModel):
    lifecycle_id: str | None
    symbol: str
    mint: str
    entry_sol: FiniteFloat | None
    entry_fee_sol: FiniteFloat | None
    total_fees_sol: FiniteFloat | None
    exit_sol: FiniteFloat
    pnl_sol: FiniteFloat | None
    pnl_pct: FiniteFloat | None
    gross_pnl_sol: FiniteFloat | None
    net_pnl_known: bool
    lifecycle_complete: bool
    fee_accounting_status: str
    exit_reason: str
    strategy: str
    closed_at: str


class ReadOnlyModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BudgetUse(ReadOnlyModel):
    provider: Literal["jupiter", "dexscreener", "rugcheck", "gecko", "gemini", "rpc"]
    lane: Literal["ordinary", "reserved"]
    used: int
    remaining: int


class CandidateBudgetView(ReadOnlyModel):
    session_id: UUID
    phase: Literal["ENTRY", "SHUTDOWN", "ENDED", "CLOCK_UNAVAILABLE"]
    started_at: AwareDatetime
    entry_ends_at: AwareDatetime | None
    shutdown_ends_at: AwareDatetime | None
    usage: tuple[BudgetUse, ...]
    ordinary_halted: bool
    providers_in_backoff: tuple[str, ...] | None


class CandidateEventView(ReadOnlyModel):
    status: str
    observed_at: AwareDatetime
    mint: str | None
    pool: str | None
    dex: str | None
    version: int | None
    evidence_at: AwareDatetime | None
    evidence_status: Freshness
    evidence_source: Literal["synthetic_request", "offline_real_contract_fixture", "actual_market_paper"] | None
    reason: str | None


class SettledCandidateQuote(ReadOnlyModel):
    lifecycle_id: UUID
    side: Literal["BUY", "SELL"]
    quoted_output: int
    minimum_output: int
    simulated_output: int
    assumed_network_fee_sol: FiniteFloat
    extra_cost_10_bps_lamports: int
    extra_cost_50_bps_lamports: int


class EntrySafetyView(ReadOnlyModel):
    mint: str
    status: Literal["UNKNOWN", "UNAVAILABLE", "UNSAFE", "VALID_BOUNDED"]
    reason: str
    persistent_veto: bool
    freshness: Freshness
    estimated_slot_age_seconds: FiniteFloat | None
    account_observation_age_seconds: FiniteFloat | None
    market_observation_age_seconds: FiniteFloat | None
    token_supplemental_status: Literal["UNKNOWN", "VALID_BOUNDED"]
    historical_supplemental_status: Literal["UNKNOWN", "UNAVAILABLE", "VALID_BOUNDED"]
    upstream_market_age_seconds: None
    true_chain_state_age_seconds: None


class CandidateSessionView(ReadOnlyModel):
    provenance: Literal["synthetic_fixture", "offline_real_contract_fixture", "actual_market_paper"] = "synthetic_fixture"
    real_provider_status: Literal["UNQUALIFIED", "ACTIVATION_DISABLED", "AUTHORIZED"] = "UNQUALIFIED"
    clock_status: Literal["unavailable", "injected_fixture", "linux_kernel_reported"] | None = None
    safety: EntrySafetyView | None = None
    status: Literal["READY", "RUNNING", "COMPLETED", "CANCELLED", "FAILED"]
    recovered_exit_only: bool
    configured_positions: int
    session_pnl_sol: FiniteFloat
    entry_halt: str | None
    protection: str
    protection_degraded: bool
    pending_exit: Literal["HARD_STOP", "SESSION_SHUTDOWN"] | None
    unresolved_exposure: bool
    actual_costs_sol: None = None
    budget: CandidateBudgetView
    events: tuple[CandidateEventView, ...]
    latest_settlement: SettledCandidateQuote | None


    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        result = handler(self)
        if self.provenance == "synthetic_fixture":
            result.pop("clock_status", None)
            result.pop("safety", None)
        return result


class AdaptiveTelemetry(BaseModel):
    execution_mode: Literal["paper"] = "paper"
    data_mode: DataMode = "mock"
    cash_sol: FiniteFloat
    nominal_exposure_sol: FiniteFloat
    open_count: int
    max_positions: int
    daily_pnl_sol: FiniteFloat
    daily_loss_limit_sol: FiniteFloat
    daily_loss_halted: bool
    valuation_coverage: Literal["complete", "partial", "unavailable"]
    portfolio_net_exit_value_sol: FiniteFloat | None
    net_unrealized_sol: FiniteFloat | None
    positions: list[Position]
    closed_trades: list[ClosedTrade]
    candidate_session: CandidateSessionView | None = None


def build_telemetry(snapshot: dict) -> AdaptiveTelemetry:
    return _build_telemetry(snapshot, "mock")


def _build_telemetry(snapshot: dict, mode: DataMode) -> AdaptiveTelemetry:
    session = snapshot.get("candidate_session")
    if session is not None:
        session = CandidateSessionView.model_validate(session)
        if (session.provenance, session.real_provider_status) != _PROVENANCE[mode]:
            raise ValueError("TELEMETRY_PROVENANCE_MISMATCH")
    elif mode != "mock":
        raise ValueError("EVIDENCE_SESSION_REQUIRED")
    positions = []
    for row in snapshot["positions"]:
        quote = (row.get("quote") or {}) if row["quote_status"] == "current" else {}
        net_return = row.get("net_return") if quote else None
        positions.append(Position.model_validate({
            **row,
            "mark_sol": row.get("mark_sol") if row["mark_status"] == "current" else None,
            "exit_gross_sol": quote.get("gross_sol"),
            "exit_net_sol": quote.get("net_sol"),
            "net_unrealized_sol": row.get("net_unrealized_sol") if quote else None,
            "net_unrealized_pct": net_return * 100 if net_return is not None else None,
        }))

    covered = [p for p in positions if p.exit_net_sol is not None and p.net_unrealized_sol is not None]
    complete = len(covered) == len(positions)
    cash = snapshot["cash_sol"]
    return AdaptiveTelemetry(
        data_mode=mode,
        cash_sol=cash,
        nominal_exposure_sol=sum(p.remaining_cost_basis_sol for p in positions),
        open_count=len(positions),
        max_positions=snapshot["max_positions"],
        daily_pnl_sol=snapshot["daily_pnl_sol"],
        daily_loss_limit_sol=snapshot["daily_loss_limit_sol"],
        daily_loss_halted=snapshot["daily_loss_halted"],
        valuation_coverage="complete" if complete else "partial" if covered else "unavailable",
        portfolio_net_exit_value_sol=cash + sum(p.exit_net_sol for p in covered) if complete else None,
        net_unrealized_sol=sum(p.net_unrealized_sol for p in covered) if complete else None,
        positions=positions,
        closed_trades=snapshot["closed_trades"],
        candidate_session=session,
    )


def create_adaptive_telemetry_app(source: SnapshotSource | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @app.get(PATH, response_model=AdaptiveTelemetry)
    async def telemetry(response: Response) -> AdaptiveTelemetry:
        if source is not None:
            try:
                from adaptive_candidate_session import EvidenceCandidateSession

                if type(source) is EvidenceCandidateSession:
                    mode = EvidenceCandidateSession.data_mode(source)
                    snapshot = EvidenceCandidateSession.snapshot(source)
                else:
                    mode, snapshot = "mock", source.snapshot()
                payload = _build_telemetry(snapshot, mode)
            except Exception:
                pass
            else:
                response.headers["Cache-Control"] = "no-store"
                return payload
        raise HTTPException(
            status_code=503, detail="Adaptive paper telemetry unavailable",
            headers={"Cache-Control": "no-store"},
        )

    return app


def local_adaptive_telemetry_config(source: SnapshotSource | None = None, **options) -> Config:
    """Prepare the loopback-only configuration for the local dashboard."""
    return Config(create_adaptive_telemetry_app(source), host=HOST, port=PORT, **options)
