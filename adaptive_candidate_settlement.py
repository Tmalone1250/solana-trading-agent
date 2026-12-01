"""Evidence contracts for synthetic Metis settlement fixtures."""

from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from math import isfinite
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict

from adaptive_quote import CandidateQuote, CandidateQuoteRejected
from config import LAMPORTS_PER_SOL


NETWORK_FEE_SOL = 0.00001


class SyntheticSafety(BaseModel):
    """Two explicit offline safety verdict inputs for one mint."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    provenance: Literal["synthetic_fixture"]
    mint: str
    shield_observed_at: AwareDatetime
    rugcheck_observed_at: AwareDatetime
    shield_severities: tuple[Literal["info", "warning", "danger", "critical"], ...]
    rugcheck_severities: tuple[Literal["info", "warn", "danger", "critical"], ...]
    token_is_sus: bool | None = None

    def assert_safe(self, mint: str, now: datetime):
        if self.mint != mint:
            raise CandidateQuoteRejected("SYNTHETIC_SAFETY_MINT_MISMATCH")
        if not all(
            0 <= (now - observed).total_seconds() <= 60
            for observed in (self.shield_observed_at, self.rugcheck_observed_at)
        ):
            raise CandidateQuoteRejected("STALE_SYNTHETIC_SAFETY")
        if self.token_is_sus or {"danger", "critical"}.intersection(
            self.shield_severities + self.rugcheck_severities
        ):
            raise CandidateQuoteRejected("SYNTHETIC_SAFETY_UNSAFE")


@dataclass(frozen=True)
class SettlementIdentity:
    order_id: UUID
    lifecycle_id: UUID
    version: int
    side: Literal["BUY", "SELL"]
    input_mint: str
    output_mint: str
    input_atomic: int
    decimals: int
    pool: str
    dex: str
    approval: tuple[datetime, datetime, float] | None


@dataclass(frozen=True)
class BoundCandidateQuote:
    identity: SettlementIdentity
    quote: CandidateQuote

    def check(self, identity, utc_now, monotonic_now):
        if self.identity != identity:
            raise CandidateQuoteRejected("SETTLEMENT_QUOTE_IDENTITY_CHANGED")
        if (
            utc_now.utcoffset() is None or utc_now < self.quote.observed_at
            or not isfinite(monotonic_now)
        ):
            raise CandidateQuoteRejected("INVALID_CANDIDATE_CLOCK")
        self.quote.assert_current(utc_now, monotonic_now)

    def evidence(self, safety, session_pnl_delta):
        identity, quote = self.identity, self.quote
        # Additional cost sensitivity uses input SOL for BUY and simulated output
        # SOL for SELL. Round each adverse scenario up to a whole lamport.
        sol_atoms = identity.input_atomic if identity.side == "BUY" else quote.simulated_output
        return {
            "source": "SYNTHETIC_METIS_ORDER",
            "order_id": str(identity.order_id),
            "lifecycle_id": str(identity.lifecycle_id),
            "version": identity.version,
            "side": identity.side,
            "input_mint": identity.input_mint,
            "output_mint": identity.output_mint,
            "input_atomic": identity.input_atomic,
            "decimals": identity.decimals,
            "observation_pool": identity.pool,
            "observation_dex": identity.dex,
            "approval": {
                "approved_at": identity.approval[0].isoformat(),
                "price_observed_at": identity.approval[1].isoformat(),
                "price_native": identity.approval[2],
            } if identity.approval else None,
            "requested_at": quote.observed_at.isoformat(),
            "expires_at": quote.expires_at.isoformat() if quote.expires_at else None,
            "router": "metis",
            "route": [asdict(leg) for leg in quote.legs],
            "terminal_output": quote.terminal_output,
            "quoted_output": quote.quoted_output,
            "minimum_output": quote.minimum_output,
            "simulated_output": quote.simulated_output,
            "impact_pct": str(quote.impact_pct),
            "slippage_bps": quote.slippage_bps,
            "fee_mint": quote.fee_mint,
            "fee_bps": quote.fee_bps,
            "platform_fee_bps": quote.platform_fee_bps,
            "reported_platform_fee_amount": quote.reported_platform_fee_amount,
            "fee_model": "quoted_output_assumed_fee_inclusive",
            "actual_fee_denomination": None,
            "actual_network_fee_sol": None,
            "assumed_network_fee_sol": NETWORK_FEE_SOL,
            "extra_cost_sensitivity_lamports": {
                str(bps): (sol_atoms * bps + 9999) // 10_000 for bps in (10, 50)
            },
            "session_pnl_delta_sol": session_pnl_delta,
            "safety": safety.model_dump(mode="json") if safety is not None else None,
        }


def check_entry_quote(receipt, price_native):
    quote = receipt.quote
    if abs(quote.impact_pct) > 1 or quote.slippage_bps > 50:
        raise CandidateQuoteRejected("CANDIDATE_ENTRY_IMPACT_OR_SLIPPAGE")
    source = Decimal(receipt.identity.input_atomic) / LAMPORTS_PER_SOL
    observed = Decimal(str(price_native))
    token_scale = 10 ** receipt.identity.decimals
    quoted_ratio = source * token_scale / quote.quoted_output / observed
    worst_ratio = source * token_scale / quote.simulated_output / observed
    if not Decimal("0.99") <= quoted_ratio <= Decimal("1.01"):
        raise CandidateQuoteRejected("CANDIDATE_ENTRY_DRIFT")
    if worst_ratio > Decimal("1.015"):
        raise CandidateQuoteRejected("CANDIDATE_WORST_CASE_DRIFT")
