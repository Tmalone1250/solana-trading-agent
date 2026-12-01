import asyncio
from datetime import timedelta
import json
from uuid import uuid4

import duckdb
import httpx
import pytest

import adaptive_contract_transport as contracts
from adaptive_budget import ACTUAL_PROFILE, AttemptDenied, CandidateBudget
from adaptive_mint_evidence import _rpc
from config import SOL_MINT
from db import utc_now
from tests.test_adaptive_actual_readiness import OFFLINE_CREDENTIALS
from tests.test_adaptive_paper import MINT, POOL


class OfflineDispatch:
    def __init__(self, monkeypatch, connection, *, stop_after=960):
        self.connection = connection
        self.origin = utc_now()
        self.loop = asyncio.get_running_loop()
        self.tick = 1000.0
        self.calls = []
        self.handler = None
        self.grant = contracts.ActualSessionGrant(
            uuid4(), uuid4(), "offline-plan", "offline-profile", "", "new",
            self.origin + timedelta(seconds=120), self.origin + timedelta(seconds=stop_after),
        )
        monkeypatch.setattr(self.loop, "time", lambda: self.tick)
        monkeypatch.setattr(contracts, "_require_actual_activation", lambda: self.grant)
        monkeypatch.setattr(contracts.ActualContractTransport, "_client", self.client)
        self.bind()

    def utc(self):
        return self.origin + timedelta(seconds=self.tick - 1000)

    def bind(self, *, resume=False):
        self.budget = CandidateBudget(
            self.loop.time, wall_clock=self.utc, connection=self.connection,
            profile=ACTUAL_PROFILE, session_id=self.grant.session_id, resume=resume,
        )
        self.transport = contracts.ActualContractTransport(OFFLINE_CREDENTIALS)
        self.transport._bind_owned_budget(self.budget)

    def journal(self):
        return self.connection.execute(
            "SELECT provider, protection FROM adaptive_candidate_budget_events "
            "WHERE protection IS NOT NULL ORDER BY sequence"
        ).fetchall()

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.respond), trust_env=False)

    async def respond(self, request):
        self.calls.append((self.tick, request.url.path))
        assert len(self.journal()) == len(self.calls)
        if self.handler is not None:
            return await self.handler(request)
        return httpx.Response(200, json={})

    async def advance(self, seconds):
        self.tick += seconds
        for _ in range(4):
            await asyncio.sleep(0)

    async def token(self):
        return await self.transport.request(self.budget, self.utc, "token_search", params={"query": MINT})

    async def quote(self, protection):
        return await self.transport.request(
            self.budget, self.utc, "order", protection=protection,
            params={
                "inputMint": MINT if protection else SOL_MINT,
                "outputMint": SOL_MINT if protection else MINT, "amount": "100000",
            },
        )

    async def market(self, protection):
        return await self.transport.request(
            self.budget, self.utc, "pinned_market", params={}, pool=POOL, protection=protection,
        )


@pytest.mark.asyncio
async def test_actual_dispatch_spacing_cross_lane_priority_and_provider_independence(monkeypatch):
    with duckdb.connect() as conn:
        session = OfflineDispatch(monkeypatch, conn)
        await session.token()
        ordinary = asyncio.create_task(session.quote(False))
        await session.advance(0)
        protected = asyncio.create_task(session.quote(True))
        await session.advance(0)
        assert session.journal() == [("jupiter", False)]
        await session.market(False)
        await session.advance(1.0)
        assert not protected.done()
        await session.advance(0.25)
        with pytest.raises(AttemptDenied, match="PROVIDER_PACING_DEFERRED"):
            await ordinary
        await protected
        assert session.calls == [
            (1000, "/tokens/v2/search"), (1000, f"/latest/dex/pairs/solana/{POOL}"),
            (1001.25, "/swap/v2/order"),
        ]
        assert session.journal() == [("jupiter", False), ("dexscreener", False), ("jupiter", True)]
        with pytest.raises(AttemptDenied, match="PROVIDER_PACING_DEFERRED"):
            await session.token()
        await session.advance(1.25)
        await session.token()


@pytest.mark.asyncio
async def test_pacing_starts_after_in_flight_attempt_and_cancellation_releases_slot(monkeypatch):
    with duckdb.connect() as conn:
        session = OfflineDispatch(monkeypatch, conn)
        entered = asyncio.Event()

        async def stall(_):
            entered.set()
            await asyncio.Future()

        session.handler = stall
        active = asyncio.create_task(session.market(False))
        await entered.wait()
        abandoned = asyncio.create_task(session.market(True))
        await session.advance(1.5)
        assert not abandoned.done()
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active
        session.handler = None
        protected = asyncio.create_task(session.market(True))
        await session.advance(0)
        assert session.journal() == [("dexscreener", False)]
        await session.advance(0.75)
        assert not protected.done()
        await session.advance(0.25)
        await protected
        assert session.calls[-1][0] == 1002.5
        assert session.journal() == [("dexscreener", False), ("dexscreener", True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["entry", "shutdown", "grant"])
async def test_paced_request_respects_cutoff_and_expiry(monkeypatch, variant):
    with duckdb.connect() as conn:
        session = OfflineDispatch(monkeypatch, conn, stop_after=900 if variant == "grant" else 960)
        boundary = 1960 if variant == "shutdown" else 1900
        await session.advance(boundary - session.tick - 0.25)
        if variant == "shutdown":
            await session.market(True)
        else:
            await session.token()
        delayed = asyncio.create_task(
            session.market(True) if variant == "shutdown" else session.quote(variant == "grant")
        )
        await session.advance(0)
        await session.advance(1.25)
        with pytest.raises(
            (AttemptDenied, contracts.ActualActivationDenied, contracts.FixtureTransportRejected),
            match="REQUEST_CUTOFF|GRANT_EXPIRED|FIXTURE_TIMEOUT",
        ):
            await delayed
        assert len(session.journal()) == len(session.calls) == 1


@pytest.mark.asyncio
async def test_actual_drops_response_at_deadline(monkeypatch):
    with duckdb.connect() as conn:
        session = OfflineDispatch(monkeypatch, conn)

        async def late(_):
            session.tick += 3
            return httpx.Response(200, json={})

        session.handler = late
        with pytest.raises(contracts.FixtureTransportRejected, match="FIXTURE_TIMEOUT"):
            await session.quote(False)
        assert session.journal() == [("jupiter", False)]


@pytest.mark.asyncio
async def test_retry_after_and_attempt_counts_replay_without_downtime_credit(monkeypatch):
    with duckdb.connect() as conn:
        session = OfflineDispatch(monkeypatch, conn)

        async def rate_limited(_):
            return httpx.Response(429, headers={"Retry-After": "8"})

        session.handler = rate_limited
        with pytest.raises(contracts.FixtureTransportRejected, match="RATE_LIMITED"):
            await session.token()
        await session.advance(100)
        session.bind(resume=True)
        session.handler = None
        assert session.budget.status_snapshot()["ordinary_halted"]
        await session.market(True)
        waiting = asyncio.create_task(session.quote(True))
        await session.advance(0)
        assert not waiting.done()
        await session.advance(1.25)
        with pytest.raises(AttemptDenied, match="PROVIDER_BACKOFF"):
            await waiting
        assert session.journal() == [("jupiter", False), ("dexscreener", True)]
        await session.advance(6.75)
        await session.quote(True)
        assert session.journal()[-1] == ("jupiter", True)


@pytest.mark.asyncio
async def test_rpc_pair_completes_after_bounded_cooldown(monkeypatch):
    with duckdb.connect() as conn:
        session = OfflineDispatch(monkeypatch, conn)
        async def rpc_reply(request):
            body = json.loads(request.content)
            result = {"context": {"slot": 100}} if body["method"] == "getAccountInfo" else 12345
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

        session.handler = rpc_reply
        account_id, block_id = uuid4(), uuid4()
        await _rpc(
            session.transport, session.budget, "getAccountInfo",
            [MINT, {"encoding": "base64", "commitment": "finalized"}], account_id,
        )
        block = asyncio.create_task(_rpc(
            session.transport, session.budget, "getBlockTime", [100], block_id, account_request_id=account_id,
        ))
        await session.advance(0)
        await session.advance(0.75)
        assert session.journal() == [("rpc", False)]
        await session.advance(0.25)
        assert await block == 12345
        assert [tick for tick, _path in session.calls] == [1000, 1001]
