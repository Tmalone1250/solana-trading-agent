"""Sanitized Metis examples and fail-closed offline receipt behavior."""

import asyncio
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import duckdb
import httpx
import pytest

from adaptive_budget import AttemptDenied, CandidateBudget
from adaptive_quote import CandidateQuoteRejected, validate_metis_candidate
from adaptive_quote_transport import (
    fetch_candidate_quote, fetch_pinned_market, fetch_token_v2_search, fetch_token_v2_trending,
)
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
    budget.require_entry_reserve()
    budget.charge("jupiter", protection=True)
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


@pytest.mark.asyncio
async def test_cancelled_quote_charge_persists_and_session_cannot_reset(tmp_path):
    path = str(tmp_path / "budget.duckdb")
    entered = asyncio.Event()

    async def handler(request):
        entered.set()
        await asyncio.Future()

    with duckdb.connect(path) as db:
        budget = CandidateBudget(lambda: 0, wall_clock=lambda: NOW, connection=db)
        task = asyncio.create_task(fetch_candidate_quote(
            httpx.MockTransport(handler), budget, lambda: NOW,
            input_mint=BONK, output_mint=SOL_MINT, amount=9, protection=True,
        ))
        try:
            await asyncio.wait_for(entered.wait(), 1)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    with duckdb.connect(path) as db:
        assert db.execute(
            "SELECT provider, protection FROM adaptive_candidate_budget_events"
        ).fetchall() == [("jupiter", True)]
        started, entry_end, shutdown_end = db.execute(
            "SELECT started_at, entry_ends_at, shutdown_ends_at FROM adaptive_candidate_session"
        ).fetchone()
        assert (started, entry_end, shutdown_end) == (
            NOW, NOW + timedelta(minutes=15), NOW + timedelta(minutes=16),
        )
        with pytest.raises(duckdb.CatalogException):
            CandidateBudget(lambda: 0, wall_clock=lambda: NOW, connection=db)


def test_journal_rejects_clock_rollback_and_wall_deadline():
    now = [NOW]
    with duckdb.connect() as db:
        budget = CandidateBudget(lambda: 0, wall_clock=lambda: now[0], connection=db)
        now[0] -= timedelta(seconds=1)
        with pytest.raises(AttemptDenied, match="UTC_CLOCK_ROLLBACK"):
            budget.charge("jupiter")
        now[0] = NOW + timedelta(minutes=16)
        with pytest.raises(AttemptDenied, match="REQUEST_OUT_OF_SCOPE"):
            budget.charge("jupiter", protection=True)
        assert db.execute(
            "SELECT count(*) FROM adaptive_candidate_budget_events WHERE protection IS NOT NULL"
        ).fetchone() == (0,)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{}, {"pairAddress": OTHER}, {"chainId": "ethereum"}])
async def test_pinned_market_requires_exact_pair(change):
    async def handler(request):
        assert request.method == "GET"
        assert str(request.url).rstrip("?") == f"https://dexscreener.invalid/latest/dex/pairs/solana/{MID}"
        return httpx.Response(200, json={"pairs": [{
            "chainId": "solana", "pairAddress": MID, "dexId": "raydium",
            "baseToken": {"address": BONK}, "quoteToken": {"address": SOL_MINT},
            "priceNative": "0.25", "liquidity": {"usd": 15000},
        } | change]})

    budget = CandidateBudget(lambda: 0)
    if change:
        with pytest.raises(CandidateQuoteRejected, match="PINNED_MARKET_UNAVAILABLE"):
            await fetch_pinned_market(httpx.MockTransport(handler), budget, lambda: NOW,
                                      pool=MID, mint=BONK, dex="raydium", protection=True)
    else:
        mark = await fetch_pinned_market(httpx.MockTransport(handler), budget, lambda: NOW,
                                         pool=MID, mint=BONK, dex="raydium", protection=True)
        assert mark.observed_at == NOW and mark.price_native == 0.25
    with pytest.raises(AttemptDenied, match="PROTECTION_CADENCE"):
        budget.charge("dexscreener", protection=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("body, code", [
    (b'{"nested": {"key": 1, "key": 2}}', "DUPLICATE_QUOTE_FIELD"),
    (b'{"key": NaN}', "INVALID_JSON_CONSTANT"),
    (b'{"key":', "CANDIDATE_TRANSPORT_UNAVAILABLE"),
])
async def test_malformed_responses_still_consume_attempt(body, code):
    handler = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    budget = CandidateBudget(lambda: 0)
    with pytest.raises(CandidateQuoteRejected, match=code):
        await fetch_candidate_quote(handler, budget, lambda: NOW,
                                    input_mint=SOL_MINT, output_mint=BONK, amount=9)
    for _ in range(3):
        budget.charge("jupiter")
    with pytest.raises(AttemptDenied, match="ROLLING_ATTEMPT_LIMIT"):
        budget.charge("jupiter")


@pytest.mark.asyncio
async def test_token_v2_missing_flag_remains_unknown_and_affirmative_flag_is_preserved():
    async def handler(request):
        assert request.url.host == "jupiter.invalid"
        if request.url.path == "/tokens/v2/search":
            assert dict(request.url.params) == {"query": BONK}
            return httpx.Response(200, json=[{"id": BONK}])
        assert request.url.path == "/tokens/v2/toptrending/5m" and not request.url.query
        return httpx.Response(200, json=[{"id": BONK, "audit": {"isSus": True}}])

    transport = httpx.MockTransport(handler)
    budget = CandidateBudget(lambda: 0)
    assert (await fetch_token_v2_search(transport, budget, lambda: NOW, mint=BONK)).is_sus is None
    [trending] = await fetch_token_v2_trending(transport, budget, lambda: NOW)
    assert trending.is_sus is True


@pytest.mark.asyncio
async def test_transport_denies_arbitrary_url_and_real_transport_before_charge():
    budget = CandidateBudget(lambda: 0)
    with pytest.raises(CandidateQuoteRejected, match="INVALID_TOKEN_REQUEST"):
        await fetch_token_v2_search(None, budget, lambda: NOW, mint="https://example.invalid")
    with pytest.raises(CandidateQuoteRejected, match="CANDIDATE_MOCK_TRANSPORT_REQUIRED"):
        await fetch_token_v2_search(None, budget, lambda: NOW, mint=BONK)
    for _ in range(4):
        budget.charge("jupiter")


def test_attempt_charge_survives_abrupt_mock_handler_exit(tmp_path):
    db_path = str(tmp_path / "crash.duckdb")
    script = """
import asyncio
from datetime import datetime, timezone
import json
import os
import sys

sys.path[:] = json.loads(sys.argv[1])
import duckdb
import httpx

from adaptive_budget import CandidateBudget
from adaptive_quote_transport import fetch_candidate_quote
from config import SOL_MINT

now = datetime(2026, 12, 1, tzinfo=timezone.utc)
db = duckdb.connect(sys.argv[2])
budget = CandidateBudget(lambda: 0, wall_clock=lambda: now, connection=db)
async def terminate(request):
    os._exit(73)

asyncio.run(fetch_candidate_quote(
    httpx.MockTransport(terminate), budget, lambda: now,
    input_mint=SOL_MINT, output_mint=sys.argv[3], amount=9,
))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, json.dumps(sys.path), db_path, BONK],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 73, result.stderr
    with duckdb.connect(db_path) as db:
        assert db.execute(
            "SELECT sequence, provider, protection FROM adaptive_candidate_budget_events"
        ).fetchall() == [(0, "jupiter", False)]
        assert db.execute("SELECT count(*) FROM adaptive_candidate_session").fetchone() == (1,)
        [session_id] = db.execute("SELECT session_id FROM adaptive_candidate_session").fetchone()
        budget = CandidateBudget(lambda: 12345, wall_clock=lambda: NOW, connection=db, resume=True)
        assert budget.session_id == session_id
        assert budget._counts["jupiter", False] == 1


def test_budget_recovery_does_not_age_attempts_during_downtime(tmp_path):
    path = str(tmp_path / "budget.duckdb")
    utc, ticks = [NOW], [10.]
    with duckdb.connect(path) as db:
        original = CandidateBudget(lambda: ticks[0], wall_clock=lambda: utc[0], connection=db)
        session_id = original.session_id
        for _ in range(4):
            original.charge("jupiter")
        original.charge("jupiter", protection=True)
        original.charge("dexscreener")
        original.backoff("dexscreener", 90)
    utc[0] += timedelta(minutes=10)
    ticks[0] = 12345.
    with duckdb.connect(path) as db:
        budget = CandidateBudget(lambda: ticks[0], wall_clock=lambda: utc[0], connection=db, resume=True)
        assert budget.session_id == session_id
        assert budget._counts["jupiter", False] == 4
        with pytest.raises(AttemptDenied, match="ENTRY_HALTED"):
            budget.require_entry_reserve()
        with pytest.raises(AttemptDenied, match="PROVIDER_BACKOFF"):
            budget.charge("dexscreener", protection=True)
        with pytest.raises(AttemptDenied, match="PROTECTION_CADENCE"):
            budget.charge("jupiter", protection=True)
        ticks[0] += 15
        utc[0] += timedelta(seconds=15)
        budget.charge("jupiter", protection=True)
        utc[0] += timedelta(seconds=30)
        with pytest.raises(AttemptDenied, match="UTC_CLOCK_DISCONTINUITY"):
            budget.phase()


def test_recovery_preserves_recent_rolling_window_and_original_cutoff(tmp_path):
    path = str(tmp_path / "budget.duckdb")
    utc, ticks = [NOW], [0.]
    with duckdb.connect(path) as db:
        budget = CandidateBudget(lambda: ticks[0], wall_clock=lambda: utc[0], connection=db)
        for _ in range(4):
            budget.charge("jupiter")
    utc[0] += timedelta(seconds=890)
    with duckdb.connect(path) as db:
        budget = CandidateBudget(lambda: ticks[0], wall_clock=lambda: utc[0], connection=db, resume=True)
        with pytest.raises(AttemptDenied, match="ROLLING_ATTEMPT_LIMIT"):
            budget.charge("jupiter")
        ticks[0] += 10
        utc[0] += timedelta(seconds=10)
        with pytest.raises(AttemptDenied, match="ENTRY_HALTED"):
            budget.require_entry_reserve()
        assert budget.phase() == "SHUTDOWN"
        ticks[0] += 60
        utc[0] += timedelta(seconds=60)
        assert budget.phase() == "ENDED"
        with pytest.raises(AttemptDenied, match="REQUEST_OUT_OF_SCOPE"):
            budget.charge("jupiter", protection=True)
    utc[0] -= timedelta(seconds=1)
    with duckdb.connect(path) as db:
        with pytest.raises(AttemptDenied, match="UTC_CLOCK_ROLLBACK"):
            CandidateBudget(lambda: 0, wall_clock=lambda: utc[0], connection=db, resume=True)


@pytest.mark.parametrize(("mutation", "error"), [
    ("DELETE FROM adaptive_candidate_budget_events", "INVALID_CANDIDATE_JOURNAL_HEAD"),
    ("UPDATE adaptive_candidate_budget_events SET sequence = 2", "INVALID_CANDIDATE_JOURNAL_TIME"),
    ("UPDATE adaptive_candidate_budget_events SET elapsed_seconds = 80", "INVALID_CANDIDATE_JOURNAL_TIME"),
    ("UPDATE adaptive_candidate_budget_events SET provider = 'helius'", "INVALID_CANDIDATE_JOURNAL_PROVIDER"),
    ("INSERT INTO adaptive_candidate_session SELECT uuid(), started_at, entry_ends_at, "
     "shutdown_ends_at FROM adaptive_candidate_session", "INVALID_CANDIDATE_SESSION"),
])
def test_budget_recovery_rejects_inconsistent_journal(mutation, error):
    with duckdb.connect() as db:
        budget = CandidateBudget(lambda: 0, wall_clock=lambda: NOW, connection=db)
        budget.charge("jupiter")
        db.execute(mutation)
        with pytest.raises(AttemptDenied, match=error):
            CandidateBudget(lambda: 0, wall_clock=lambda: NOW, connection=db, resume=True)


def test_shield_redirect_metadata_discards_query_and_rejects_unsafe_locations():
    from adaptive_quote_transport import shield_redirect_metadata

    assert shield_redirect_metadata("https://provider.invalid/swap/v2/shield?api_key=hidden#hidden") == (
        "https", "provider.invalid", "/swap/v2/shield",
    )
    for value in (
        "//provider.invalid/swap/v2/shield", "http://provider.invalid/swap/v2/shield",
        "https://user:password@provider.invalid/swap/v2/shield",
        "https://provider.invalid/%2fsecret", "https://provider.invalid:8080/swap/v2/shield",
    ):
        assert shield_redirect_metadata(value) is None
