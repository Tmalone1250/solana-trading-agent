import asyncio
import base64
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
import json
import sqlite3
import struct
from uuid import uuid4

import httpx
import pytest

from adaptive_adverse_store import AdverseStore, CLUSTER, SCHEMA, SafetyStoreRejected
from adaptive_budget import AttemptDenied, CandidateBudget, EVIDENCE_PROFILE, SYNTHETIC_PROFILE
from adaptive_candidate_protection import SyntheticCandidateProtection
from adaptive_candidate_runner import SyntheticCandidateRunner
from adaptive_candidate_session import SyntheticCandidateSession
from adaptive_evidence_safety import EvidenceSafetyRejected
from adaptive_mint_evidence import LEGACY_SPL, ORIGIN
from adaptive_paper import AdaptivePaperRuntime, AdaptiveRejected, EvidencePaperRuntime
from adaptive_quote import CandidateQuoteRejected
from config import SOL_MINT
from db import utc_now
from tests.test_adaptive_paper import MINT, POOL, address, approval, buy, candidate_evidence, sell, setup


class EvidenceFixture:
    def __init__(self, tmp_path, create):
        self.create = create
        self.directory = tmp_path / "owned-safety"
        self.owner = AdverseStore.provision(self.directory)
        self.now = utc_now()
        self.mono = 100.0
        self.synchronized = True
        self.slot = 101
        self.account_floors = []
        self.calls = []
        self.token = {}
        self.market = {}
        self.rpc = {}
        self.quote = {}
        self.history = None
        self.block = None
        self.runtimes = []
        self.sessions = []

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.mono += seconds

    def start(self, *, resume=False, session=None, **overrides):
        if session is None:
            config, db = self.create(quote_policy="metis_candidate", max_positions=1)
            db = db.parent.with_name(f"paper-{len(self.sessions)}") / db.name
            self.sessions.append((config, db))
        else:
            config, db = self.sessions[session]
        settings = {
            "handler": self, "clock": lambda: self.now, "monotonic_clock": lambda: self.mono,
            "clock_synchronized": lambda: self.synchronized, "safety_directory": self.directory,
            "owner": self.owner, "min_liquidity_usd": 1000, "historical_fixture": lambda _: self.history,
        }
        runtime = EvidencePaperRuntime(config, db, resume=resume, **(settings | overrides))
        self.runtimes.append(runtime)
        return runtime

    async def __call__(self, request):
        self.calls.append(request)
        url = request.url
        assert "authorization" not in request.headers
        if self.block is not None:
            path, started, release = self.block
            if url.path == path:
                started.set()
                await release.wait()
        if url.path == "/tokens/v2/search":
            assert set(url.params) == {"query"}
            assert request.headers["X-Chibi-Fixture-Request-ID"]
            assert request.method == "GET"
            if self.token.get("status"):
                return httpx.Response(self.token["status"])
            return httpx.Response(200, json=[{
                "id": url.params["query"], "decimals": 6, "symbol": "TEST",
            } | self.token])
        if str(url) == ORIGIN:
            assert request.method == "POST"
            payload = json.loads(request.content)
            if payload["method"] == "getAccountInfo":
                mint, params = payload["params"]
                assert mint in (MINT, address(5))
                assert params["commitment"] == "finalized" and params["encoding"] == "base64"
                self.account_floors.append(params.get("minContextSlot"))
                raw = struct.pack(
                    "<I32xQBBI32x", self.rpc.get("mint_auth", 0), 999_999, self.rpc.get("decimals", 6),
                    1, self.rpc.get("freeze_auth", 0),
                )
                result = {"context": {"slot": self.slot}, "value": {
                    "owner": self.rpc.get("owner", LEGACY_SPL), "executable": False,
                    "data": [base64.b64encode(raw).decode(), "base64"], "space": 82,
                }}
            else:
                assert payload["method"] == "getBlockTime" and payload["params"] == [self.slot]
                result = self.rpc.get("time", int(self.now.timestamp()) - 1)
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": self.rpc.get("id", payload["id"]), "result": result,
            })
        if url.host == "dexscreener.invalid":
            assert request.method == "GET"
            pool = url.path.rsplit("/", 1)[-1]
            mint = MINT if pool == POOL else address(5)
            return httpx.Response(200, json={"pairs": [{
                "chainId": "solana", "pairAddress": pool, "dexId": "raydium",
                "baseToken": {"address": mint}, "quoteToken": {"address": SOL_MINT},
                "priceNative": "0.1", "liquidity": {"usd": 1500},
            } | self.market]})
        assert url.host == "jupiter.invalid" and url.path == "/swap/v2/order"
        params = url.params
        assert request.method == "GET" and set(params) == {"inputMint", "outputMint", "amount"}
        source, sink, amount = params["inputMint"], params["outputMint"], params["amount"]
        terminal = 1_001_001 if source == SOL_MINT else 100_100_100
        out = terminal - terminal // 1000
        return httpx.Response(200, json={
            "inputMint": source, "outputMint": sink, "inAmount": amount,
            "outAmount": str(out), "otherAmountThreshold": str(out),
            "router": "metis", "swapMode": "ExactIn", "transaction": None,
            "priceImpact": 1, "slippageBps": 50, "feeBps": 10, "platformFee": {"feeBps": 10},
            "feeMint": SOL_MINT, "routePlan": [{"bps": 10000, "percent": 100, "swapInfo": {
                "ammKey": address(71), "inputMint": source, "outputMint": sink,
                "inAmount": amount, "outAmount": str(terminal),
            }}],
        } | self.quote)

    def historical(self, *, level="danger", rugged=False, **changes):
        self.history = {
            "cluster": CLUSTER, "mint": MINT, "path": f"/v1/tokens/{MINT}/report/summary",
            "observed_at": (self.now - timedelta(days=30)).isoformat(),
            "evidence_id": str(uuid4()), "risks": [] if level is None else [{"level": level}], "rugged": rugged,
        } | changes


@pytest.fixture
def evidence_fixture(tmp_path, setup):
    f = EvidenceFixture(tmp_path, setup[0])
    yield f
    for runtime in reversed(f.runtimes):
        runtime.close()


async def collect(runtime, mint=MINT, pool=POOL):
    return await runtime.collect_and_approve(mint=mint, pool=pool, dex="raydium")


def stored(f):
    with closing(sqlite3.connect(f.directory / "safety.sqlite")) as conn:
        return conn.execute(
            "SELECT mint, reason, source, observation_kind, evidence_id FROM observations ORDER BY reason",
        ).fetchall()


@pytest.mark.asyncio
async def test_owned_buy_sell_lifecycle_with_reserved_protection(evidence_fixture):
    f = evidence_fixture
    runtime = f.start()
    independent = SyntheticCandidateProtection(runtime, hard_loss_fraction=0.1)
    with pytest.raises(ValueError, match="explicit Shield"):
        SyntheticCandidateRunner(runtime, policy=None, shield_fixture=lambda _: None)
    with pytest.raises(ValueError, match="synthetic candidate runtime"):
        SyntheticCandidateSession(runtime)
    approved = await collect(runtime)
    await runtime.execute(buy(approved))
    [position] = runtime.portfolio()["chart_positions"]
    entry = candidate_evidence(runtime, approved.order_id)
    assert entry["runtime_profile"] == EVIDENCE_PROFILE
    safety = entry["safety"]
    assert safety["profile"] == EVIDENCE_PROFILE and safety["schema"] == SCHEMA
    assert safety["status"] == "VALID_BOUNDED" and safety["provenance"] == "offline_real_contract_fixture"
    assert safety["token_supplemental_status"] == safety["historical_supplemental_status"] == "UNKNOWN"
    assert (safety["mint"], safety["decimals"], safety["pool"], safety["dex"], safety["market_quote_mint"]) == (
        MINT, 6, POOL, "raydium", SOL_MINT,
    )
    assert (safety["context_slot_floor_requested"], safety["context_slot"]) == (0, 101)
    assert len({safety[key] for key in (
        "account_request_id", "block_time_request_id", "token_request_id", "market_request_id",
    )}) == 4
    assert safety["token_request_id"] == f.calls[0].headers["X-Chibi-Fixture-Request-ID"]
    assert safety["market_request_id"] == f.calls[3].headers["X-Chibi-Fixture-Request-ID"]
    assert safety["account_request_id"] == json.loads(f.calls[1].content)["id"]
    assert safety["block_time_request_id"] == json.loads(f.calls[2].content)["id"]
    assert position["token_amount"] == 997500
    assert runtime.portfolio()["sol_balance"] == pytest.approx(2.89999)
    limits = runtime._candidate_budget
    for provider in ("jupiter", "jupiter", "dexscreener", "gecko"):
        limits.charge(provider)
    with pytest.raises(AttemptDenied, match="ORDINARY_ROLLING_LIMIT"):
        limits.charge("gemini")
    # Record a newly attributable veto while the position is open. Its metadata
    # request fits the next window. Then fail clock sync and sell independently.
    f.advance(60)
    f.token["audit"] = {"isSus": True}
    with pytest.raises(EvidenceSafetyRejected, match="UNSAFE:TOKEN_V2_IS_SUS"):
        await collect(runtime)
    f.synchronized = False
    f.market["priceNative"] = "0.03"
    # Exhaust the rolling ordinary limit again, including the veto token attempt.
    for provider in ("jupiter", "jupiter", "jupiter", "dexscreener", "dexscreener", "gecko", "rpc", "rpc"):
        limits.charge(provider)
    with pytest.raises(AttemptDenied, match="ORDINARY_ROLLING_LIMIT"):
        limits.charge("gemini")
    assert await independent.tick()
    assert independent.status == "EXIT_SETTLED"
    assert runtime.portfolio()["chart_positions"] == []
    assert runtime.portfolio()["sol_balance"] == pytest.approx(2.99973)
    [closed] = runtime.closed_trades()
    assert closed["pnl_sol"] == pytest.approx(-0.00027)
    assert float(runtime.candidate_session_pnl()) == pytest.approx(-0.00027)
    assert runtime._db._conn.execute(
        "SELECT provider, protection FROM adaptive_candidate_budget_events ORDER BY sequence",
    ).fetchall()[-2:] == [("dexscreener", True), ("jupiter", True)]
    assert all(call.url.host in {"api.mainnet.solana.com", "jupiter.invalid", "dexscreener.invalid"} for call in f.calls)


@pytest.mark.asyncio
async def test_copied_and_cross_session_receipts_cannot_register_approval(evidence_fixture):
    f = evidence_fixture
    runtime = f.start()
    forged = approval(at=f.now)
    with pytest.raises(AdaptiveRejected, match="COLLECTION_REQUIRED"):
        runtime.approve(forged)
    with pytest.raises(AdaptiveRejected, match="MISSING_OR_STALE"):
        await runtime.execute(buy(forged))
    approved = await collect(runtime)
    internal = runtime._approvals[MINT].safety_evidence
    with pytest.raises(AdaptiveRejected, match="COLLECTION_REQUIRED"):
        runtime.approve(approved.model_copy(), synthetic_safety=replace(internal.mint))
    with pytest.raises(AdaptiveRejected, match="MISSING_OR_STALE"):
        await runtime.execute(buy(approved.model_copy(update={"evidence_version": 2})))
    # A public approval is a detached value, even through Python model internals.
    approved.__dict__["price_native"] = 19
    assert runtime._approvals[MINT].evidence.price_native == 0.1
    runtime.close()
    next_runtime = f.start()
    with pytest.raises(AdaptiveRejected, match="COLLECTION_REQUIRED"):
        next_runtime.approve(approved)
    with pytest.raises(AdaptiveRejected, match="MISSING_OR_STALE"):
        await next_runtime.execute(buy(approved))


@pytest.mark.asyncio
@pytest.mark.parametrize(("source", "reason", "kind"), [
    ("token", "TOKEN_V2_IS_SUS", "current"),
    ("authority", "ACTIVE_MINT_OR_FREEZE_AUTHORITY", "current"),
    ("archive", "HISTORICAL_DANGER", "historical"),
    ("rugged", "HISTORICAL_RUGGED", "historical"),
])
async def test_affirmative_veto_survives_new_sessions(evidence_fixture, source, reason, kind):
    f = evidence_fixture
    first = f.start()
    if source == "token":
        f.token["audit"] = {"isSus": True}
    elif source == "authority":
        f.rpc["freeze_auth"] = 1
    else:
        f.historical(rugged=source == "rugged", level="danger" if source == "archive" else None)
    with pytest.raises(EvidenceSafetyRejected, match=f"UNSAFE:{reason}"):
        await collect(first)
    first.close()
    [(mint, persisted, _source, provenance, ref)] = stored(f)
    assert (mint, persisted, provenance) == (MINT, reason, kind) and ref
    for newer in ({"audit": {"isSus": False}}, {}, {"status": 503}):
        f.token = newer
        f.rpc.clear()
        f.historical(level=None)
        next_runtime = f.start()
        before = len(f.calls)
        with pytest.raises(EvidenceSafetyRejected, match=f"UNSAFE:{reason}"):
            await collect(next_runtime)
        assert len(f.calls) == before
        next_runtime.close()
    next_runtime = f.start()
    f.token.clear()
    assert (await collect(next_runtime, address(5), address(6))).mint == address(5)


@pytest.mark.asyncio
@pytest.mark.parametrize(("feed", "overrides", "reason"), [
    ("token", {"id": address(5), "audit": {"isSus": True}}, "TOKEN_V2_SCHEMA_OR_IDENTITY_INVALID"),
    ("token", {"audit": {"isSus": "true"}}, "TOKEN_V2_SCHEMA_OR_IDENTITY_INVALID"),
    ("token", {"decimals": None, "audit": {"isSus": True}}, "TOKEN_METADATA_INVALID"),
    ("rpc", {"owner": address(6), "mint_auth": 1}, "UNSUPPORTED_TOKEN_PROGRAM"),
    ("rpc", {"decimals": 5, "mint_auth": 1}, "MINT_DECIMALS_MISMATCH"),
    ("rpc", {"id": "wrong", "freeze_auth": 1}, "RPC_ENVELOPE_INVALID"),
    ("rpc", {"time": None}, "ESTIMATED_SLOT_TIME_INVALID"),
    ("market", {"quoteToken": {"address": address(5)}}, "PINNED_MARKET_SCHEMA_OR_IDENTITY_INVALID"),
    ("market", {"pairAddress": address(5)}, "PINNED_MARKET_SCHEMA_OR_IDENTITY_INVALID"),
    ("market", {"dexId": "other"}, "PINNED_MARKET_SCHEMA_OR_IDENTITY_INVALID"),
    ("market", {"liquidity": {"usd": 999}}, "MARKET_LIQUIDITY_UNAVAILABLE"),
])
async def test_malformed_or_mismatched_observations_never_latch(evidence_fixture, feed, overrides, reason):
    f = evidence_fixture
    runtime = f.start()
    getattr(f, feed).update(overrides)
    with pytest.raises(EvidenceSafetyRejected, match=reason):
        await collect(runtime)
    assert stored(f) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("timing", ["future", "stale", "unverified"])
async def test_invalid_clock_or_estimated_slot_age(evidence_fixture, timing):
    f = evidence_fixture
    runtime = f.start()
    if timing == "unverified":
        f.synchronized = False
        reason = "CLOCK_UNVERIFIED"
    else:
        f.rpc["time"] = int(f.now.timestamp()) + (3 if timing == "future" else -47)
        reason = "ESTIMATED_SLOT_TIME_INVALID"
    with pytest.raises(EvidenceSafetyRejected, match=reason):
        await collect(runtime)
    assert not runtime._approvals


@pytest.mark.asyncio
async def test_slot_floor_persists_across_owned_sessions_and_warn_is_context(evidence_fixture):
    f = evidence_fixture
    first = f.start()
    f.historical(level="warn")
    await collect(first)
    assert stored(f)[0][1] == "HISTORICAL_WARN"
    first.close()
    second = f.start()
    f.historical(mint=address(5))
    f.slot = 100
    with pytest.raises(EvidenceSafetyRejected, match="INVALID_CONTEXT_SLOT"):
        await collect(second)
    assert stored(f)[0][1] == "HISTORICAL_WARN"
    second.close()
    third = f.start()
    f.slot = 102
    approved = await collect(third)
    await third.execute(buy(approved))
    assert candidate_evidence(third, approved.order_id)["safety"]["historical_supplemental_status"] == "UNKNOWN"
    assert f.account_floors == [None, 101, 101]


@pytest.mark.asyncio
async def test_veto_arriving_while_quote_in_flight_prevents_atomic_buy(evidence_fixture):
    f = evidence_fixture
    runtime = f.start()
    approved = await collect(runtime)
    started, release = asyncio.Event(), asyncio.Event()
    f.block = ("/swap/v2/order", started, release)
    task = asyncio.create_task(runtime.execute(buy(approved)))
    await asyncio.wait_for(started.wait(), 2)
    f.token["audit"] = {"isSus": True}
    with pytest.raises(EvidenceSafetyRejected, match="TOKEN_V2_IS_SUS"):
        await collect(runtime)
    release.set()
    with pytest.raises(AdaptiveRejected, match="SUPERSEDED"):
        await task
    assert runtime.portfolio()["sol_balance"] == 3
    assert runtime._db._conn.execute("SELECT count(*) FROM adaptive_fills").fetchone() == (0,)
    assert stored(f)[0][1] == "TOKEN_V2_IS_SUS"


@pytest.mark.asyncio
async def test_collection_cancellation_keeps_durable_pending_gate(evidence_fixture):
    f = evidence_fixture
    runtime = f.start()
    started, release = asyncio.Event(), asyncio.Event()
    f.block = ("/tokens/v2/search", started, release)
    task = asyncio.create_task(collect(runtime))
    await asyncio.wait_for(started.wait(), 2)
    with pytest.raises(EvidenceSafetyRejected, match="COLLECTION_PENDING"):
        await collect(runtime, address(5), address(6))
    with pytest.raises(SafetyStoreRejected, match="STORE_UNAVAILABLE"):
        f.start()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    runtime.close()
    second = f.start()
    with pytest.raises(EvidenceSafetyRejected, match="COLLECTION_PENDING"):
        await collect(second)


@pytest.mark.asyncio
async def test_adverse_write_failure_keeps_pending_across_new_sessions(evidence_fixture, monkeypatch):
    f = evidence_fixture
    runtime = f.start()
    f.token["audit"] = {"isSus": True}

    def fail(*_args):
        raise SafetyStoreRejected("SAFETY_STORE_WRITE_FAILED")

    monkeypatch.setattr(runtime._safety_store, "record", fail)
    with pytest.raises(EvidenceSafetyRejected, match="STORE_WRITE_FAILED"):
        await collect(runtime)
    runtime.close()
    second = f.start()
    with pytest.raises(EvidenceSafetyRejected, match="COLLECTION_PENDING"):
        await collect(second)


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "reason"), [
    ("quote", "STALE_CANDIDATE_QUOTE"),
    ("provider_expiry", "EXPIRED_CANDIDATE_QUOTE"),
    ("approval_and_mark", "EVIDENCE_APPROVAL_OR_MARK_STALE"),
    ("reserve", "INSUFFICIENT_PROTECTION_RESERVE"),
    ("discontinuity", "CLOCK_DISCONTINUITY"),
    ("vanished_store", "SAFETY_STORE_UNAVAILABLE"),
])
async def test_final_settlement_guard_rechecks_clocks_and_store(evidence_fixture, monkeypatch, mode, reason):
    f = evidence_fixture
    runtime = f.start()
    approved = await collect(runtime)
    if mode == "provider_expiry":
        f.quote["expireAt"] = (f.now + timedelta(seconds=1)).isoformat()
    state = runtime._db.get_state
    quote_path = "/swap/v2/order"

    def advance_under_lock(*args, **kwargs):
        if f.calls[-1].url.path == quote_path:
            if mode == "discontinuity":
                f.mono += 1
            elif mode == "vanished_store":
                (f.directory / "safety.sqlite").rename(f.directory / "moved.sqlite")
            elif mode == "reserve":
                runtime._candidate_budget.charge("jupiter", protection=True)
            else:
                f.advance({"provider_expiry": 1, "quote": 5.01, "approval_and_mark": 16}[mode])
        return state(*args, **kwargs)

    monkeypatch.setattr(runtime._db, "get_state", advance_under_lock)
    with pytest.raises((EvidenceSafetyRejected, CandidateQuoteRejected, AdaptiveRejected), match=reason):
        await runtime.execute(buy(approved))
    assert runtime._db._conn.execute("SELECT count(*) FROM adaptive_fills").fetchone() == (0,)
    assert state()["sol_balance"] == 3
    if mode == "discontinuity":
        assert not runtime._approvals


@pytest.mark.asyncio
async def test_exit_only_recovery_works_without_safety_store_or_synchronized_flag(evidence_fixture):
    f = evidence_fixture
    runtime = f.start()
    approved = await collect(runtime)
    await runtime.execute(buy(approved))
    [position] = runtime.portfolio()["chart_positions"]
    runtime.close()
    (f.directory / "safety.sqlite").rename(f.directory / "moved.sqlite")
    with pytest.raises(SafetyStoreRejected, match="STORE_UNAVAILABLE"):
        f.start()
    f.synchronized = False
    f.advance(15)
    resumed = f.start(session=0, resume=True)
    assert resumed._candidate_budget.profile == EVIDENCE_PROFILE
    with pytest.raises(AdaptiveRejected, match="RECOVERY_EXIT_ONLY"):
        await collect(resumed)
    with pytest.raises(AdaptiveRejected, match="ORDER_ALREADY_SETTLED"):
        await resumed.execute(buy(approved))
    await resumed.execute(sell(position))
    assert resumed.portfolio()["sol_balance"] == pytest.approx(2.99973)
    resumed.close()
    assert f.start(session=0, resume=True).portfolio()["chart_positions"] == []


def test_missing_corrupt_and_wrong_owner_store_gate_entry(evidence_fixture):
    f = evidence_fixture
    with pytest.raises(SafetyStoreRejected, match="STORE_UNAVAILABLE"):
        f.start(owner=uuid4())
    path = f.directory / "safety.sqlite"
    path.write_bytes(b"corrupt")
    with pytest.raises(SafetyStoreRejected, match="STORE_UNAVAILABLE"):
        f.start()
    assert path.read_bytes() == b"corrupt"


def test_semantically_edited_store_and_wrong_runtime_profile_are_rejected(evidence_fixture):
    f = evidence_fixture
    runtime = f.start()
    runtime.close()
    config, db = f.sessions[0]
    with pytest.raises(ValueError, match="ownership or profile"):
        AdaptivePaperRuntime(
            config, db, handler=f, clock=lambda: f.now, monotonic_clock=lambda: f.mono,
            resume=True, synthetic_resume=True,
        )
    with closing(sqlite3.connect(f.directory / "safety.sqlite")) as conn, conn:
        conn.execute("UPDATE ownership SET floor = '96'")
    with pytest.raises(SafetyStoreRejected, match="STORE_UNAVAILABLE"):
        f.start()
    with pytest.raises(AttemptDenied, match="INVALID_CANDIDATE_JOURNAL_HEAD"):
        resumed = f.start(session=0, resume=True)
        CandidateBudget(
            lambda: f.mono, wall_clock=lambda: f.now, connection=resumed._db._conn,
            resume=True, profile=SYNTHETIC_PROFILE,
        )


@pytest.mark.asyncio
async def test_freshness_sample_follows_durable_storage_at_final_settlement(evidence_fixture, monkeypatch):
    f = evidence_fixture
    runtime = f.start()
    approved = await collect(runtime)
    ready_floor = runtime._safety_store.ready_floor
    after_quote = 0

    def slow_final_read():
        nonlocal after_quote
        result = ready_floor()
        if f.calls[-1].url.path == "/swap/v2/order":
            after_quote += 1
            if after_quote == 2:
                f.advance(5.01)
        return result

    monkeypatch.setattr(runtime._safety_store, "ready_floor", slow_final_read)
    with pytest.raises(CandidateQuoteRejected, match="STALE_CANDIDATE_QUOTE"):
        await runtime.execute(buy(approved))
    assert runtime.portfolio()["sol_balance"] == 3
