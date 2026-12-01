"""Offline-only validation of the sampled Metis ExactIn quote shape."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import re

from state import is_valid_pool_address


MAX_ATOMIC = 2**53 - 1


class CandidateQuoteRejected(ValueError):
    """The quote cannot be used as a candidate paper receipt."""


def _reject(reason):
    raise CandidateQuoteRejected(reason)


def _integer(value, *, minimum=1, maximum=MAX_ATOMIC):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        _reject("INVALID_ATOMIC_OR_BPS")
    return value


def _decimal(value):
    if type(value) not in (str, int, float) or not re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,2})?", str(value)
    ) or len(str(value)) > 64:
        _reject("INVALID_DECIMAL")
    return Decimal(str(value))


@dataclass(frozen=True)
class MetisLeg:
    amm: str
    source: str
    target: str
    received: int
    sent: int
    bps: int


@dataclass(frozen=True)
class CandidateQuote:
    legs: tuple[MetisLeg, ...]
    quoted_output: int
    minimum_output: int
    simulated_output: int
    terminal_output: int
    fee_bps: int
    platform_fee_bps: int
    fee_mint: str
    reported_platform_fee_amount: int | None
    impact_pct: Decimal
    slippage_bps: int
    observed_at: datetime
    started_at: float
    expires_at: datetime | None
    last_valid_block_height: int | None

    def assert_current(self, now: datetime, monotonic_now: float):
        if not 0 <= monotonic_now - self.started_at <= 5:
            _reject("STALE_CANDIDATE_QUOTE")
        if self.expires_at is not None and now >= self.expires_at:
            _reject("EXPIRED_CANDIDATE_QUOTE")


def _route(raw, source, sink, amount):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 16:
        _reject("INVALID_ROUTE_LENGTH")
    inbound, outbound = defaultdict(int), defaultdict(list)
    keys, legs = set(), []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("swapInfo"), dict):
            _reject("INVALID_ROUTE_LEG")
        info = item["swapInfo"]
        amm, start, end = (info.get(key) for key in ("ammKey", "inputMint", "outputMint"))
        if not all(is_valid_pool_address(key) for key in (amm, start, end)):
            _reject("INVALID_ROUTE_ID")
        if start == end or end == source or start == sink or amm in keys or amm in (start, end):
            _reject("AMBIGUOUS_ROUTE_LEG")
        if "feeMint" in info or "feeAmount" in info:
            _reject("UNSUPPORTED_LEG_FEE_SHAPE")
        keys.add(amm)
        bps = _integer(item.get("bps"), maximum=10_000)
        if _decimal(item.get("percent")) * 100 != bps:
            _reject("INCONSISTENT_ROUTE_PERCENT")
        leg = MetisLeg(amm, start, end, _integer(info.get("inAmount")), _integer(info.get("outAmount")), bps)
        legs.append(leg)
        outbound[start].append(leg)
        inbound[end] += leg.sent

    complete, visiting = set(), set()

    def visit(mint):
        if mint in visiting:
            _reject("CYCLIC_ROUTE")
        if mint in complete:
            return
        visiting.add(mint)
        if mint != sink:
            group = outbound.get(mint, ())
            available = amount if mint == source else inbound[mint]
            if not group or sum(leg.received for leg in group) != available:
                _reject("ROUTE_INPUT_NOT_CONSERVED")
            if sum(leg.bps for leg in group) != 10_000:
                _reject("ROUTE_ALLOCATION_NOT_CONSERVED")
            for leg in group:
                if abs(leg.bps * available - leg.received * 10_000) * 2 > available:
                    _reject("ROUTE_ALLOCATION_ROUNDING")
                visit(leg.target)
        visiting.remove(mint)
        complete.add(mint)

    visit(source)
    if sink not in complete or any(leg.source not in complete for leg in legs):
        _reject("DISCONNECTED_ROUTE")
    return tuple(legs), inbound[sink]


def validate_metis_candidate(payload, *, input_mint, output_mint, amount, observed_at, started_at):
    """Validate the sampled offline contract. This does not qualify Metis for runtime."""
    if not isinstance(payload, dict) or payload.get("router") != "metis" or payload.get("swapMode") != "ExactIn":
        _reject("UNSUPPORTED_QUOTE_CONTRACT")
    if any(payload.get(key) is not None for key in ("transaction", "error", "errorCode", "errorMessage")):
        _reject("TRANSACTION_OR_ERROR_IN_QUOTE")
    if (
        not is_valid_pool_address(input_mint) or not is_valid_pool_address(output_mint, mint=input_mint)
        or payload.get("inputMint") != input_mint or payload.get("outputMint") != output_mint
        or _integer(payload.get("inAmount")) != _integer(amount)
    ):
        _reject("QUOTE_IDENTITY_OR_QUANTITY_MISMATCH")
    output = _integer(payload.get("outAmount"))
    threshold = _integer(payload.get("otherAmountThreshold"), maximum=output)
    fee_bps = _integer(payload.get("feeBps"), minimum=0, maximum=9999)
    platform_fee = payload.get("platformFee")
    fee_mint = payload.get("feeMint")
    if not isinstance(platform_fee, dict) or fee_mint not in (input_mint, output_mint):
        _reject("UNSUPPORTED_FEE_SHAPE")
    platform_bps = _integer(platform_fee.get("feeBps"), minimum=0, maximum=fee_bps)
    platform_amount = platform_fee.get("amount")
    if platform_amount is not None:
        platform_amount = _integer(platform_amount, minimum=0)

    legs, terminal = _route(payload.get("routePlan"), input_mint, output_mint, amount)
    if terminal > MAX_ATOMIC or output != terminal - terminal * fee_bps // 10_000:
        _reject("UNEXPLAINED_TERMINAL_OUTPUT")
    impact = _decimal(payload["priceImpact"]) if "priceImpact" in payload else None
    if "priceImpactPct" in payload:
        ratio_pct = _decimal(payload["priceImpactPct"]) * 100
        if impact is not None and abs(impact - ratio_pct) > Decimal("0.000000001"):
            _reject("INCONSISTENT_PRICE_IMPACT")
        if impact is None:
            impact = ratio_pct
    if impact is None or abs(impact) > 100:
        _reject("INVALID_PRICE_IMPACT")

    expiry = payload.get("expireAt")
    if "expireAt" in payload:
        try:
            expiry = datetime.fromisoformat(expiry)
        except (ValueError, TypeError):
            _reject("INVALID_QUOTE_EXPIRY")
        if expiry.utcoffset() is None:
            _reject("INVALID_QUOTE_EXPIRY")
    height = _integer(payload["lastValidBlockHeight"]) if "lastValidBlockHeight" in payload else None
    simulated = min(threshold, output * 9975 // 10_000)
    if not simulated:
        _reject("NONPOSITIVE_SIMULATED_OUTPUT")
    return CandidateQuote(
        legs, output, threshold, simulated, terminal, fee_bps, platform_bps, fee_mint, platform_amount,
        impact, _integer(payload.get("slippageBps"), minimum=0, maximum=10_000), observed_at, started_at,
        expiry, height,
    )
