from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError

from adaptive_candidate_protection import SyntheticCandidateProtection
from adaptive_candidate_settlement import SyntheticSafety
from adaptive_quote import CandidateQuoteRejected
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


@pytest.fixture
def candidate_fixture(setup):
    create, _ = setup
    cfg, db = create(quote_policy="metis_candidate", max_positions=1)
    now = [utc_now()]
    mono = [100.0]
    calls = []
    overrides = {}
    safety_overrides = {}

    def safety(mint):
        return SyntheticSafety(
            **({
                "provenance": "synthetic_fixture", "mint": mint,
                "shield_observed_at": now[0], "rugcheck_observed_at": now[0],
                "shield_severities": (), "rugcheck_severities": (),
            } | safety_overrides)
        )

    async def handler(request):
        calls.append(request)
        args = request.url.params
        source, sink, amount = args["inputMint"], args["outputMint"], int(args["amount"])
        assert request.url.host == "jupiter.invalid"
        assert request.method == "GET" and set(args) == {"inputMint", "outputMint", "amount"}

        def leg(amm, source, sink, qty, out, bps):
            return {"bps": bps, "percent": bps / 100, "swapInfo": {
                "ammKey": address(amm), "inputMint": source, "outputMint": sink,
                "inAmount": str(qty), "outAmount": str(out),
            }}

        if source == SOL_MINT:
            terminal = 1_001_001
            route = [
                leg(70, source, sink, 60_000_000, 600_601, 6000),
                leg(71, source, address(79), 40_000_000, 300, 4000),
                leg(72, address(79), sink, 300, 400_400, 10_000),
            ]
        else:
            terminal = 100_100_100
            route = [
                leg(73, source, address(79), amount, 410, 10_000),
                leg(74, address(79), address(80), 410, 420, 10_000),
                leg(75, address(80), sink, 420, terminal, 10_000),
            ]
        out = terminal - terminal // 1000
        return httpx.Response(200, json={
            "inputMint": source, "outputMint": sink, "inAmount": str(amount), "outAmount": str(out),
            "otherAmountThreshold": str(out), "slippageBps": 50, "priceImpact": 1.0,
            "priceImpactPct": "0.01", "router": "metis", "swapMode": "ExactIn", "transaction": None,
            "feeBps": 10, "platformFee": {"feeBps": 10}, "feeMint": SOL_MINT, "routePlan": route,
        } | overrides)

    runtime = AdaptivePaperRuntime(
        cfg, db, handler=handler, clock=lambda: now[0], monotonic_clock=lambda: mono[0],
        synthetic_safety=safety,
    )
    try:
        yield runtime, now, mono, calls, overrides, safety_overrides
    finally:
        runtime.close()


def candidate_evidence(runtime, order_id):
    [raw] = runtime._db._conn.execute(
        "SELECT quote FROM adaptive_fills WHERE order_id = ?", [str(order_id)]
    ).fetchone()
    return json.loads(raw)


@pytest.mark.asyncio
async def test_candidate_full_lifecycle_net_and_quote_provenance(candidate_fixture):
    runtime, now, _, calls, overrides, safety_overrides = candidate_fixture
    approved = approval(at=now[0])
    runtime.approve(approved)
    await runtime.execute(buy(approved))
    [position] = runtime.portfolio()["chart_positions"]
    assert position["token_amount"] == 997_500
    entry = candidate_evidence(runtime, approved.order_id)
    assert entry["version"] == approved.evidence_version
    assert entry["observation_pool"] == POOL
    assert all(leg["amm"] != POOL for leg in entry["route"])
    assert entry["terminal_output"] == 1_001_001
    assert entry["quoted_output"] == 1_000_000
    assert entry["actual_fee_denomination"] is None
    assert entry["safety"]["token_is_sus"] is None
    assert entry["extra_cost_sensitivity_lamports"] == {"10": 100_000, "50": 500_000}
    with pytest.raises(AdaptiveRejected, match="ORDER_ALREADY_SETTLED"):
        await runtime.execute(buy(approved))
    assert len(calls) == 1

    safety_overrides["token_is_sus"] = True
    overrides.update(priceImpact=-2, priceImpactPct="-0.02", slippageBps=51)
    exit_order = sell(position)
    await runtime.execute(exit_order)
    evidence = candidate_evidence(runtime, exit_order.order_id)
    assert evidence["lifecycle_id"] == str(approved.order_id)
    assert evidence["decimals"] == position["decimals"]
    assert evidence["input_atomic"] == 997_500
    assert evidence["safety"] is None
    assert evidence["simulated_output"] == 99_750_000
    assert evidence["extra_cost_sensitivity_lamports"] == {"10": 99_750, "50": 498_750}
    state = runtime.portfolio()
    assert state["chart_positions"] == []
    assert state["sol_balance"] == pytest.approx(2.99973, abs=1e-10)
    assert state["daily_pnl_sol"] == pytest.approx(-0.00027, abs=1e-10)
    [closed] = runtime.closed_trades()
    assert closed["pnl_sol"] == pytest.approx(-0.00027, abs=1e-10)
    assert closed["total_fees_sol"] == pytest.approx(0.00002)
    assert closed["fee_accounting_status"] == "PAPER_ASSUMED"
    with pytest.raises(AdaptiveRejected, match="ORDER_ALREADY_SETTLED"):
        await runtime.execute(exit_order)


@pytest.mark.asyncio
@pytest.mark.parametrize("tag", ["stale", "unsafe", "missing", "wrong_mint", "unsupported_severity"])
async def test_candidate_safety_blocks_and_releases_reservation(candidate_fixture, tag):
    runtime, now, _, calls, _, safety = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    expected = {
        "stale": "STALE_SYNTHETIC_SAFETY", "unsafe": "SYNTHETIC_SAFETY_UNSAFE",
        "missing": "SYNTHETIC_SAFETY_UNAVAILABLE", "wrong_mint": "SYNTHETIC_SAFETY_MINT_MISMATCH",
        "unsupported_severity": "SYNTHETIC_SAFETY_MALFORMED",
    }[tag]
    if tag == "stale":
        safety["shield_observed_at"] = now[0] - timedelta(seconds=61)
    elif tag == "unsafe":
        safety["rugcheck_severities"] = ("danger",)
    elif tag == "missing":
        runtime._synthetic_safety = None
    elif tag == "unsupported_severity":
        runtime._synthetic_safety = lambda mint: SyntheticSafety.model_construct(
            provenance="synthetic_fixture", mint=mint,
            shield_observed_at=now[0], rugcheck_observed_at=now[0],
            shield_severities=("unsupported",), rugcheck_severities=(),
        )
    else:
        safety["mint"] = address(62)
    with pytest.raises((AdaptiveRejected, CandidateQuoteRejected), match=expected):
        await runtime.execute(buy(evidence))
    assert calls == []
    assert not state_ledger.get_inflight_buy_reservations(runtime._db.db_path)
    assert runtime.portfolio()["sol_balance"] == 3.0


@pytest.mark.asyncio
@pytest.mark.parametrize(("overrides", "error"), [
    ({"slippageBps": 51}, "CANDIDATE_ENTRY_IMPACT_OR_SLIPPAGE"),
    ({"priceImpact": 1.01, "priceImpactPct": "0.0101"}, "CANDIDATE_ENTRY_IMPACT_OR_SLIPPAGE"),
    ({"otherAmountThreshold": "980000"}, "CANDIDATE_WORST_CASE_DRIFT"),
    ({"transaction": ""}, "TRANSACTION_OR_ERROR_IN_QUOTE"),
    ({"lastValidBlockHeight": 123}, "CANDIDATE_BLOCK_EXPIRY_UNVERIFIABLE"),
])
async def test_candidate_quote_rejection_is_atomic(candidate_fixture, overrides, error):
    runtime, now, _, _, quote, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    quote.update(overrides)
    with pytest.raises((AdaptiveRejected, CandidateQuoteRejected), match=error):
        await runtime.execute(buy(evidence))
    assert runtime._db._conn.execute("SELECT COUNT(*) FROM adaptive_fills").fetchone() == (0,)
    assert not state_ledger.get_inflight_buy_reservations(runtime._db.db_path)
    assert runtime.portfolio()["sol_balance"] == 3.0


@pytest.mark.asyncio
async def test_candidate_rechecks_monotonic_age_under_settlement_lock(candidate_fixture, monkeypatch):
    runtime, now, mono, _, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    original = runtime._settle

    def delayed(*args, **kwargs):
        mono[0] += 5.01
        return original(*args, **kwargs)

    monkeypatch.setattr(runtime, "_settle", delayed)
    with pytest.raises(CandidateQuoteRejected, match="STALE_CANDIDATE_QUOTE"):
        await runtime.execute(buy(evidence))
    assert runtime.portfolio()["sol_balance"] == 3.0
    assert not state_ledger.get_inflight_buy_reservations(runtime._db.db_path)


@pytest.mark.asyncio
async def test_candidate_rollback_after_trade_insert(candidate_fixture, monkeypatch):
    runtime, now, _, _, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    original = state_ledger._insert_reconciled_trade_locked

    def fail_after_insert(conn, row):
        original(conn, row)
        raise RuntimeError("injected candidate ledger failure")

    with monkeypatch.context() as patch:
        patch.setattr(state_ledger, "_insert_reconciled_trade_locked", fail_after_insert)
        with pytest.raises(RuntimeError, match="candidate ledger failure"):
            await runtime.execute(buy(evidence))
    assert runtime._db.get_recent_trades() == []
    assert runtime._db._conn.execute("SELECT COUNT(*) FROM adaptive_fills").fetchone() == (0,)
    assert runtime.portfolio()["sol_balance"] == 3.0
    assert not state_ledger.get_inflight_buy_reservations(runtime._db.db_path)
    await runtime.execute(buy(evidence))
    assert runtime.portfolio()["sol_balance"] == pytest.approx(2.89999)


@pytest.mark.asyncio
async def test_candidate_sell_cas_blocks_stale_version_and_concurrent_exit(candidate_fixture):
    runtime, now, mono, _, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    [position] = runtime.portfolio()["chart_positions"]
    started, release = asyncio.Event(), asyncio.Event()
    original = runtime._transport

    async def delayed(request):
        started.set()
        await release.wait()
        return await original.handle_async_request(request)

    runtime._transport = httpx.MockTransport(delayed)
    first = asyncio.create_task(runtime.execute(sell(position)))
    await asyncio.wait_for(started.wait(), 1)
    try:
        with pytest.raises(AdaptiveRejected, match="EXIT_ALREADY_IN_FLIGHT"):
            await runtime.execute(sell(position))
        assert not runtime.observe(
            evidence.order_id, 1, PositionObservation(observed_at=now[0], mark_sol=0.1, liquidity_usd=15_000.0),
        )
        # Inject a competing version directly to exercise the defensive locked CAS.
        with runtime._db._lock:
            runtime._db.update_lane_positions_only(
                lane="chart", positions=[position | {"position_version": 2}],
            )
    finally:
        release.set()
    with pytest.raises(AdaptiveRejected, match="POSITION_CHANGED_BEFORE_SETTLEMENT"):
        await first
    [updated] = runtime.portfolio()["chart_positions"]
    assert updated["position_version"] == 2
    with pytest.raises(AdaptiveRejected, match="POSITION_IDENTITY_VERSION_OR_QUANTITY_CHANGED"):
        await runtime.execute(sell(position))
    with pytest.raises(AdaptiveRejected, match="PROTECTION_CADENCE"):
        await runtime.execute(sell(updated))
    mono[0] += 15
    await runtime.execute(sell(updated))
    assert len(runtime.closed_trades()) == 1


@pytest.mark.asyncio
async def test_candidate_session_loss_stops_new_entries(candidate_fixture):
    runtime, now, _, calls, overrides, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    [position] = runtime.portfolio()["chart_positions"]
    overrides["otherAmountThreshold"] = "60000000"
    await runtime.execute(sell(position))
    second = approval(address(99), at=now[0])
    runtime.approve(second)
    with pytest.raises(AdaptiveRejected, match="CANDIDATE_SESSION_LOSS_HIT"):
        await runtime.execute(buy(second))
    assert len(calls) == 2
    assert runtime.portfolio()["daily_pnl_sol"] == pytest.approx(-0.04002)


@pytest.mark.asyncio
async def test_candidate_approval_mark_age_is_capped_at_15_seconds(candidate_fixture):
    runtime, now, _, calls, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    now[0] += timedelta(seconds=16)
    with pytest.raises(AdaptiveRejected, match="CANDIDATE_APPROVAL_OR_MARK_STALE"):
        await runtime.execute(buy(evidence))
    assert calls == []


@pytest.mark.asyncio
async def test_candidate_rechecks_provider_utc_expiry_under_lock(candidate_fixture, monkeypatch):
    runtime, now, _, _, overrides, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    overrides["expireAt"] = (now[0] + timedelta(seconds=1)).isoformat()
    original = runtime._settle

    def delayed(*args, **kwargs):
        now[0] += timedelta(seconds=1)
        return original(*args, **kwargs)

    monkeypatch.setattr(runtime, "_settle", delayed)
    with pytest.raises(CandidateQuoteRejected, match="EXPIRED_CANDIDATE_QUOTE"):
        await runtime.execute(buy(evidence))
    assert runtime._db.get_recent_trades() == []
    assert not state_ledger.get_inflight_buy_reservations(runtime._db.db_path)


@pytest.mark.asyncio
async def test_candidate_exit_uses_reserved_capacity_under_ordinary_exhaustion(candidate_fixture):
    runtime, now, _, calls, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    [position] = runtime.portfolio()["chart_positions"]
    exit_request = sell(position)
    preview = runtime._exit_order(exit_request, position)
    for _ in range(3):
        await runtime.inspect_candidate_quote(preview)
    with pytest.raises(AdaptiveRejected, match="ROLLING_ATTEMPT_LIMIT"):
        await runtime.inspect_candidate_quote(preview)
    await runtime.execute(exit_request)
    assert len(calls) == 5 and len(runtime.closed_trades()) == 1
    assert runtime._db._conn.execute(
        "SELECT protection FROM adaptive_candidate_budget_events ORDER BY sequence"
    ).fetchall() == [(False,), (False,), (False,), (False,), (True,)]


def protection_fixture(candidate_fixture):
    runtime, now, mono, calls, _, _ = candidate_fixture
    base_transport = runtime._transport
    market = {"price": "0.1", "status": 200, "attempts": 0}
    sell_result = {"status": 200, "advance": 0}

    async def handler(request):
        if request.url.host == "dexscreener.invalid":
            market["attempts"] += 1
            assert request.url.path == f"/latest/dex/pairs/solana/{POOL}"
            return httpx.Response(market["status"], json={"pairs": [{
                "chainId": "solana", "pairAddress": POOL, "dexId": "raydium",
                "baseToken": {"address": MINT}, "quoteToken": {"address": SOL_MINT},
                "priceNative": market["price"], "liquidity": {"usd": 15000},
            }]})
        if request.url.params["outputMint"] == SOL_MINT:
            mono[0] += sell_result["advance"]
            now[0] += timedelta(seconds=sell_result["advance"])
            if sell_result["status"] != 200:
                calls.append(request)
                return httpx.Response(sell_result["status"])
        return await base_transport.handle_async_request(request)

    runtime._transport = httpx.MockTransport(handler)
    return SyntheticCandidateProtection(runtime, hard_loss_fraction=0.1), market, sell_result


def advance(now, mono, seconds):
    now[0] += timedelta(seconds=seconds)
    mono[0] += seconds


@pytest.mark.asyncio
async def test_synthetic_protection_runs_during_stalled_entry_work(candidate_fixture):
    runtime, now, _, calls, _, _ = candidate_fixture
    runner, market, _ = protection_fixture(candidate_fixture)
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    market["price"] = "0.03"
    stalled = asyncio.Event()
    entry_work = asyncio.create_task(stalled.wait())
    protection = asyncio.create_task(runner.run())
    try:
        for _ in range(10):
            if runner.status == "EXIT_SETTLED":
                break
            await asyncio.sleep(0)
        assert runner.status == "EXIT_SETTLED"
        assert not entry_work.done()
        assert market["attempts"] == 1 and len(calls) == 2
        assert runtime.portfolio()["chart_positions"] == []
        assert len(runtime.closed_trades()) == 1
        assert runtime._pending_candidate_exit() is None
        assert runtime._db._conn.execute(
            "SELECT provider, protection FROM adaptive_candidate_budget_events ORDER BY sequence"
        ).fetchall() == [("jupiter", False), ("dexscreener", True), ("jupiter", True)]
    finally:
        protection.cancel()
        entry_work.cancel()
        await asyncio.gather(protection, entry_work, return_exceptions=True)


@pytest.mark.asyncio
async def test_synthetic_market_cadence_and_degraded_state(candidate_fixture):
    runtime, now, mono, _, _, _ = candidate_fixture
    runner, market, _ = protection_fixture(candidate_fixture)
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    await runner.tick()
    assert runner.status == "MONITORING"
    advance(now, mono, 5)
    await runner.tick()
    assert market["attempts"] == 1 and runner.status == "MONITORING"
    market["status"] = 503
    advance(now, mono, 5)
    await runner.tick()
    assert market["attempts"] == 2 and runner.status == "MARK_UNAVAILABLE"
    with pytest.raises(AdaptiveRejected, match="CANDIDATE_PROTECTION_DEGRADED"):
        runtime._require_candidate_entry_reserve()


@pytest.mark.asyncio
async def test_synthetic_mark_wall_age_stops_entry(candidate_fixture):
    runtime, now, _, _, _, _ = candidate_fixture
    runner, market, _ = protection_fixture(candidate_fixture)
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    await runner.tick()
    assert runner.status == "MONITORING"
    now[0] += timedelta(seconds=15)
    await runner.tick()
    assert market["attempts"] == 1 and runner.status == "MARK_UNAVAILABLE"


@pytest.mark.asyncio
async def test_synthetic_pending_exit_prioritizes_retry_and_rebinds_version(candidate_fixture):
    runtime, now, mono, calls, _, _ = candidate_fixture
    runner, market, sell_result = protection_fixture(candidate_fixture)
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    market["price"] = "0.03"
    sell_result["status"] = 503
    await runner.tick()
    pending = runtime._pending_candidate_exit()
    assert pending[2:] == (1, 997_500, "HARD_STOP") and runner.status == "EXIT_UNAVAILABLE"
    position, = runtime.portfolio()["chart_positions"]
    preview = runtime._exit_order(sell(position), position)
    with pytest.raises(AdaptiveRejected, match="EXIT_ALREADY_IN_FLIGHT"):
        await runtime.inspect_candidate_quote(preview)
    assert runtime.observe(
        evidence.order_id, 1, PositionObservation(observed_at=now[0], mark_sol=0.15, liquidity_usd=15000.0),
    )
    advance(now, mono, 5)
    await runner.tick()
    assert len(calls) == 2 and market["attempts"] == 1
    assert runtime._pending_candidate_exit()[1:3] == (pending[1], 2)

    advance(now, mono, 10)
    sell_result["status"] = 200
    await runner.tick()
    assert len(calls) == 3 and runner.status == "EXIT_SETTLED"
    assert candidate_evidence(runtime, pending[1])["version"] == 2
    assert runtime._pending_candidate_exit() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True])
async def test_synthetic_shutdown_settles_only_inside_horizon(candidate_fixture, late):
    runtime, now, mono, _, _, _ = candidate_fixture
    runner, market, sell_result = protection_fixture(candidate_fixture)
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    advance(now, mono, 959 if late else 900)
    sell_result["advance"] = int(late)
    assert await runner.tick()
    assert market["attempts"] == 0
    if late:
        assert runtime._pending_candidate_exit()[-1] == "SESSION_SHUTDOWN"
        assert not await runner.tick()
        assert runner.status == "UNRESOLVED_AT_SHUTDOWN"
        assert len(runtime.portfolio()["chart_positions"]) == 1
        assert runtime.closed_trades() == []
    else:
        assert runner.status == "EXIT_SETTLED"
        assert len(runtime.closed_trades()) == 1


def reopen_candidate(runtime, now, mono, *, opted_in=True):
    from pathlib import Path

    db = Path(runtime._db.db_path)
    config = db.parent.parent / "0.adaptive.json"
    return AdaptivePaperRuntime(
        config, db, handler=runtime._transport.handle_async_request,
        resume=True, synthetic_resume=opted_in,
        clock=lambda: now[0], monotonic_clock=lambda: mono[0],
    )


@pytest.mark.asyncio
async def test_synthetic_resume_recovers_pending_exit_after_ordinary_exhaustion(candidate_fixture):
    runtime, now, mono, calls, _, _ = candidate_fixture
    runner, market, sell_result = protection_fixture(candidate_fixture)
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    position, = runtime.portfolio()["chart_positions"]
    preview = runtime._exit_order(sell(position), position)
    for _ in range(3):
        await runtime.inspect_candidate_quote(preview)
    market["price"] = "0.03"
    sell_result["status"] = 503
    await runner.tick()
    pending = runtime._pending_candidate_exit()
    session_id = runtime._candidate_budget.session_id
    with pytest.raises(BlockingIOError):
        reopen_candidate(runtime, now, mono)
    runtime.close()
    with pytest.raises(AdaptiveRejected, match="CANDIDATE_RESUME_DISABLED"):
        reopen_candidate(runtime, now, mono, opted_in=False)
    now[0] += timedelta(seconds=20)
    mono[0] = 12000
    reopened = reopen_candidate(runtime, now, mono)
    try:
        assert reopened._candidate_budget.session_id == session_id
        assert reopened._candidate_budget._counts["jupiter", False] == 4
        assert reopened._pending_candidate_exit() == pending
        with pytest.raises(AdaptiveRejected, match="EXIT_ALREADY_IN_FLIGHT"):
            await reopened.inspect_candidate_quote(preview)
        with pytest.raises(AdaptiveRejected, match="INVALID_CANDIDATE_PROTECTION_CONFIG"):
            SyntheticCandidateProtection(reopened, hard_loss_fraction=0.2)
        restored = SyntheticCandidateProtection(reopened)
        assert restored._hard_loss == runner._hard_loss
        sell_result["status"] = 200
        await restored.tick()
        assert len(calls) == 5 and restored.status == "EXIT_UNAVAILABLE"
        advance(now, mono, 15)
        await restored.tick()
        assert len(calls) == 6 and restored.status == "EXIT_SETTLED"
        assert candidate_evidence(reopened, pending[1])["lifecycle_id"] == str(evidence.order_id)
        assert len(reopened.closed_trades()) == 1 and market["attempts"] == 1
    finally:
        reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("corrupt", [False, True])
async def test_resume_reconciles_only_matching_committed_sell(candidate_fixture, corrupt):
    runtime, now, mono, _, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    pending = runtime._protection_request(evidence.order_id, "HARD_STOP")
    await runtime.execute(pending)
    assert runtime._pending_candidate_exit() is not None
    if corrupt:
        runtime._db._conn.execute("UPDATE adaptive_candidate_exits SET quantity = quantity + 1")
    runtime.close()
    if corrupt:
        with pytest.raises(AdaptiveRejected, match="INVALID_CANDIDATE_RECOVERY_INTENT"):
            reopen_candidate(runtime, now, mono)
        return
    reopened = reopen_candidate(runtime, now, mono)
    try:
        assert reopened._pending_candidate_exit() is None
        assert len(reopened.closed_trades()) == 1
        with pytest.raises(AdaptiveRejected, match="ORDER_ALREADY_SETTLED"):
            await reopened.execute(pending)
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_resume_after_cutoff_preserves_unresolved_exposure(candidate_fixture):
    runtime, now, mono, calls, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    pending = runtime._protection_request(evidence.order_id, "HARD_STOP")
    runtime.close()
    now[0] += timedelta(seconds=960)
    reopened = reopen_candidate(runtime, now, mono)
    try:
        restored = SyntheticCandidateProtection(reopened)
        assert not await restored.tick()
        assert restored.status == "UNRESOLVED_AT_SHUTDOWN"
        assert reopened._pending_candidate_exit()[1] == pending.order_id
        assert len(reopened.portfolio()["chart_positions"]) == 1 and len(calls) == 1
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_recovered_session_rejects_entry_and_can_exit_during_shutdown(candidate_fixture):
    runtime, now, mono, calls, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    runtime.close()
    now[0] += timedelta(seconds=890)
    reopened = reopen_candidate(runtime, now, mono)
    try:
        fresh = approval(address(99), at=now[0])
        reopened.approve(fresh)
        with pytest.raises(AdaptiveRejected, match="CANDIDATE_RECOVERY_EXIT_ONLY"):
            await reopened.execute(buy(fresh))
        assert len(calls) == 1
        restored = SyntheticCandidateProtection(reopened)
        assert await restored.tick()
        assert restored.status == "PROTECTION_CONFIG_UNAVAILABLE"
        advance(now, mono, 10)
        assert await restored.tick()
        assert restored.status == "EXIT_SETTLED"
        assert len(calls) == 2 and len(reopened.closed_trades()) == 1
    finally:
        reopened.close()


@pytest.fixture
def autonomous_fixture(candidate_fixture):
    from adaptive_candidate_runner import SyntheticCandidateRunner, SyntheticShield
    from adaptive_runner import RunnerPolicy

    runtime, now, mono, _, _, _ = candidate_fixture
    runtime._synthetic_safety = None
    quotes = runtime._transport
    market = {"price": "0.1", "market_mint": MINT, "decimals": 6, "risk": [],
              "shield": (), "old_shield": False, "delay": 0, "answer": "ENTER",
              "decision_status": 200, "sus": None, "wrong_key": False, "probability": 0.25}
    seen = []

    def shield(mint):
        if market["shield"] is None:
            return None
        return SyntheticShield(
            provenance="synthetic_fixture", mint=mint, severities=market["shield"],
            observed_at=now[0] - timedelta(seconds=61 if market["old_shield"] else 0),
        )

    async def handler(request):
        seen.append((request.url.host, request.url.path))
        assert "authorization" not in request.headers and "x-api-key" not in request.headers
        host = request.url.host
        if host == "gecko.invalid":
            assert request.method == "GET" and dict(request.url.params) == {"include": "base_token"}
            return httpx.Response(200, json={"data": [{
                "id": f"solana_{POOL}", "attributes": {"address": POOL}, "relationships": {
                    "base_token": {"data": {"id": f"solana_{MINT}"}},
                    "quote_token": {"data": {"id": f"solana_{SOL_MINT}"}},
                    "dex": {"data": {"id": "raydium"}},
                },
            }], "included": [{"id": f"solana_{MINT}", "type": "token", "attributes": {"address": MINT}}]})
        if request.url.path == "/tokens/v2/search":
            assert request.method == "GET" and dict(request.url.params) == {"query": MINT}
            audit = {} if market["sus"] is None else {"isSus": market["sus"]}
            return httpx.Response(200, json=[{
                "id": MINT, "decimals": market["decimals"], "symbol": "TEST", "audit": audit,
            }])
        if host == "dexscreener.invalid":
            assert request.method == "GET" and request.url.path.endswith(POOL)
            return httpx.Response(200, json={"pairs": [{
                "chainId": "solana", "pairAddress": POOL, "dexId": "raydium",
                "baseToken": {"address": market["market_mint"]}, "quoteToken": {"address": SOL_MINT},
                "priceNative": market["price"], "liquidity": {"usd": 15000},
                "txns": {"m5": {"buys": 12, "sells": 3}}, "priceChange": {"m5": 2.5},
            }]})
        if host == "rugcheck.invalid":
            assert request.method == "GET" and request.url.path == f"/v1/tokens/{MINT}/report/summary"
            return httpx.Response(200, json={"mint": MINT, "risks": market["risk"]})
        if host == "gemini.invalid":
            assert request.method == "POST" and request.url.path == "/v1beta/decisions"
            body = json.loads(request.content)
            assert set(body) == {"model", "input", "questions"} and body["model"] == "gemini-decision-1"
            [key] = body["questions"]
            choices = body["questions"][key]["criteria"]
            evidence = json.loads(body["input"])
            assert evidence["mint"] == MINT and evidence["pool"] == POOL
            assert evidence["buy_count"] == 12 and evidence["return_5m_pct"] == 2.5
            assert evidence["candle_history"] is None and evidence["social_narrative"] is None
            advance(now, mono, market["delay"])
            if market["decision_status"] != 200:
                return httpx.Response(market["decision_status"], headers={"Retry-After": "60"})
            answer_key = "other_entry" if market["wrong_key"] else key
            return httpx.Response(200, json={"answers": {answer_key: {
                "type": "choice", "choice": market["answer"], "confidence": 0.1,
                "probabilities": {choice: market["probability"] for choice in choices},
            }}})
        return await quotes.handle_async_request(request)

    runtime._transport = httpx.MockTransport(handler)
    policy = RunnerPolicy(
        capacity=4, residence_seconds=180, discovery_batch=4, source_batch=4, queue_size=4,
        ai_workers=1, monitor_workers=1, preview_workers=1, history_size=20,
        request_window=60., discovery_requests=5, monitor_requests=5, preview_requests=5,
        entry_requests=5, exit_requests=5, model_requests=5, request_timeout=3., model_timeout=3.,
        discovery_interval=60., monitor_interval=5., retry_interval=5., max_retry_interval=60.,
        evidence_age=15., min_liquidity_usd=1000., material_change_fraction=0.1,
        hard_loss_fraction=0.1, tightened_loss_fraction=0.05, liquidity_drop_fraction=0.5,
        sell_pressure_fraction=0.8, min_flow_count=10, adverse_confirmations=2,
    )
    return SyntheticCandidateRunner(runtime, policy=policy, shield_fixture=shield), market, seen


@pytest.mark.asyncio
async def test_autonomous_candidate_discovery_through_protected_sell(autonomous_fixture, candidate_fixture):
    runner, market, seen = autonomous_fixture
    runtime, now, mono, _, _, _ = candidate_fixture
    await runner.entry_once()
    assert [(event.status, event.mint) for event in runner.events] == [(status, MINT) for status in ("DISCOVERED", "ENTER", "APPROVED", "BUY_SETTLED")]
    [position] = runtime.portfolio()["chart_positions"]
    assert position["entry_sol"] == 0.1 and position["pair_address"] == POOL
    await runner.protection.tick()
    assert runner.protection.status == "MONITORING"
    market["price"] = "0.03"
    advance(now, mono, 10)
    await runner.protection.tick()
    assert runner.protection.status == "EXIT_SETTLED"
    assert runtime.portfolio()["sol_balance"] == pytest.approx(2.99973)
    [closed] = runtime.closed_trades()
    assert closed["pnl_sol"] == pytest.approx(-0.00027)
    assert len(seen) == 9
    assert runtime._db._conn.execute(
        "SELECT provider, protection FROM adaptive_candidate_budget_events ORDER BY sequence"
    ).fetchall() == [
        ("gecko", False), ("jupiter", False), ("dexscreener", False), ("rugcheck", False),
        ("gemini", False), ("jupiter", False), ("dexscreener", True), ("dexscreener", True), ("jupiter", True),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [
    {"market_mint": address(91)}, {"price": "NaN"}, {"decimals": True}, {"decimals": None},
    {"shield": None}, {"old_shield": True}, {"shield": ("danger",)}, {"sus": True},
    {"risk": [{"name": "unknown severity"}]}, {"risk": [{"level": "critical"}]},
    {"answer": "ISSUE_ORDER"}, {"answer": "WATCH"}, {"answer": "PASS"},
    {"answer": "INSUFFICIENT_EVIDENCE"}, {"delay": 16}, {"decision_status": 429},
    {"wrong_key": True}, {"probability": 0.4}, {"probability": "0.25"},
])
async def test_autonomous_candidate_rejects_missing_unsafe_stale_or_non_enter(
    autonomous_fixture, candidate_fixture, override,
):
    runner, market, seen = autonomous_fixture
    runtime = candidate_fixture[0]
    market.update(override)
    await runner.entry_once()
    assert runtime.portfolio()["chart_positions"] == []
    assert not any(path == "/swap/v2/order" for _, path in seen)
    if override.get("decision_status") == 429:
        assert runtime._candidate_budget._halt_entries


@pytest.mark.asyncio
async def test_candidate_runner_owns_independent_protection_task(autonomous_fixture, candidate_fixture):
    runner, market, _ = autonomous_fixture
    runtime, now, mono, _, _, _ = candidate_fixture
    original = runtime._transport
    bought, exiting = asyncio.Event(), asyncio.Event()

    async def observe_attempt(request):
        response = await original.handle_async_request(request)
        if request.url.path == "/swap/v2/order":
            if request.url.params["inputMint"] == SOL_MINT:
                bought.set()
            else:
                exiting.set()
        return response

    runtime._transport = httpx.MockTransport(observe_attempt)
    job = asyncio.create_task(runner.run())
    try:
        await asyncio.wait_for(bought.wait(), 2)
        market["price"] = "0.03"
        advance(now, mono, 10)
        await asyncio.wait_for(exiting.wait(), 7)
        assert runner.protection.status == "EXIT_SETTLED"
        assert len(runtime.closed_trades()) == 1
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)


@pytest.mark.asyncio
async def test_candidate_dashboard_telemetry_follows_autonomous_lifecycle(autonomous_fixture, candidate_fixture):
    from adaptive_candidate_session import SyntheticCandidateSession
    from adaptive_telemetry import PATH, create_adaptive_telemetry_app

    runner, market, _ = autonomous_fixture
    runtime, now, mono, _, _, _ = candidate_fixture
    session = SyntheticCandidateSession(runtime, runner)
    transport = httpx.ASGITransport(app=create_adaptive_telemetry_app(session))
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
        async def get_view():
            response = await client.get(PATH)
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
            return response.json()

        before = await get_view()
        assert before["data_mode"] == "mock"
        assert before["cash_sol"] == 3 and before["open_count"] == 0
        candidate = before["candidate_session"]
        assert candidate["provenance"] == "synthetic_fixture"
        assert candidate["real_provider_status"] == "UNQUALIFIED"
        assert candidate["actual_costs_sol"] is None
        assert candidate["configured_positions"] == runtime.profile.max_positions
        assert before["max_positions"] == 1 and candidate["budget"]["phase"] == "ENTRY"

        await runner.entry_once()
        await runner.protection.tick()
        during = await get_view()
        [position] = during["positions"]
        assert position["mark_status"] == "current" and position["quote_status"] == "unavailable"
        assert during["portfolio_net_exit_value_sol"] is None and during["net_unrealized_sol"] is None
        candidate = during["candidate_session"]
        assert candidate["latest_settlement"]["side"] == "BUY"
        assert candidate["latest_settlement"]["simulated_output"] == 997_500
        assert [event["status"] for event in candidate["events"]] == [
            "DISCOVERED", "ENTER", "APPROVED", "BUY_SETTLED",
        ]
        assert candidate["events"][-1]["pool"] == POOL and candidate["events"][-1]["evidence_status"] == "current"

        market["price"] = "0.03"
        advance(now, mono, 15)
        stale = await get_view()
        assert stale["positions"][0]["mark_status"] == "stale" and stale["positions"][0]["mark_sol"] is None

        original = runtime._transport
        requested, release = asyncio.Event(), asyncio.Event()

        async def waiting(request):
            if request.url.path == "/swap/v2/order":
                requested.set()
                await release.wait()
            return await original.handle_async_request(request)

        runtime._transport = httpx.MockTransport(waiting)
        task = asyncio.create_task(runner.protection.tick())
        try:
            await asyncio.wait_for(requested.wait(), 1)
            closing = await get_view()
            assert closing["open_count"] == 1
            assert closing["candidate_session"]["pending_exit"] == "HARD_STOP"
            assert closing["candidate_session"]["protection"] == "EXIT_PENDING"
        finally:
            release.set()
            await task

        after = await get_view()
        assert after["open_count"] == 0 and after["positions"] == []
        assert after["cash_sol"] == pytest.approx(2.99973)
        assert after["closed_trades"][0]["pnl_sol"] == pytest.approx(-0.00027)
        candidate = after["candidate_session"]
        assert candidate["session_pnl_sol"] == pytest.approx(-0.00027)
        assert candidate["pending_exit"] is None and candidate["latest_settlement"]["side"] == "SELL"
        assert sum(row["used"] for row in candidate["budget"]["usage"]) == 9
        [count] = runtime._db._conn.execute(
            "SELECT count(*) FROM adaptive_candidate_budget_events"
        ).fetchone()
        assert count == 9
        assert (await client.post(PATH)).status_code == 405
        assert "routePlan" not in json.dumps(after) and "safety" not in json.dumps(after)


@pytest.mark.asyncio
async def test_candidate_session_reports_blocked_buy_and_drains_ownership(autonomous_fixture, candidate_fixture):
    from adaptive_candidate_session import SyntheticCandidateSession
    from adaptive_telemetry import build_telemetry

    runner, _, seen = autonomous_fixture
    runtime, now, mono, _, overrides, _ = candidate_fixture
    overrides["transaction"] = "invalid fixture"
    session = SyntheticCandidateSession(runtime, runner)
    async with session:
        # Serialize with the supervised worker, whichever acquires the entry lock first.
        await runner.entry_once()
        view = build_telemetry(session.snapshot())
        assert view.open_count == 0
        [event] = [event for event in view.candidate_session.events if event.status == "BUY_BLOCKED"]
        assert event.reason and event.mint == MINT
        assert view.candidate_session.latest_settlement is None
        assert view.candidate_session.status == "RUNNING"
        advance(now, mono, 181)
        await runner.entry_once()
        assert sum(path == "/swap/v2/order" for _, path in seen) == 1
    assert runtime._directory_fd is None and session._task.done()


@pytest.mark.asyncio
async def test_candidate_recovered_telemetry_exposes_unresolved_cutoff(candidate_fixture):
    from adaptive_candidate_session import SyntheticCandidateSession
    from adaptive_telemetry import build_telemetry

    runtime, now, mono, calls, _, _ = candidate_fixture
    evidence = approval(at=now[0])
    runtime.approve(evidence)
    await runtime.execute(buy(evidence))
    runtime._protection_request(evidence.order_id, "HARD_STOP")
    runtime.close()
    now[0] += timedelta(seconds=960)
    reopened = reopen_candidate(runtime, now, mono)
    try:
        view = build_telemetry(SyntheticCandidateSession(reopened).snapshot())
        candidate = view.candidate_session
        assert view.open_count == 1 and view.max_positions == 0
        assert candidate.recovered_exit_only and candidate.unresolved_exposure
        assert candidate.pending_exit == "HARD_STOP" and candidate.budget.phase == "ENDED"
        assert len(calls) == 1
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_candidate_telemetry_sanitizes_task_failure_and_marks_clock_denial(
    autonomous_fixture, candidate_fixture, monkeypatch,
):
    from adaptive_candidate_session import SyntheticCandidateSession
    from adaptive_telemetry import build_telemetry

    runner, _, _ = autonomous_fixture
    runtime, now, _, _, _, _ = candidate_fixture

    async def fail():
        raise RuntimeError("internal path and private request")

    monkeypatch.setattr(runner, "run", fail)
    session = SyntheticCandidateSession(runtime, runner)
    async with session:
        await session._task
        now[0] -= timedelta(seconds=1)
        view = build_telemetry(session.snapshot()).model_dump_json()
        assert '"status":"FAILED"' in view and '"phase":"CLOCK_UNAVAILABLE"' in view
        assert "private request" not in view
        assert runtime._db._conn.execute(
            "SELECT count(*) FROM adaptive_candidate_budget_events"
        ).fetchone() == (0,)
