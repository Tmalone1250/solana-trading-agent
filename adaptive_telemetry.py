"""Read-only ASGI telemetry for an injected offline adaptive paper runner."""

from typing import Literal, Protocol

from fastapi import FastAPI, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, FiniteFloat
from uvicorn import Config

HOST = "127.0.0.1"
PORT = 8002
PATH = "/api/adaptive/telemetry"
Freshness = Literal["current", "stale", "unavailable"]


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


class AdaptiveTelemetry(BaseModel):
    execution_mode: Literal["paper"] = "paper"
    data_mode: Literal["mock"] = "mock"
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


def build_telemetry(snapshot: dict) -> AdaptiveTelemetry:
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
    )


def create_adaptive_telemetry_app(source: SnapshotSource | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @app.get(PATH, response_model=AdaptiveTelemetry)
    async def telemetry(response: Response) -> AdaptiveTelemetry:
        if source is not None:
            try:
                payload = build_telemetry(source.snapshot())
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


def local_adaptive_telemetry_config(source: SnapshotSource | None = None) -> Config:
    """Prepare the loopback-only configuration for the local dashboard."""
    return Config(create_adaptive_telemetry_app(source), host=HOST, port=PORT)
