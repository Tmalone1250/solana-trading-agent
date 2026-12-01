from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import httpx
import pytest

from adaptive_runner import ENTRY, AdaptiveRunner, RunnerPolicy, explicit_choice
from config import SOL_MINT
from db import utc_now
from tests.test_adaptive_paper import MockProvider, address

MINTS = [address(i) for i in range(11, 21)]


class Clock:
    def __init__(self):
        self.at = utc_now()

    def __call__(self):
        return self.at

    def advance(self, seconds=1):
        self.at += timedelta(seconds=seconds)


class Market(MockProvider):
    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.discovered = MINTS[:]
        self.pools = {mint: address(i) for i, mint in enumerate(MINTS, start=41)}
        self.overrides = {}
        self.audits = {}
        self.blocked_sell = None
        self.bad_sell = set()
        self.blocked_feed = None

    async def __call__(self, request):
        path = request.url.path
        if request.url.host == "tokens.invalid" and path == "/toptrending/5m":
            if self.blocked_feed:
                await self.blocked_feed.wait()
            self.calls.append(request)
            return httpx.Response(200, json=[{"id": mint} for mint in self.discovered + self.discovered[:1]])
        if request.url.host == "gecko.invalid":
            if self.blocked_feed:
                await self.blocked_feed.wait()
            self.calls.append(request)
            return httpx.Response(200, json={"included": [
                {"id": f"solana_{mint}", "type": "token", "attributes": {"address": mint}}
                for mint in self.discovered
            ]})
        if path == "/search":
            self.calls.append(request)
            return httpx.Response(200, json=[
                {"id": mint, "name": "Fixture", "audit": self.audits.get(mint, {}), "decimals": 6}
                for mint in request.url.params["query"].split(",")
            ])
        if request.url.host == "dex.invalid":
            self.calls.append(request)
            return httpx.Response(200, json=[
                {"chainId": "solana", "baseToken": {"address": mint, "symbol": "TEST"},
                 "quoteToken": {"address": SOL_MINT}, "pairAddress": self.pools[mint], "dexId": "raydium", "priceNative": "0.1",
                 "liquidity": {"usd": 50000}, "txns": {"m5": {"buys": 10, "sells": 10}},
                 "pairCreatedAt": int((self.clock() - timedelta(minutes=2)).timestamp() * 1000),
                 **self.overrides.get(mint, {})}
                for mint in path.rsplit("/", 1)[1].split(",")
            ])
        if path == "/swap/v2/order" and request.url.params["inputMint"] != SOL_MINT:
            mint = request.url.params["inputMint"]
            if self.blocked_sell and mint == self.blocked_sell[0]:
                self.blocked_sell[1].set()
                await self.blocked_sell[2].wait()
            if mint in self.bad_sell:
                self.calls.append(request)
                return httpx.Response(503)
        return await super().__call__(request)


class Model:
    def __init__(self, entry="WATCH", position="HOLD"):
        self.entry, self.position = entry, position
        self.inputs = []
        self.block = {}

    async def __call__(self, *, model, input, questions):
        assert model == "gemini-decision-1"
        key, = questions
        kind = key.split("_")[0]
        self.inputs.append((kind, json.loads(input)))
        if kind in self.block:
            started, release = self.block[kind]
            started.set()
            await release.wait()
        return {"answers": {key: {"type": "choice", "choice": getattr(self, kind), "confidence": 0.01}}}


@pytest.fixture
def make(tmp_path):
    def create(*, entry="WATCH", position="HOLD", **settings):
        config = tmp_path / "runner.adaptive.json"
        config.write_text(json.dumps({
            "execution_mode": "paper", "tx_fee_sol": 0.001, "daily_loss_fraction": 0.10,
            "approval_age_seconds": 30, "price_age_seconds": 30, "safety_age_seconds": 10,
            "quote_age_seconds": 10, "max_entry_drift_pct": 5, "max_negative_entry_drift_pct": 5,
            "max_worst_case_drift_pct": 5, "max_impact_pct": 1, "max_slippage_bps": 100, "min_block_headroom": 5,
        }))
        policy = RunnerPolicy(**{
            "capacity": 8, "residence_seconds": 20, "discovery_batch": 8, "source_batch": 16,
            "queue_size": 16, "ai_workers": 2, "monitor_workers": 10, "preview_workers": 2,
            "history_size": 64, "request_window": 60,
            "discovery_requests": 20, "monitor_requests": 20, "preview_requests": 20,
            "entry_requests": 100, "exit_requests": 20, "model_requests": 30,
            "request_timeout": 2, "model_timeout": 3, "discovery_interval": 1, "monitor_interval": 5,
            "retry_interval": 1, "max_retry_interval": 8, "evidence_age": 8,
            "min_liquidity_usd": 10000, "material_change_fraction": 0.1,
            "hard_loss_fraction": 0.2, "tightened_loss_fraction": 0.08,
            "liquidity_drop_fraction": 0.5, "sell_pressure_fraction": 0.8,
            "min_flow_count": 10, "adverse_confirmations": 2, **settings,
        })
        clock = Clock()
        market, model = Market(clock), Model(entry, position)
        runner = AdaptiveRunner(config, tmp_path / "experiment" / "book.adaptive.duckdb",
                                policy=policy, provider=market, model=model, clock=clock)
        return runner, market, model, clock
    return create


def work(runner, count=None):
    for i in range(count or runner.policy.ai_workers):
        runner.tasks.add(asyncio.create_task(runner._worker()))


async def drain(registry):
    if registry:
        await asyncio.wait_for(asyncio.gather(*tuple(registry.values())), 2)


async def entries(runner, market, count):
    market.discovered = MINTS[:count]
    work(runner)
    await runner.discover_once()
    await asyncio.wait_for(runner.jobs.join(), 2)
    assert len(runner.snapshot()["positions"]) == count


@pytest.mark.asyncio
async def test_discovery_dedupe_no_soak_bounded_residence_and_pass(make):
    runner, market, model, clock = make(entry="PASS")
    try:
        work(runner)
        await runner.discover_once()
        await runner.jobs.join()
        assert len(model.inputs) == 8
        assert all(inp["age_seconds"] < 180 and inp["narrative"] is None for _, inp in model.inputs)
        assert len(runner.candidates) == 8
        assert not runner.snapshot()["positions"]
        clock.advance()
        await runner.discover_once()
        await runner.jobs.join()
        assert len(model.inputs) == 8
        market.overrides[MINTS[0]] = {"liquidity": {"usd": 80000}}
        clock.advance()
        await runner.discover_once()
        await runner.jobs.join()
        assert len(model.inputs) == 9
        clock.advance(21)
        await runner.discover_once()
        await runner.jobs.join()
        assert set(MINTS[8:]) <= runner.candidates.keys()
        assert len(runner.candidates) == len(runner.runtime._evidence_versions) == 8
        assert len(runner.history) <= runner.policy.history_size
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_unsafe_unavailable_and_queue_budget(make):
    runner, market, model, clock = make(discovery_requests=2, queue_size=1)
    try:
        market.audits[MINTS[0]] = {"isSus": True}
        market.audits[MINTS[1]] = {"isSus": False}
        market.overrides[MINTS[2]] = {"liquidity": {"usd": 0}}
        await runner.discover_once()
        status = runner.snapshot()["candidates"]
        assert [status[m]["status"] for m in MINTS[:3]] == ["UNSAFE", "UNAVAILABLE", "REJECTED_LIQUIDITY"]
        assert runner.jobs.qsize() == 1
        assert status[MINTS[4]]["status"] == "DEFERRED_QUEUE"
        clock.advance()
        await runner.discover_once()
        assert sum(request.url.host == "tokens.invalid" for request in market.calls) == 2
        assert runner.snapshot()["candidates"][MINTS[4]]["status"] == "UNAVAILABLE"
    finally:
        await runner.stop()


@pytest.mark.parametrize("payload", [
    {}, {"other": {"type": "choice", "choice": "ENTER"}},
    {"key": {"type": "choice", "probabilities": {"ENTER": 1}}},
    {"key": {"type": "choice", "choice": "EXIT"}},
    {"key": {"type": "choice", "choice": "ENTER", "answer": "WATCH"}},
    '{"key":{"type":"choice","choice":"ENTER","choice":"WATCH"}}',
    '{"key":{},"key":{}}',
])
def test_reject_malformed_raw_decisions(payload):
    with pytest.raises(ValueError):
        explicit_choice(payload, "key", ENTRY)


@pytest.mark.asyncio
async def test_late_and_superseded_entry_cannot_buy(make):
    runner, market, model, clock = make(entry="ENTER", ai_workers=1)
    try:
        market.discovered = MINTS[:1]
        started, release = asyncio.Event(), asyncio.Event()
        model.block["entry"] = (started, release)
        work(runner)
        await runner.discover_once()
        await asyncio.wait_for(started.wait(), 1)
        original_pool = market.pools[MINTS[0]]
        market.pools[MINTS[0]] = address(80)
        clock.advance()
        await runner.discover_once()
        release.set()
        await runner.jobs.join()
        assert not runner.snapshot()["positions"]
        assert any(e["status"] == "STALE_ADVICE" for e in runner.history)
        started.clear()
        release.clear()
        market.pools[MINTS[0]] = original_pool
        clock.advance()
        await runner.discover_once()
        await asyncio.wait_for(started.wait(), 1)
        clock.advance(9)
        release.set()
        await runner.jobs.join()
        assert not runner.snapshot()["positions"]
        assert not any(r.url.path == "/swap/v2/order" for r in market.calls)
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_end_to_end_quote_read_model_and_discretionary_exit(make):
    runner, market, model, clock = make(entry="ENTER", position="HOLD")
    try:
        await entries(runner, market, 2)
        clock.advance()
        await runner.monitor_once()
        await drain(runner.monitoring)
        await drain(runner.previews)
        await runner.jobs.join()
        calls = len(market.calls)
        row = runner.snapshot()["positions"][0]
        assert len(market.calls) == calls
        assert row["mark_sol"] == pytest.approx(0.1)
        assert row["quote"]["gross_sol"] == pytest.approx(0.12)
        assert row["net_unrealized_sol"] == pytest.approx(0.018)
        assert row["assessment"]["action"] == "HOLD"
        model.position = "EXIT"
        clock.advance(5)
        await runner.monitor_once()
        await drain(runner.monitoring)
        await runner.jobs.join()
        await drain(runner.exits)
        snapshot = runner.snapshot()
        assert snapshot["positions"] == []
        assert snapshot["cash_sol"] == pytest.approx(3.036)
        assert snapshot["daily_pnl_sol"] == pytest.approx(0.036)
        assert [t["pnl_sol"] for t in snapshot["closed_trades"]] == pytest.approx([0.018, 0.018])
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_protection_independent_of_discovery_model_queue_and_quote(make):
    runner, market, model, clock = make(entry="ENTER", queue_size=2)
    try:
        await entries(runner, market, 2)
        first, second = MINTS[:2]
        started, release = asyncio.Event(), asyncio.Event()
        model.block["position"] = (started, release)
        clock.advance()
        await runner.monitor_once()
        await drain(runner.monitoring)
        await asyncio.wait_for(started.wait(), 1)
        # Saturate the shared assessment queue while both workers await the model.
        for _ in range(2):
            assert runner._enqueue("entry", address(90), 1, {"observed_at": clock()})
        market.blocked_feed = asyncio.Event()
        discovery = asyncio.create_task(runner.discover_once())
        runner.tasks.add(discovery)
        quote_started, quote_release = asyncio.Event(), asyncio.Event()
        market.blocked_sell = (first, quote_started, quote_release)
        market.overrides.update({first: {"priceNative": 0.06}, second: {"priceNative": 0.06}})
        clock.advance(5)
        await runner.monitor_once()
        await drain(runner.monitoring)
        await asyncio.wait_for(quote_started.wait(), 1)
        second_id = next(e["identity"] for e in runner.history if e["status"] == "EXIT_DISPATCH"
                         and e["identity"] != next(key for key in runner.exits if runner.positions[key]["market"]["mint"] == first))
        if second_id in runner.exits:
            await asyncio.wait_for(asyncio.shield(runner.exits[second_id]), 1)
        dispatch = [e for e in runner.history if e["status"] == "EXIT_DISPATCH"]
        assert len(dispatch) == 2
        from datetime import datetime
        assert all(0 <= (datetime.fromisoformat(e["time"]) - datetime.fromisoformat(e["observed_at"])).total_seconds() <= 5
                   for e in dispatch)
        assert [p["mint"] for p in runner.snapshot()["positions"]] == [first]
        assert not release.is_set() and not quote_release.is_set()
    finally:
        await asyncio.wait_for(runner.stop(), 2)
    assert not runner.tasks and not runner.monitoring and not runner.exits and not runner.previews


@pytest.mark.asyncio
async def test_protect_tightens_exit_failure_keeps_book_and_retries(make):
    runner, market, model, clock = make(entry="ENTER", position="PROTECT")
    try:
        await entries(runner, market, 1)
        mint = MINTS[0]
        clock.advance()
        await runner.monitor_once()
        await drain(runner.monitoring)
        await runner.jobs.join()
        await drain(runner.previews)
        assert runner.snapshot()["positions"][0]["tightened"]
        market.overrides[mint] = {"priceNative": 0.09}
        market.bad_sell.add(mint)
        clock.advance(5)
        await runner.monitor_once()
        await drain(runner.monitoring)
        await drain(runner.exits)
        snapshot = runner.snapshot()
        assert snapshot["cash_sol"] == pytest.approx(2.899)
        assert len(snapshot["positions"]) == 1
        assert not snapshot["closed_trades"]
        assert any(e["status"] == "EXIT_RETRYABLE" for e in runner.history)
        market.bad_sell.clear()
        clock.advance(5)
        await runner.monitor_once()
        await drain(runner.monitoring)
        await drain(runner.exits)
        assert runner.snapshot()["positions"] == []
        assert runner.snapshot()["cash_sol"] == pytest.approx(3.018)
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_advice_for_prior_position_version_cannot_exit(make):
    runner, market, model, clock = make(entry="ENTER", position="EXIT")
    try:
        await entries(runner, market, 1)
        started, release = asyncio.Event(), asyncio.Event()
        model.block["position"] = (started, release)
        clock.advance()
        await runner.monitor_once()
        await drain(runner.monitoring)
        await asyncio.wait_for(started.wait(), 1)
        clock.advance(5)
        await runner.monitor_once()
        await drain(runner.monitoring)
        release.set()
        await runner.jobs.join()
        assert len(runner.snapshot()["positions"]) == 1
        assert not runner.exits
        assert any(e["status"] == "STALE_ADVICE" for e in runner.history)
        clock.advance(9)
        row = runner.snapshot()["positions"][0]
        assert row["mark_sol"] is None and row["quote"] is not None
        clock.advance(2)
        row = runner.snapshot()["positions"][0]
        assert row["quote"] is None and row["drawdown"] is None
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_position_flow_protection_needs_confirmation(make):
    runner, market, model, clock = make(entry="ENTER")
    try:
        await entries(runner, market, 1)
        mint = MINTS[0]
        market.overrides[mint] = {"txns": {"m5": {"buys": 1, "sells": 20}}}
        clock.advance()
        await runner.monitor_once()
        await drain(runner.monitoring)
        assert not runner.exits
        clock.advance(5)
        await runner.monitor_once()
        await drain(runner.monitoring)
        await drain(runner.exits)
        assert not runner.snapshot()["positions"]
        assert any(e["status"] == "EXIT_DISPATCH" and e["reason"] == "PROTECTION" for e in runner.history)
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_started_runner_cancels_background_ownership(make):
    runner, market, model, clock = make(entry="ENTER")
    market.discovered = MINTS[:1]
    started, release = asyncio.Event(), asyncio.Event()
    model.block["entry"] = (started, release)
    runner.start()
    await asyncio.wait_for(started.wait(), 1)
    assert len(runner.tasks) == runner.policy.ai_workers + 2
    await asyncio.wait_for(runner.stop(), 2)
    assert not runner.tasks
    assert runner.jobs.empty()
    with pytest.raises(RuntimeError):
        runner.start()


@pytest.mark.asyncio
async def test_full_book_defers_entry_but_discovery_continues(make):
    runner, market, model, clock = make(
        entry="ENTER", capacity=11, discovery_batch=11, entry_requests=100,
    )
    try:
        await entries(runner, market, 10)
        additional = address(96)
        market.discovered.append(additional)
        market.pools[additional] = address(97)
        clock.advance()
        await runner.discover_once()
        await runner.jobs.join()
        snapshot = runner.snapshot()
        assert snapshot["candidates"][additional]["status"] == "DEFERRED_RISK"
        assert len(snapshot["positions"]) == 10
        assert snapshot["cash_sol"] == pytest.approx(1.99)
        assert snapshot["daily_pnl_sol"] == pytest.approx(-0.01)
        assert len(model.inputs) == 10
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_emergency_preempts_stalled_discretionary_quote(make):
    runner, market, model, clock = make(entry="ENTER", position="EXIT")
    try:
        await entries(runner, market, 1)
        mint = MINTS[0]
        started, release = asyncio.Event(), asyncio.Event()
        market.blocked_sell = (mint, started, release)
        clock.advance()
        await runner.monitor_once()
        await drain(runner.monitoring)
        await runner.jobs.join()
        await asyncio.wait_for(started.wait(), 1)
        identity, = runner.exits.keys()
        discretionary = runner.exits[identity]
        assert identity not in runner.emergencies
        market.blocked_sell = None
        market.overrides[mint] = {"priceNative": 0.06}
        clock.advance(5)
        await runner.monitor_once()
        await drain(runner.monitoring)
        await drain(runner.exits)
        assert discretionary.cancelled()
        assert len(runner.snapshot()["closed_trades"]) == 1
        assert [e["reason"] for e in runner.history if e["status"] == "EXIT_DISPATCH"] == [
            "DISCRETIONARY_EXIT", "PROTECTION",
        ]
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_snapshot_does_not_persist_daily_rollover(make):
    runner, market, _, _ = make()
    try:
        db = runner.runtime._db
        db._conn.execute("UPDATE agent_state SET daily_reset_date = '2000-01-01', daily_pnl_sol = -1 WHERE id=1")
        assert runner.snapshot()["daily_pnl_sol"] == 0
        assert db._conn.execute("SELECT daily_reset_date, daily_pnl_sol FROM agent_state").fetchone() == (
            "2000-01-01", -1.0,
        )
        assert not market.calls
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_expired_emergency_evidence_cannot_settle_even_if_quote_is_fresh(make):
    runner, market, _, clock = make(entry="ENTER")
    try:
        await entries(runner, market, 1)
        mint = MINTS[0]
        started, release = asyncio.Event(), asyncio.Event()
        market.blocked_sell = (mint, started, release)
        market.overrides[mint] = {"priceNative": 0.06}
        clock.advance()
        await runner.monitor_once()
        await drain(runner.monitoring)
        await asyncio.wait_for(started.wait(), 1)
        clock.advance(9)  # Evidence TTL is eight seconds, quote TTL is ten.
        release.set()
        await drain(runner.exits)
        assert len(runner.snapshot()["positions"]) == 1
        assert not runner.snapshot()["closed_trades"]
        assert any(e.get("error") == "EXIT_EVIDENCE_EXPIRED" for e in runner.history)
    finally:
        await runner.stop()


@pytest.mark.parametrize("override", [
    {"quoteToken": {"address": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"}},
    {"quoteToken": {"address": address(99), "symbol": "SOL"}},
    {"quoteToken": {"symbol": "SOL"}},
    {"quoteToken": None},
    {"quoteToken": SOL_MINT},
    {"quoteToken": {"address": f" {SOL_MINT}"}},
    {"chainId": "ethereum"},
    {"baseToken": {"address": address(99)}},
    {"priceNative": "NaN"},
    {"priceNative": "0"},
])
@pytest.mark.asyncio
async def test_entry_requires_valid_sol_price_provenance(make, override):
    runner, market, model, _ = make(entry="ENTER")
    try:
        market.discovered = MINTS[:1]
        market.overrides[MINTS[0]] = override
        work(runner)
        await runner.discover_once()
        await runner.jobs.join()
        assert model.inputs == []
        assert not runner.runtime.portfolio()["chart_positions"]
        assert not any(r.url.path == "/swap/v2/order" for r in market.calls)
    finally:
        await runner.stop()


@pytest.mark.parametrize("override, status", [
    ({"quoteToken": {"address": address(99), "symbol": "SOL"}}, "DENOMINATION_UNAVAILABLE"),
    ({"quoteToken": {}}, "DENOMINATION_UNAVAILABLE"),
    ({"quoteToken": "SOL"}, "DENOMINATION_UNAVAILABLE"),
    ({"dexId": "orca"}, "MARK_UNAVAILABLE"),
    ({"pairAddress": address(99)}, "MARK_UNAVAILABLE"),
    ({"priceNative": "Infinity"}, "PRICE_UNAVAILABLE"),
])
@pytest.mark.asyncio
async def test_invalid_market_cannot_trigger_stop_or_patch_ledger(make, override, status):
    runner, market, model, clock = make(entry="ENTER")
    try:
        await entries(runner, market, 1)
        before = runner.runtime.portfolio()
        market.overrides[MINTS[0]] = {"priceNative": 0.001, **override}
        clock.advance()
        await runner.monitor_once()
        await drain(runner.monitoring)
        await drain(runner.previews)
        await runner.jobs.join()
        row, = runner.snapshot()["positions"]
        assert row["mark_sol"] is None
        assert row["protection"] == status
        assert runner.runtime.portfolio() == before
        assert not any(e["status"] == "EXIT_DISPATCH" for e in runner.history)
    finally:
        await runner.stop()


@pytest.mark.parametrize("independent_flow", [False, True])
@pytest.mark.asyncio
async def test_unavailable_denomination_keeps_quote_backed_exit_paths(make, independent_flow):
    runner, market, model, clock = make(entry="ENTER")
    try:
        await entries(runner, market, 1)
        mint = MINTS[0]
        market.overrides[mint] = {"quoteToken": None, "priceNative": 0.001}
        market.audits[mint] = {"isSus": True}
        if independent_flow:
            market.overrides[mint]["txns"] = {"m5": {"buys": 1, "sells": 20}}
        else:
            model.position = "EXIT"
        for _ in range(2 if independent_flow else 1):
            clock.advance(5)
            await runner.monitor_once()
            await drain(runner.monitoring)
            await runner.jobs.join()
            await drain(runner.exits)
        assert not runner.snapshot()["positions"]
        assert len(runner.snapshot()["closed_trades"]) == 1
        assert not any(row.get("protection") == "HARD_STOP" for row in runner.positions.values())
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_telemetry_reads_snapshot_and_preserves_freshness(make, monkeypatch):
    from adaptive_telemetry import PATH, create_adaptive_telemetry_app

    runner, market, model, clock = make(entry="ENTER")
    try:
        transport = httpx.ASGITransport(app=create_adaptive_telemetry_app(runner))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            empty = (await client.get(PATH)).json()
            assert empty["open_count"] == 0
            assert empty["net_unrealized_sol"] == 0
            assert empty["portfolio_net_exit_value_sol"] == empty["cash_sol"]
            await entries(runner, market, 2)
            clock.advance()
            await runner.monitor_once()
            await drain(runner.monitoring)
            await drain(runner.previews)
            await runner.jobs.join()
            calls = len(market.calls)
            counts = len(model.inputs)
            before = runner.runtime.portfolio()
            with monkeypatch.context() as guard:
                db = runner.runtime._db
                read_state = db.get_state

                def read_only(*, persist_daily_rollover=True):
                    assert persist_daily_rollover is False
                    return read_state(persist_daily_rollover=False)

                def deny_write(*args, **kwargs):
                    pytest.fail("Telemetry attempted a ledger write")

                guard.setattr(db, "get_state", read_only)
                guard.setattr(db, "update_lane_positions_only", deny_write)
                guard.setattr(db, "apply_trade_settlement", deny_write)
                response = await client.get(PATH)
                assert response.status_code == 200
                assert response.headers["cache-control"] == "no-store"
                payload = response.json()
                assert payload["open_count"] == 2
                assert payload["nominal_exposure_sol"] == pytest.approx(0.2)
                assert payload["positions"][0]["mark_sol"] == pytest.approx(0.1)
                assert payload["positions"][0]["exit_gross_sol"] == pytest.approx(0.12)
                assert payload["positions"][0]["exit_net_sol"] == pytest.approx(0.119)
                assert payload["positions"][0]["net_unrealized_pct"] == pytest.approx(100 * 0.018 / 0.101)
                assert "history" not in payload and "candidates" not in payload
                first, other = payload["positions"]
                runner.positions[other["lifecycle_id"]].pop("quote")
                partial = (await client.get(PATH)).json()
                assert partial["valuation_coverage"] == "partial"
                assert partial["net_unrealized_sol"] is None
                assert partial["portfolio_net_exit_value_sol"] is None
                clock.advance(11)
                stale = (await client.get(PATH)).json()
                assert stale["valuation_coverage"] == "unavailable"
                assert stale["positions"][0]["mark_status"] == "stale"
                assert stale["positions"][0]["quote_status"] == "stale"
                assert stale["positions"][0]["quote_observed_at"] == first["quote_observed_at"]
                assert stale["positions"][0]["mark_sol"] is None
                assert stale["positions"][0]["exit_net_sol"] is None
                assert (await client.post(PATH)).status_code == 405
                assert (await client.get("/api/admin")).status_code == 404
            assert runner.runtime.portfolio() == before
            assert len(market.calls) == calls
            assert len(model.inputs) == counts
            model.position = "EXIT"
            await runner.monitor_once()
            await drain(runner.monitoring)
            await runner.jobs.join()
            await drain(runner.exits)
            closed = (await client.get(PATH)).json()["closed_trades"]
            assert len(closed) == 2
            assert len({row["lifecycle_id"] for row in closed}) == 2
            assert all(row["net_pnl_known"] and row["strategy"] == "ADAPTIVE_PAPER" for row in closed)
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_telemetry_fails_closed_without_source():
    from adaptive_telemetry import PATH, create_adaptive_telemetry_app

    transport = httpx.ASGITransport(app=create_adaptive_telemetry_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(PATH)
        assert response.status_code == 503
        assert response.json() == {"detail": "Adaptive paper telemetry unavailable"}
