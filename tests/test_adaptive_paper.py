from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError

from adaptive_paper import (
    AdaptiveBuy, AdaptivePaperRuntime, AdaptiveRejected, AdaptiveSell,
    CandleEvidence, EntryApproval, PositionObservation, load_adaptive_profile,
)
from config import SOL_MINT
from db import utc_now
from executor_node import E4AValidationError, executor_node
from ohlcv_client import OhlcvFetchResult
from solders.pubkey import Pubkey
from state import FocusState, PendingOrder
import state_ledger


def address(index):
    return str(Pubkey.from_bytes(bytes([index]) * 32))


MINT = address(1)
POOL = address(2)
FEE = 0.001
BUY_ATOMS = 100_000_000
TOKENS = 1_000_000


def approval(mint=MINT, *, pool=POOL, version=1, at=None):
    at = at or utc_now()
    return EntryApproval(
        order_id=uuid4(), mint=mint, symbol="TEST", pool=pool, dex="raydium",
        evidence_version=version, amount_atomic=BUY_ATOMS,
        approved_at=at, price_observed_at=at, price_native=0.1, decimals=6,
    )


def buy(evidence):
    return AdaptiveBuy(order_id=evidence.order_id, mint=evidence.mint, evidence_version=evidence.evidence_version)


def sell(position, *, order_id=None):
    return AdaptiveSell(
        order_id=order_id or uuid4(), lifecycle_id=UUID(position["lifecycle_id"]),
        position_version=position["position_version"], amount_atomic=position["token_amount"],
        reason="PROTECTION",
    )


class MockProvider:
    def __init__(self):
        self.calls = []
        self.quote_overrides = {}
        self.audit = {}
        self.unavailable = False
        self.blocked = None
        self.pools = {}

    async def __call__(self, request):
        self.calls.append(request)
        path = request.url.path
        if request.url.host == "rpc.invalid":
            return httpx.Response(200, json={"result": 100, "jsonrpc": "2.0", "id": 1})
        if path == "/search":
            return httpx.Response(200, json=[{"id": request.url.params["query"], "audit": self.audit}])
        if path.endswith("/report/summary"):
            if self.unavailable:
                return httpx.Response(503)
            return httpx.Response(200, json={"rugged": False})
        if path == "/ultra/v1/shield":
            return httpx.Response(200, json={"warnings": {request.url.params["mints"]: []}})
        assert path == "/swap/v2/order"
        if self.blocked:
            started, release = self.blocked
            started.set()
            await release.wait()
        params = request.url.params
        is_buy = params["inputMint"] == SOL_MINT
        mint = params["outputMint"] if is_buy else params["inputMint"]
        out = TOKENS if is_buy else 120_000_000
        return httpx.Response(200, json={
            "inputMint": params["inputMint"], "outputMint": params["outputMint"],
            "inAmount": params["amount"], "outAmount": str(out), "otherAmountThreshold": str(out),
            "slippageBps": 100, "priceImpact": 0.1, "lastValidBlockHeight": 200, "router": "metis",
            "routePlan": [{"swapInfo": {
                "inputMint": params["inputMint"], "outputMint": params["outputMint"],
                "ammKey": self.pools.get(mint, POOL),
            }}],
            **self.quote_overrides,
        })


@pytest.fixture
def setup(tmp_path):
    runtimes = []

    def create(**overrides):
        index = len(runtimes)
        config = tmp_path / f"{index}.adaptive.json"
        db = tmp_path / f"exp-{index}" / "paper.adaptive.duckdb"
        config.write_text(json.dumps({
            "execution_mode": "paper", "tx_fee_sol": FEE, "daily_loss_fraction": 0.1,
            "approval_age_seconds": 60, "price_age_seconds": 30, "safety_age_seconds": 10,
            "quote_age_seconds": 10, "max_entry_drift_pct": 5, "max_negative_entry_drift_pct": 5,
            "max_worst_case_drift_pct": 5, "max_impact_pct": 1, "max_slippage_bps": 100,
            "min_block_headroom": 5, **overrides,
        }))
        return config, db

    def start(**overrides):
        config, db = create(**overrides)
        provider = MockProvider()
        runtime = AdaptivePaperRuntime(config, db, handler=provider)
        runtimes.append(runtime)
        return runtime, provider

    yield create, start
    for runtime in runtimes:
        runtime.close()


def test_invalid_and_explicit_profile_paths(setup, tmp_path, monkeypatch):
    create, start = setup
    for values in ({"execution_mode": "live"}, {"quote_age_seconds": float("inf")}, {"tx_fee_sol": True},
                   {"max_positions": 0}, {"max_exposure_sol": 0.09}, {"min_cash_sol": -1}):
        cfg, db = create(**values)
        with pytest.raises(ValidationError):
            AdaptivePaperRuntime(cfg, db, handler=MockProvider())
        assert not db.parent.exists()
    cfg, db = create()
    with pytest.raises(ValueError):
        load_adaptive_profile(cfg, tmp_path / "legacy.duckdb")
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("EXECUTION_MODE=live\nJUPITER_API_KEY=should-not-be-loaded\n")
    monkeypatch.setenv("JUPITER_API_KEY", "should-not-be-loaded")
    runtime, _ = start()
    assert runtime._config.EXECUTION_MODE == "paper"
    assert not runtime._config.JUPITER_API_KEY


@pytest.mark.asyncio
async def test_buy_sell_lifecycle_fees_and_order_replay(setup):
    runtime, provider = setup[1]()
    evidence = approval()
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    book = runtime.portfolio()
    assert book["sol_balance"] == pytest.approx(2.899)
    assert book["daily_pnl_sol"] == pytest.approx(-FEE)
    position, = book["chart_positions"]
    assert position["lifecycle_id"] == str(evidence.order_id)
    assert position["remaining_cost_basis_sol"] == 0.1
    assert position["entry_fee_sol"] == FEE
    close = sell(position)
    await runtime.execute(close)
    assert runtime.portfolio()["chart_positions"] == []
    assert runtime.portfolio()["sol_balance"] == pytest.approx(3.018)
    assert runtime.portfolio()["daily_pnl_sol"] == pytest.approx(0.018)
    closed, = runtime.closed_trades()
    assert closed["pnl_sol"] == pytest.approx(0.018)
    calls = len(provider.calls)
    for replay in (buy(evidence), close):
        with pytest.raises(AdaptiveRejected, match="ORDER_ALREADY_SETTLED"):
            await runtime.execute(replay)
    subsequent = approval(version=2)
    runtime.approve(subsequent)
    with pytest.raises(AdaptiveRejected, match="REENTRY_DISABLED"):
        await runtime.execute(buy(subsequent))
    assert len(provider.calls) == calls


@pytest.mark.asyncio
async def test_invalid_dispatch_approval_and_version_before_requests(setup):
    runtime, provider = setup[1]()
    legacy = PendingOrder(side="BUY", mint=MINT, symbol="TEST", amount_atomic=BUY_ATOMS,
                          reason="LEG_2_REENTRY", strategy="WHALE_SCALP",
                          target_state_after_fill=FocusState.IN_POSITION)
    with pytest.raises(TypeError):
        await runtime.execute(legacy)
    with pytest.raises(ValueError, match="typed offline executor"):
        await executor_node(
            {"pending_order": legacy.model_copy(update={"strategy": "ADAPTIVE_PAPER"}).model_dump()},
            config=runtime._config, db=runtime._db,
        )
    with pytest.raises(ValidationError):
        await runtime.execute(AdaptiveSell.model_construct(side="PARTIAL_SELL", order_id=uuid4()))
    for invalid in (approval(pool=MINT), approval(at=utc_now() - timedelta(minutes=2))):
        with pytest.raises((AdaptiveRejected, E4AValidationError)):
            runtime.approve(invalid)
    first = approval()
    runtime.approve(first)
    runtime.approve(approval(pool=address(3), version=2))
    with pytest.raises(AdaptiveRejected, match="STALE_APPROVAL"):
        await runtime.execute(buy(first))
    assert runtime.invalidate_approval(MINT, 3)
    assert not runtime.invalidate_approval(MINT, 2)
    with pytest.raises(AdaptiveRejected, match="VERSION_NOT_ADVANCED"):
        runtime.approve(approval(version=3))
    assert provider.calls == []


def test_candle_must_be_pinned_closed_and_fresh(setup):
    runtime, _ = setup[1]()
    evidence = approval()
    as_of = evidence.approved_at.timestamp()
    current_bar = int(as_of // 60 * 60)

    def candle(bar, pool=POOL):
        return CandleEvidence(pool, 60, bar, OhlcvFetchResult(
            candles=[{"timestamp": bar, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}],
            source="network_200", fetched_at=as_of, last_ok_at=as_of, last_status=200,
        ))

    for bad in (candle(current_bar), candle(current_bar - 60, address(3))):
        with pytest.raises(AdaptiveRejected, match="CANDLE"):
            runtime.approve(evidence, candle=bad)
    runtime.approve(evidence, candle=candle(current_bar - 60))


@pytest.mark.parametrize("overrides", [
    {"outAmount": "0"}, {"inAmount": "1"}, {"slippageBps": None}, {"slippageBps": 101},
    {"otherAmountThreshold": "1000001"}, {"priceImpact": 90}, {"router": "jupiterz"},
    {"lastValidBlockHeight": 101}, {"routePlan": []},
    {"routePlan": [{"swapInfo": {"inputMint": SOL_MINT, "outputMint": MINT, "ammKey": address(3)}}]},
    {"outAmount": "100000", "otherAmountThreshold": "100000"},
])
@pytest.mark.asyncio
async def test_invalid_buy_quotes_do_not_settle(setup, overrides):
    runtime, provider = setup[1]()
    provider.quote_overrides = overrides
    evidence = approval()
    runtime.approve(evidence)
    with pytest.raises((AdaptiveRejected, E4AValidationError)):
        await runtime.execute(buy(evidence))
    assert runtime.portfolio()["chart_positions"] == []
    assert runtime.portfolio()["sol_balance"] == 3
    assert runtime._db.get_recent_trades() == []


@pytest.mark.parametrize(("unsafe", "error"), [(False, "SAFETY_UNAVAILABLE"), (True, "SAFETY_FAILED")])
@pytest.mark.asyncio
async def test_safety_unsafe_and_unavailable(setup, unsafe, error):
    runtime, provider = setup[1]()
    evidence = approval()
    runtime.approve(evidence)
    if unsafe:
        provider.audit = {"isSus": True}
    else:
        provider.unavailable = True
    with pytest.raises(E4AValidationError, match=error):
        await runtime.execute(buy(evidence))
    assert runtime._db.is_on_cooldown(MINT) is unsafe
    assert runtime.portfolio()["sol_balance"] == 3


@pytest.mark.parametrize(("limits", "rejection"), [
    ({"max_positions": 1}, "LANE_CAPACITY"),
    ({"max_exposure_sol": 0.15}, "NOMINAL_EXPOSURE_LIMIT"),
    ({"starting_sol": 0.701}, "INSUFFICIENT_SOL"),
])
@pytest.mark.asyncio
async def test_reservations_include_concurrent_exposure_and_cancel_cleanup(setup, limits, rejection):
    runtime, provider = setup[1](**limits)
    first, second = approval(), approval(address(4))
    runtime.approve(first)
    runtime.approve(second)
    started, release = asyncio.Event(), asyncio.Event()
    provider.blocked = (started, release)
    task = asyncio.create_task(runtime.execute(buy(first)))
    await asyncio.wait_for(started.wait(), 1)
    with pytest.raises(AdaptiveRejected, match="DUPLICATE_MINT"):
        await runtime.execute(buy(first))
    with pytest.raises(AdaptiveRejected, match=rejection):
        await runtime.execute(buy(second))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    await runtime.execute(buy(second))
    assert len(runtime.portfolio()["chart_positions"]) == 1


@pytest.mark.asyncio
async def test_fee_loss_prevents_subsequent_buy(setup):
    runtime, _ = setup[1](daily_loss_fraction=0.0001)
    first, second = approval(), approval(address(4))
    runtime.approve(first)
    runtime.approve(second)
    await runtime.execute(buy(first))
    with pytest.raises(AdaptiveRejected, match="DAILY_MAX_LOSS"):
        await runtime.execute(buy(second))


@pytest.mark.asyncio
async def test_stale_patch_exit_race_and_retry(setup):
    runtime, provider = setup[1]()
    first, second = approval(), approval(address(4))
    for item in (first, second):
        runtime.approve(item)
        await runtime.execute(buy(item))
    position, other = runtime.portfolio()["chart_positions"]
    observation = PositionObservation(observed_at=utc_now(), mark_sol=0.11, liquidity_usd=20_000)
    assert runtime.observe(first.order_id, 1, observation)
    assert not runtime.observe(first.order_id, 1, observation)
    stale = sell(position)
    with pytest.raises(AdaptiveRejected, match="POSITION_IDENTITY"):
        await runtime.execute(stale)
    updated, = [p for p in runtime.portfolio()["chart_positions"] if p["mint"] == first.mint]
    request = sell(updated)
    provider.quote_overrides = {"outAmount": "0"}
    prior = runtime.portfolio()
    with pytest.raises(E4AValidationError):
        await runtime.execute(request)
    assert runtime.portfolio()["sol_balance"] == prior["sol_balance"]
    assert runtime.portfolio()["daily_pnl_sol"] == prior["daily_pnl_sol"]
    assert runtime.portfolio()["chart_positions"] == prior["chart_positions"]
    assert runtime._db._conn.execute("SELECT status FROM adaptive_exit_attempts").fetchall() == [
        ("RETRYABLE_FAILURE",)
    ]
    provider.quote_overrides.clear()
    started, release = asyncio.Event(), asyncio.Event()
    provider.blocked = (started, release)
    task = asyncio.create_task(runtime.execute(request))
    await asyncio.wait_for(started.wait(), 1)
    with pytest.raises(AdaptiveRejected, match="EXIT_ALREADY_IN_FLIGHT"):
        await runtime.execute(sell(updated))
    release.set()
    await task
    assert not runtime.observe(first.order_id, 2, observation)
    assert runtime.portfolio()["chart_positions"] == [other]


@pytest.mark.asyncio
async def test_failure_after_trade_insert_rolls_back_and_releases_reservation(setup, monkeypatch):
    runtime, _ = setup[1]()
    evidence = approval()
    runtime.approve(evidence)
    insert = state_ledger._insert_reconciled_trade_locked

    def fail_after_insert(conn, row):
        insert(conn, row)
        raise RuntimeError("Injected failure")

    with monkeypatch.context() as patch:
        patch.setattr(state_ledger, "_insert_reconciled_trade_locked", fail_after_insert)
        with pytest.raises(RuntimeError, match="Injected"):
            await runtime.execute(buy(evidence))
    assert runtime._db.get_recent_trades() == []
    assert runtime.portfolio()["chart_positions"] == []
    assert runtime.portfolio()["sol_balance"] == 3
    await runtime.execute(buy(evidence))
    assert len(runtime._db.get_recent_trades()) == 1


@pytest.mark.asyncio
async def test_restart_preserves_durable_fill_and_rejects_changed_profile(setup):
    create, start = setup
    cfg, db = create()
    provider = MockProvider()
    evidence = approval()
    with pytest.raises(ValueError):
        AdaptivePaperRuntime(cfg, db, handler=provider, resume=True)
    runtime = AdaptivePaperRuntime(cfg, db, handler=provider)
    try:
        runtime.approve(evidence)
        await runtime.execute(buy(evidence))
        with pytest.raises(BlockingIOError):
            AdaptivePaperRuntime(cfg, db, handler=provider, resume=True)
    finally:
        runtime.close()
    reopened = AdaptivePaperRuntime(cfg, db, handler=provider, resume=True)
    try:
        with pytest.raises(AdaptiveRejected, match="ORDER_ALREADY_SETTLED"):
            await reopened.execute(buy(evidence))
        position, = reopened.portfolio()["chart_positions"]
        await reopened.execute(sell(position))
        assert reopened.portfolio()["sol_balance"] == pytest.approx(3.018)
    finally:
        reopened.close()
    settings = json.loads(cfg.read_text())
    settings["tx_fee_sol"] = 0
    cfg.write_text(json.dumps(settings))
    with pytest.raises(ValueError, match="ownership or profile"):
        AdaptivePaperRuntime(cfg, db, handler=provider, resume=True)


def test_cli_adaptive_preflight_cannot_start_legacy_or_create_database(setup, monkeypatch, capsys):
    import sys
    import main

    def unexpected():
        pytest.fail("legacy service startup was selected")

    monkeypatch.setattr(main, "main", unexpected)
    cfg, db = setup[0]()
    for args, expected in (
        (["--adaptive-paper-config", str(cfg)], "both explicit paths"),
        (["--adaptive-paper-config", str(cfg), "--adaptive-paper-db", str(db)], "startup is disabled"),
    ):
        monkeypatch.setattr(sys, "argv", ["main.py", *args])
        with pytest.raises(SystemExit) as error:
            main._entrypoint()
        assert error.value.code == 2
        assert expected in capsys.readouterr().err
        assert not db.parent.exists()


@pytest.mark.parametrize("expiry", ["quote", "approval", "safety"])
@pytest.mark.asyncio
async def test_buy_rechecks_freshness_after_await(setup, monkeypatch, expiry):
    import adaptive_paper

    override, rejection = {
        "quote": ({"quote_age_seconds": 1}, "STALE_QUOTE"),
        "approval": ({"approval_age_seconds": 1}, "STALE_BUY_APPROVAL"),
        "safety": ({"safety_age_seconds": 1}, "STALE_EXECUTION_SAFETY"),
    }[expiry]
    runtime, provider = setup[1](**override)
    now = utc_now()
    monkeypatch.setattr(adaptive_paper, "utc_now", lambda: now)
    evidence = approval(at=now)
    runtime.approve(evidence)
    started, release = asyncio.Event(), asyncio.Event()
    provider.blocked = (started, release)
    task = asyncio.create_task(runtime.execute(buy(evidence)))
    await asyncio.wait_for(started.wait(), 1)
    now += timedelta(seconds=2)
    release.set()
    with pytest.raises((AdaptiveRejected, E4AValidationError), match=rejection):
        await task
    assert runtime.portfolio()["sol_balance"] == 3
    assert runtime.portfolio()["chart_positions"] == []


@pytest.mark.asyncio
async def test_cancelled_exit_releases_claim(setup):
    runtime, provider = setup[1]()
    evidence = approval()
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    position, = runtime.portfolio()["chart_positions"]
    request = sell(position)
    started, release = asyncio.Event(), asyncio.Event()
    provider.blocked = (started, release)
    task = asyncio.create_task(runtime.execute(request))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.portfolio()["chart_positions"] == [position]
    release.set()
    await runtime.execute(request)
    assert runtime.portfolio()["chart_positions"] == []


@pytest.mark.asyncio
async def test_revised_pool_rejects_inflight_approval_and_releases_reservation(setup):
    runtime, provider = setup[1]()
    first = approval()
    runtime.approve(first)
    started, release = asyncio.Event(), asyncio.Event()
    provider.blocked = (started, release)
    task = asyncio.create_task(runtime.execute(buy(first)))
    await asyncio.wait_for(started.wait(), 1)
    second = approval(pool=address(3), version=2)
    runtime.approve(second)
    release.set()
    with pytest.raises(AdaptiveRejected, match="APPROVAL_SUPERSEDED"):
        await task
    assert runtime.portfolio()["chart_positions"] == []
    provider.pools[MINT] = second.pool
    await runtime.execute(buy(second))
    position, = runtime.portfolio()["chart_positions"]
    assert position["pair_address"] == second.pool


@pytest.mark.asyncio
async def test_rechecks_reserved_cash_after_exit_fee_consumes_cash(setup):
    runtime, provider = setup[1](starting_sol=0.702, daily_loss_fraction=1)
    first, second = approval(), approval(address(4))
    runtime.approve(first)
    runtime.approve(second)
    await runtime.execute(buy(first))
    position, = runtime.portfolio()["chart_positions"]
    started, release = asyncio.Event(), asyncio.Event()
    provider.blocked = (started, release)
    task = asyncio.create_task(runtime.execute(buy(second)))
    await asyncio.wait_for(started.wait(), 1)
    provider.blocked = None
    provider.quote_overrides = {"outAmount": "1", "otherAmountThreshold": "1"}
    await runtime.execute(sell(position))
    provider.quote_overrides = {}
    release.set()
    with pytest.raises(AdaptiveRejected, match="PAPER_RESERVE_AT_SETTLEMENT"):
        await task
    assert runtime.portfolio()["chart_positions"] == []
    assert runtime.portfolio()["sol_balance"] == pytest.approx(0.600000001, abs=1e-10)


@pytest.mark.asyncio
async def test_candidate_profile_integration_disables_settlement(setup):
    _, start = setup
    runtime, provider = start(quote_policy="metis_candidate")
    provider.quote_overrides = {
        "swapMode": "ExactIn", "lastValidBlockHeight": 200, "slippageBps": 0,
        "feeBps": 0, "platformFee": {"feeBps": 0}, "feeMint": SOL_MINT,
        "routePlan": [{"bps": 10_000, "percent": 100, "swapInfo": {
            "ammKey": address(77), "inputMint": SOL_MINT, "outputMint": MINT,
            "inAmount": str(BUY_ATOMS), "outAmount": str(TOKENS),
        }}],
    }
    # MockProvider supplies a height for strict receipts. The candidate seam requires
    # quote-only evidence, so this injected provider removes that field for this check.
    async def no_taker_response(request):
        response = await provider(request)
        quote = response.json()
        del quote["lastValidBlockHeight"]
        return httpx.Response(200, json=quote)

    runtime._transport = httpx.MockTransport(no_taker_response)
    evidence = approval()
    runtime.approve(evidence)
    order = runtime._validate_approval(runtime._approvals[MINT], runtime._clock())
    receipt = await runtime.inspect_candidate_quote(order)
    assert receipt.quoted_output == TOKENS
    assert all(leg.amm != order.pair_address for leg in receipt.legs)
    with pytest.raises(AdaptiveRejected, match="CANDIDATE_SETTLEMENT_DISABLED"):
        await runtime.execute(buy(evidence))
    assert len(provider.calls) == 1
    assert runtime.portfolio()["sol_balance"] == 3.0
