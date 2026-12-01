"""Sanitized Metis examples and fail-closed offline receipt behavior."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from adaptive_budget import AttemptDenied, CandidateBudget
from adaptive_quote import CandidateQuoteRejected, validate_metis_candidate
from adaptive_quote_transport import fetch_candidate_quote
from config import SOL_MINT
from solders.pubkey import Pubkey


NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
BONK = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
MID = str(Pubkey.from_bytes(bytes([41]) * 32))
OTHER = str(Pubkey.from_bytes(bytes([42]) * 32))


def leg(index, source, target, amount, output, bps):
    return {"bps": bps, "percent": bps / 100, "swapInfo": {
        "ammKey": str(Pubkey.from_bytes(bytes([index]) * 32)),
        "inputMint": source, "outputMint": target, "inAmount": str(amount), "outAmount": str(output),
    }}


def payload(buy=True):
    if buy:
        source, sink, amount, out = SOL_MINT, BONK, 100_000_000, 333_479_297_708
        legs = [
            leg(1, source, sink, 66_865_564, 223_175_823_614, 6687),
            leg(2, source, MID, 15_652_823, 1_150_655, 1565),
            leg(3, MID, sink, 1_150_655, 52_256_119_238, 10_000),
            leg(4, source, OTHER, 17_481_613, 13_952_054, 1748),
            leg(5, OTHER, sink, 13_952_054, 58_381_167_966, 10_000),
        ]
    else:
        source, sink, amount, out = BONK, SOL_MINT, 333_479_297_708, 99_785_741
        legs = [
            leg(6, source, MID, amount, 7_349_000, 10_000),
            leg(7, MID, OTHER, 7_349_000, 7_342_899, 10_000),
            leg(8, OTHER, sink, 7_342_899, 99_885_626, 10_000),
        ]
    return {
        "router": "metis", "swapMode": "ExactIn", "inputMint": source, "outputMint": sink,
        "inAmount": str(amount), "outAmount": str(out), "otherAmountThreshold": str(out),
        "feeBps": 10, "feeMint": SOL_MINT, "platformFee": {"feeBps": 10},
        "priceImpact": -0.21923266086605678, "priceImpactPct": "-0.0021923266086605678",
        "slippageBps": 0, "routePlan": legs, "transaction": None,
    }


def validate(data, *, buy=True):
    fixture = payload(buy)
    return validate_metis_candidate(
        data, input_mint=fixture["inputMint"], output_mint=fixture["outputMint"],
        amount=int(fixture["inAmount"]), observed_at=NOW, started_at=5,
    )


@pytest.mark.parametrize("buy,terminal", [(True, 333_813_110_818), (False, 99_885_626)])
def test_sample_reconciliation_and_simulation(buy, terminal):
    receipt = validate(payload(buy), buy=buy)
    assert receipt.terminal_output == terminal
    assert receipt.quoted_output == terminal - terminal // 1000
    assert receipt.simulated_output == receipt.quoted_output * 9975 // 10_000
    assert receipt.fee_mint == SOL_MINT
    assert receipt.reported_platform_fee_amount is None


@pytest.mark.parametrize(("overrides", "reason"), [
    ({"router": "okx"}, "UNSUPPORTED_QUOTE_CONTRACT"),
    ({"swapMode": "ExactOut"}, "UNSUPPORTED_QUOTE_CONTRACT"),
    ({"transaction": ""}, "TRANSACTION_OR_ERROR_IN_QUOTE"),
    ({"inAmount": "1"}, "QUOTE_IDENTITY_OR_QUANTITY_MISMATCH"),
    ({"otherAmountThreshold": "333479297709"}, "INVALID_ATOMIC_OR_BPS"),
    ({"outAmount": "333479297709"}, "UNEXPLAINED_TERMINAL_OUTPUT"),
    ({"platformFee": {"feeBps": 11}}, "INVALID_ATOMIC_OR_BPS"),
    ({"priceImpactPct": "-0.2"}, "INCONSISTENT_PRICE_IMPACT"),
    ({"expireAt": "2026-12-01T00:00:00"}, "INVALID_QUOTE_EXPIRY"),
])
def test_rejects_unsupported_receipt(overrides, reason):
    with pytest.raises(CandidateQuoteRejected, match=reason):
        validate(payload() | overrides)


def test_route_rejects_bad_split_cycle_and_disconnected_legs():
    bad_split = payload()
    bad_split["routePlan"][0]["bps"] = 6688
    bad_split["routePlan"][0]["percent"] = 66.88
    with pytest.raises(CandidateQuoteRejected, match="ROUTE_ALLOCATION_NOT_CONSERVED"):
        validate(bad_split)

    cycle = payload()
    cycle["routePlan"][2]["swapInfo"]["outputMint"] = OTHER
    cycle["routePlan"][4]["swapInfo"]["outputMint"] = MID
    cycle["routePlan"][2]["swapInfo"]["inAmount"] = "58382318621"
    cycle["routePlan"][4]["swapInfo"]["inAmount"] = "52270071292"
    with pytest.raises(CandidateQuoteRejected, match="CYCLIC_ROUTE"):
        validate(cycle)

    disconnected = deepcopy(payload())
    isolated = str(Pubkey.from_bytes(bytes([43]) * 32))
    disconnected["routePlan"].append(leg(9, isolated, BONK, 10, 10, 10_000))
    with pytest.raises(CandidateQuoteRejected, match="DISCONNECTED_ROUTE"):
        validate(disconnected)


def test_monotonic_age_and_provider_expiry():
    receipt = validate(payload() | {"expireAt": (NOW + timedelta(seconds=3)).isoformat()})
    receipt.assert_current(NOW, 10)
    with pytest.raises(CandidateQuoteRejected, match="STALE_CANDIDATE_QUOTE"):
        receipt.assert_current(NOW, 10.01)
    with pytest.raises(CandidateQuoteRejected, match="EXPIRED_CANDIDATE_QUOTE"):
        receipt.assert_current(NOW + timedelta(seconds=3), 8)


def test_budget_reserve_limits_and_shutdown_horizon():
    elapsed = [0]
    budget = CandidateBudget(lambda: elapsed[0])
    with pytest.raises(AttemptDenied, match="INSUFFICIENT_PROTECTION_RESERVE"):
        budget.require_entry_reserve()
    elapsed[0] = 15
    budget.require_entry_reserve()
    with pytest.raises(AttemptDenied, match="REQUEST_OUT_OF_SCOPE"):
        budget.charge("helius")
    budget.charge("jupiter", protection=True)
    with pytest.raises(AttemptDenied, match="PROTECTION_CADENCE"):
        budget.charge("jupiter", protection=True)
    elapsed[0] = 900
    budget.charge("jupiter", protection=True)
    with pytest.raises(AttemptDenied, match="ENTRY_HALTED"):
        budget.require_entry_reserve()
    elapsed[0] = 960
    with pytest.raises(AttemptDenied, match="REQUEST_OUT_OF_SCOPE"):
        budget.charge("jupiter", protection=True)


def test_atomic_budget_charges_before_io():
    budget = CandidateBudget(lambda: 0)
    def charge(_):
        try:
            budget.charge("jupiter")
        except AttemptDenied:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(charge, range(32))) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [307, 429, 503])
async def test_transport_does_not_follow_retry_or_send_credentials(status):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "https://other.invalid", "Retry-After": "90"})

    budget = CandidateBudget(lambda: 0)
    arguments = {"input_mint": SOL_MINT, "output_mint": BONK, "amount": 100_000_000}
    with pytest.raises(CandidateQuoteRejected):
        await fetch_candidate_quote(httpx.MockTransport(handler), budget, lambda: NOW, **arguments)
    assert len(calls) == 1
    request = calls[0]
    assert request.method == "GET"
    assert request.url.host == "jupiter.invalid"
    assert set(request.url.params) == {"inputMint", "outputMint", "amount"}
    assert "x-api-key" not in request.headers
    if status == 429:
        with pytest.raises(AttemptDenied, match="PROVIDER_BACKOFF"):
            budget.charge("jupiter", protection=True)
        with pytest.raises(AttemptDenied, match="ENTRY_HALTED"):
            budget.require_entry_reserve()
