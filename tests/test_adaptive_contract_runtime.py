import asyncio
from datetime import datetime
import json
from uuid import uuid4

import duckdb
import httpx
import pytest

from adaptive_budget import AttemptDenied, CandidateBudget, EVIDENCE_PROFILE
from adaptive_candidate_runner import EvidenceCandidateRunner
from adaptive_contract_transport import FixtureContractTransport, FixtureKeys, FixtureTransportRejected, RPC_ORIGIN
from adaptive_evidence_safety import EvidenceSafetyRejected
from adaptive_paper import AdaptiveRejected
from adaptive_runner import ENTRY, RunnerPolicy
from config import SOL_MINT
from db import utc_now
from tests.test_adaptive_evidence_safety import EvidenceFixture, setup, stored
from tests.test_adaptive_paper import MINT, POOL, address

KEYS = FixtureKeys("fixture-TestJupiter", "fixture-TestGemini")


def policy(**overrides):
    return RunnerPolicy(**({
        "capacity": 4, "residence_seconds": 180.0, "discovery_batch": 4, "source_batch": 4,
        "queue_size": 4, "ai_workers": 1, "monitor_workers": 1, "preview_workers": 1,
        "history_size": 120, "request_window": 60.0, "discovery_requests": 5,
        "monitor_requests": 5, "preview_requests": 5, "entry_requests": 5, "exit_requests": 5,
        "model_requests": 5, "request_timeout": 3.0, "model_timeout": 3.0, "discovery_interval": 60.0,
        "monitor_interval": 5.0, "retry_interval": 1.0, "max_retry_interval": 60.0,
        "evidence_age": 15.0, "min_liquidity_usd": 1000.0, "material_change_fraction": 0.1,
        "hard_loss_fraction": 0.1, "tightened_loss_fraction": 0.05, "liquidity_drop_fraction": 0.5,
        "sell_pressure_fraction": 0.8, "min_flow_count": 10, "adverse_confirmations": 2,
    } | overrides))


class ContractFixture(EvidenceFixture):
    def __init__(self, tmp_path, create):
        super().__init__(tmp_path, create)
        self.now = self.now.replace(microsecond=0)
        self.contract_calls = []
        self.decision = "ENTER"
        self.wrong_key = False
        self.model_delay = 0
        self.model_stall = None
        self.exit_status = 200
        self.protection_mark = "0.03"
        self.gecko_quote_mint = SOL_MINT
        self.decision_key = None
        self.model_context = None

    def start(self, **overrides):
        return super().start(**({"fixture_keys": KEYS} | overrides))

    async def __call__(self, request):
        self.contract_calls.append(request)
        host = request.url.host
        path = request.url.path
        assert request.url.scheme == "https"
        assert request.headers.get("x-api-key") == (KEYS.jupiter if host == "api.jup.ag" else None)
        assert request.headers.get("x-goog-api-key") == (
            KEYS.gemini if host == "generativelanguage.googleapis.com" else None
        )
        assert "cookie" not in request.headers and "authorization" not in request.headers
        assert request.headers["Accept-Encoding"] == "identity"
        # Every request arrives only after its journal row has committed.
        runtime = self.runtimes[-1]
        assert runtime._db._conn.execute(
            "SELECT count(*) FROM adaptive_candidate_budget_events WHERE protection IS NOT NULL",
        ).fetchone()[0] >= len(self.contract_calls)
        self.advance(0.1)
        if host == "api.geckoterminal.com":
            assert request.method == "GET" and request.content == b""
            assert str(request.url) == (
                "https://api.geckoterminal.com/api/v2/networks/solana/trending_pools?include=base_token"
            )
            return httpx.Response(200, json={
                "included": [{"type": "token", "id": f"solana_{MINT}", "attributes": {"address": MINT}}],
                "data": [{"type": "pool", "id": f"solana_{POOL}", "attributes": {"address": POOL},
                          "relationships": {
                              "base_token": {"data": {"id": f"solana_{MINT}"}},
                              "quote_token": {"data": {"id": f"solana_{self.gecko_quote_mint}"}},
                              "dex": {"data": {"id": "raydium"}},
                          }}],
            })
        if host == "generativelanguage.googleapis.com":
            assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/decisions"
            assert request.method == "POST" and request.headers["Content-Type"] == "application/json"
            body = json.loads(request.content)
            assert set(body) == {"model", "input", "questions"} and body["model"] == "gemini-decision-1"
            [key] = body["questions"]
            context = json.loads(body["input"])
            self.decision_key, self.model_context = key, context
            assert key == "entry_" + context["collection_id"].replace("-", "")
            assert set(body["questions"][key]["criteria"]) == set(ENTRY)
            assert all(secret not in body["input"] for secret in (KEYS.jupiter, KEYS.gemini))
            assert context["context_slot"] == self.slot and context["safety_status"] == "VALID_BOUNDED"
            assert context["observation_source"] == "offline_real_contract_fixture"
            if self.model_stall is not None:
                started, release = self.model_stall
                started.set()
                await release.wait()
            self.advance(self.model_delay)
            return httpx.Response(200, json={"answers": {
                f"entry_{uuid4().hex}" if self.wrong_key else key: {
                    "type": "choice", "choice": self.decision, "confidence": 0.01,
                    "probabilities": {label: 0.25 for label in ENTRY},
                },
            }})
        if host == "api.dexscreener.com":
            assert path.startswith("/latest/dex/pairs/solana/") and not request.url.query
            assert request.method == "GET"
            converted = httpx.Request("GET", request.url.copy_with(host="dexscreener.invalid"), headers=request.headers)
            reply = await super().__call__(converted)
            if "X-Chibi-Fixture-Request-ID" not in request.headers:
                data = json.loads(reply.content)
                data["pairs"][0]["priceNative"] = self.protection_mark
                return httpx.Response(200, json=data)
            return reply
        if host == "api.jup.ag":
            assert path in {"/tokens/v2/search", "/swap/v2/order"} and request.method == "GET"
            if path == "/swap/v2/order" and request.url.params["outputMint"] == SOL_MINT and self.exit_status != 200:
                return httpx.Response(self.exit_status)
            converted = httpx.Request("GET", request.url.copy_with(host="jupiter.invalid"), headers=request.headers)
            return await super().__call__(converted)
        assert str(request.url) == RPC_ORIGIN
        return await super().__call__(request)


@pytest.fixture
def contract_fixture(tmp_path, setup):
    f = ContractFixture(tmp_path, setup[0])
    yield f
    for runtime in reversed(f.runtimes):
        runtime.close()


def attempts(runtime):
    return runtime._db._conn.execute(
        "SELECT provider, protection FROM adaptive_candidate_budget_events "
        "WHERE protection IS NOT NULL ORDER BY sequence",
    ).fetchall()


@pytest.mark.asyncio
async def test_autonomous_fixed_contract_lifecycle_reconciles_without_manual_approval_or_orders(contract_fixture):
    f = contract_fixture
    runtime = f.start()
    runner = EvidenceCandidateRunner(runtime, policy=policy())
    task = asyncio.create_task(runner.run())
    try:
        async with asyncio.timeout(12):
            while not any(event.status == "BUY_SETTLED" for event in runner.events):
                await asyncio.sleep(0.025)
            while runner.protection.status != "EXIT_SETTLED":
                await asyncio.sleep(0.025)
            f.advance(960)
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert [event.status for event in runner.events if event.mint == MINT] == [
        "DISCOVERED", "ENTER", "APPROVED", "BUY_SETTLED",
    ]
    records = runtime._db._conn.execute("SELECT side, quote FROM adaptive_fills ORDER BY rowid").fetchall()
    assert [side for side, _ in records] == ["BUY", "SELL"]
    entry, exit_ = [json.loads(raw) for _, raw in records]
    assert entry["transport_provenance"] == exit_["transport_provenance"] == "fixed_endpoint_offline_fixture"
    assert entry["lifecycle_id"] == exit_["lifecycle_id"] and exit_["safety"] is None
    safety = entry["safety"]
    assert safety["decision"] == "ENTER" and safety["decision_key"] == f.decision_key
    assert safety["evidence_version"] == f.model_context["version"] == 1
    assert safety["collection_id"] == f.model_context["collection_id"]
    assert safety["context_slot"] == 101 and entry["simulated_output"] == 997_500
    assert (safety["approval_monotonic"] - safety["account_request_started_monotonic"]) == pytest.approx(0.4)
    assert (safety["approval_monotonic"] - safety["market_request_started_monotonic"]) == pytest.approx(0.2)
    [opened] = runtime._db._conn.execute("SELECT opened_at FROM trades WHERE side = 'BUY'").fetchone()
    settled = datetime.fromisoformat(opened) if isinstance(opened, str) else opened
    assert (settled - datetime.fromisoformat(entry["requested_at"])).total_seconds() == pytest.approx(0.1)
    assert (settled - datetime.fromisoformat(safety["estimated_block_time"])).total_seconds() == pytest.approx(1.7)
    assert exit_["input_atomic"] == 997_500 and exit_["simulated_output"] == 99_750_000
    assert entry["assumed_network_fee_sol"] == exit_["assumed_network_fee_sol"] == 0.00001
    assert runtime.portfolio()["chart_positions"] == []
    assert runtime.portfolio()["sol_balance"] == pytest.approx(2.99973)
    [closed] = runtime.closed_trades()
    assert closed["pnl_sol"] == pytest.approx(-0.00027)
    assert float(runtime.candidate_session_pnl()) == pytest.approx(-0.00027)
    assert len(f.contract_calls) == 9
    assert attempts(runtime) == [
        ("gecko", False), ("jupiter", False), ("rpc", False), ("rpc", False), ("dexscreener", False),
        ("gemini", False), ("jupiter", False), ("dexscreener", True), ("jupiter", True),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("variant", "reason"), [
    ("wrong_key", "GEMINI_DECISION_UNAVAILABLE"),
    ("stale", "EVIDENCE_APPROVAL_OR_MARK_STALE"),
    ("bad_quote", "TRANSACTION_OR_ERROR_IN_QUOTE"),
    ("bad_pool", "PINNED_MARKET_SCHEMA_OR_IDENTITY_INVALID"),
    ("bad_gecko", None),
    ("active", "ACTIVE_MINT_OR_FREEZE_AUTHORITY"),
])
async def test_model_cannot_bypass_evidence_or_quote_and_failed_enter_is_one_shot(contract_fixture, variant, reason):
    f = contract_fixture
    runtime = f.start()
    runner = EvidenceCandidateRunner(runtime, policy=policy())
    if variant == "wrong_key":
        f.wrong_key = True
    elif variant == "stale":
        f.model_delay = 16
    elif variant == "bad_quote":
        f.quote["transaction"] = "fixture-forbidden"
    elif variant == "bad_pool":
        f.market["dexId"] = "other"
    elif variant == "bad_gecko":
        f.gecko_quote_mint = address(9)
    else:
        f.rpc["mint_auth"] = 1
    await runner.entry_once()
    assert runtime.portfolio()["sol_balance"] == 3.0
    assert not runtime._pending_assessments and not runtime._approvals
    events = runner.events
    if reason is None:
        assert not events
    else:
        assert events[-1].reason == reason
    if variant in ("stale", "bad_quote"):
        assert events[-1].status == "BUY_BLOCKED"
        assert MINT in runner._enter_attempted
        f.advance(61)
        first = len([call for call in f.contract_calls if call.url.path.endswith("/decisions")])
        await runner.entry_once()
        assert len([call for call in f.contract_calls if call.url.path.endswith("/decisions")]) == first == 1
    if variant == "active":
        assert stored(f)[0][1] == "ACTIVE_MINT_OR_FREEZE_AUTHORITY"
        assert not any(call.url.path.endswith("/decisions") for call in f.contract_calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["WATCH", "PASS", "INSUFFICIENT_EVIDENCE"])
async def test_non_enter_never_registers_approval_or_dispatches_buy(contract_fixture, decision):
    f = contract_fixture
    f.decision = decision
    runtime = f.start()
    runner = EvidenceCandidateRunner(runtime, policy=policy())
    await runner.entry_once()
    assert runner.events[-1].status == decision
    assert not runtime._approvals and not runtime._pending_assessments
    assert not any(call.url.path.endswith("/order") for call in f.contract_calls)


@pytest.mark.asyncio
async def test_reserved_protection_settles_while_model_is_stalled_and_ordinary_rolling_is_full(contract_fixture):
    f = contract_fixture
    runtime = f.start()
    runner = EvidenceCandidateRunner(runtime, policy=policy())
    await runner.entry_once()
    f.advance(60)
    # Stress the shared transport while the normal runner's occupied slot prevents a second entry.
    ticket, version, _ = await runtime._collect_for_assessment(mint=address(5), pool=address(6), dex="raydium")
    started, release = asyncio.Event(), asyncio.Event()
    f.model_stall = started, release
    task = asyncio.create_task(runtime._request_assessment(address(5), ticket, version))
    try:
        await asyncio.wait_for(started.wait(), 1)
        for provider in ("gecko", "jupiter", "jupiter", "jupiter"):
            runtime._candidate_budget.charge(provider)
        with pytest.raises(AttemptDenied, match="ORDINARY_ROLLING_LIMIT"):
            runtime._candidate_budget.charge("dexscreener")
        assert not task.done()
        assert await runner.protection.tick()
        assert runner.protection.status == "EXIT_SETTLED"
        assert not task.done()
        assert attempts(runtime)[-2:] == [("dexscreener", True), ("jupiter", True)]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        runtime._discard_assessment(address(5), ticket)


@pytest.mark.asyncio
async def test_recovered_contract_session_exits_with_fresh_quote_and_no_adverse_store(contract_fixture):
    f = contract_fixture
    runtime = f.start()
    runner = EvidenceCandidateRunner(runtime, policy=policy())
    await runner.entry_once()
    runtime.close()
    (f.directory / "safety.sqlite").rename(f.directory / "moved.sqlite")
    f.advance(15)
    f.synchronized = False
    recovered = f.start(resume=True, session=0)
    resumed_runner = EvidenceCandidateRunner(recovered, policy=policy())
    await resumed_runner.entry_once()
    assert resumed_runner.events[-1].reason == "CANDIDATE_RECOVERY_EXIT_ONLY"
    assert await resumed_runner.protection.tick()
    assert resumed_runner.protection.status == "EXIT_SETTLED"
    assert recovered.portfolio()["sol_balance"] == pytest.approx(2.99973)
    assert attempts(recovered)[-2:] == [("dexscreener", True), ("jupiter", True)]
    assert [call.url.path for call in f.contract_calls[-2:]] == [
        f"/latest/dex/pairs/solana/{POOL}", "/swap/v2/order",
    ]


@pytest.mark.asyncio
async def test_shutdown_retains_unresolved_intent_and_stops_at_cutoff(contract_fixture):
    f = contract_fixture
    runtime = f.start()
    runner = EvidenceCandidateRunner(runtime, policy=policy())
    await runner.entry_once()
    f.advance(900)
    f.exit_status = 503
    assert await runner.protection.tick()
    assert runner.protection.status == "EXIT_UNAVAILABLE"
    assert runtime._pending_candidate_exit()[4] == "SESSION_SHUTDOWN"
    f.advance(60)
    count = len(f.contract_calls)
    assert not await runner.protection.tick()
    assert runner.protection.status == "UNRESOLVED_AT_SHUTDOWN"
    assert runtime.portfolio()["chart_positions"] and len(f.contract_calls) == count


@pytest.mark.asyncio
async def test_market_fixture_requires_a_keyed_enter_even_with_owned_current_evidence(contract_fixture):
    f = contract_fixture
    runtime = f.start()
    with pytest.raises(AdaptiveRejected, match="KEYED_ASSESSMENT_REQUIRED"):
        await runtime.collect_and_approve(mint=MINT, pool=POOL, dex="raydium")
    ticket, version, _ = await runtime._collect_for_assessment(mint=MINT, pool=POOL, dex="raydium")
    with pytest.raises(AdaptiveRejected, match="KEYED_ENTER_REQUIRED"):
        runtime._approve_assessment(MINT, ticket, version)
    with pytest.raises(AdaptiveRejected, match="ASSESSMENT_SUPERSEDED"):
        runtime._approve_assessment(MINT, uuid4(), version)
    assert not runtime._approvals


@pytest.mark.asyncio
async def test_exact_veto_and_slot_floor_survive_successive_contract_sessions(contract_fixture):
    f = contract_fixture
    first = f.start()
    f.decision = "PASS"
    await EvidenceCandidateRunner(first, policy=policy()).entry_once()
    first.close()
    f.contract_calls.clear()
    second = f.start()
    f.slot = 102
    f.token["audit"] = {"isSus": True}
    await EvidenceCandidateRunner(second, policy=policy()).entry_once()
    assert stored(f)[0][1] == "TOKEN_V2_IS_SUS"
    second.close()
    f.contract_calls.clear()
    third = f.start()
    f.token.clear()
    runner = EvidenceCandidateRunner(third, policy=policy())
    await runner.entry_once()
    assert runner.events[-1].reason == "TOKEN_V2_IS_SUS" and len(f.contract_calls) == 1
    await third._collect_for_assessment(mint=address(5), pool=address(6), dex="raydium")
    assert f.account_floors == [None, 101]


@pytest.mark.asyncio
@pytest.mark.parametrize(("variant", "code"), [
    ("duplicate", "FIXTURE_DUPLICATE_KEY"), ("nan", "FIXTURE_NONSTANDARD_NUMBER"),
    ("inf", "FIXTURE_NONSTANDARD_NUMBER"), ("syntax", "FIXTURE_JSON_SYNTAX"),
    ("encoding", "FIXTURE_ENCODING_INVALID"), ("large", "FIXTURE_BODY_LIMIT"),
    ("redirect", "FIXTURE_REDIRECT_DENIED"), ("rate", "FIXTURE_RATE_LIMITED"),
    ("timeout", "FIXTURE_TIMEOUT"), ("compressed", "FIXTURE_CONTENT_ENCODING_UNSUPPORTED"),
    ("http", "FIXTURE_HTTP_UNAVAILABLE"), ("exception", "FIXTURE_TRANSPORT_UNAVAILABLE"),
])
async def test_fixed_boundary_consumes_one_charged_attempt_and_returns_sanitized_failure(variant, code):
    calls = []
    async def handler(request):
        calls.append(request)
        if variant == "timeout":
            await asyncio.Event().wait()
        if variant == "exception":
            raise httpx.ConnectError(KEYS.jupiter)
        return {
            "duplicate": httpx.Response(200, content=b'{"x":1,"x":2}'),
            "nan": httpx.Response(200, content=b'[NaN]'),
            "inf": httpx.Response(200, content=b'[1e1000]'),
            "syntax": httpx.Response(200, content=b'{{'),
            "encoding": httpx.Response(200, content=b'["\xff"]'),
            "large": httpx.Response(200, content=b' ' * (128 * 1024 + 1)),
            "redirect": httpx.Response(302, headers={"Location": "https://unapproved.invalid/" + KEYS.jupiter}),
            "rate": httpx.Response(429, headers={"Retry-After": "31"}),
            "compressed": httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"")),
            "http": httpx.Response(503, text=KEYS.jupiter),
        }[variant]

    now = utc_now()
    with duckdb.connect() as conn:
        budget = CandidateBudget(lambda: 0, wall_clock=lambda: now, connection=conn, profile=EVIDENCE_PROFILE)
        transport = FixtureContractTransport(handler, KEYS)
        with pytest.raises(FixtureTransportRejected, match=f"^{code}$") as raised:
            await transport.request(budget, lambda: now, "token_search", params={"query": MINT})
        assert KEYS.jupiter not in str(raised.value) and KEYS.jupiter not in repr(KEYS)
        assert conn.execute(
            "SELECT provider, protection FROM adaptive_candidate_budget_events ORDER BY sequence",
        ).fetchall() == ([("jupiter", False), ("jupiter", None)] if variant == "rate" else [("jupiter", False)])
        assert len(calls) == 1


@pytest.mark.asyncio
async def test_no_live_transport_wallet_taker_write_route_or_unpaired_block_time():
    with pytest.raises(ValueError, match="FIXTURE_KEYS"):
        FixtureKeys("an-actual-key-shape", KEYS.gemini)
    async with httpx.AsyncHTTPTransport() as live_transport:
        with pytest.raises(TypeError, match="OFFLINE_PROVIDER_FIXTURE_REQUIRED"):
            FixtureContractTransport(live_transport, KEYS)
    with pytest.raises(TypeError, match="OFFLINE_PROVIDER_FIXTURE_REQUIRED"):
        FixtureContractTransport(httpx.MockTransport(lambda _: None), KEYS)

    async def handler(_):
        pytest.fail("Rejected requests must never reach fixture I/O")

    now = utc_now()
    with duckdb.connect() as conn:
        budget = CandidateBudget(lambda: 0, wall_clock=lambda: now, connection=conn, profile=EVIDENCE_PROFILE)
        transport = FixtureContractTransport(handler, KEYS)
        req = uuid4()
        payload = lambda method, params: json.dumps({
            "jsonrpc": "2.0", "id": str(req), "method": method, "params": params,
        }).encode()
        denied = [
            ("https://unapproved.invalid/", {"params": {}}),
            ("execute", {"params": {}}),
            ("rugcheck", {"params": {}}),
            ("order", {"params": {"inputMint": SOL_MINT, "outputMint": MINT, "amount": "1000", "taker": POOL}}),
            ("pinned_market", {"params": {}, "pool": "../invalid"}),
            ("token_search", {"params": {"query": [MINT, POOL]}}),
            ("rpc", {"params": {}, "body": payload("sendTransaction", ["opaque"]), "request_id": req}),
            ("rpc", {"params": {}, "body": payload("getBlockTime", [101]), "request_id": req}),
            ("rpc", {"params": {}, "body": payload("getAccountInfo", [MINT, {
                "commitment": "processed", "encoding": "base64",
            }]), "request_id": req}),
        ]
        for endpoint, args in denied:
            with pytest.raises(FixtureTransportRejected, match="OUT_OF_SCOPE|CONTEXT_MISMATCH"):
                await transport.request(budget, lambda: now, endpoint, **args)
        assert conn.execute("SELECT count(*) FROM adaptive_candidate_budget_events").fetchone() == (0,)


@pytest.mark.asyncio
async def test_superseded_keyed_enter_during_new_exact_mint_veto_remains_unfilled(contract_fixture):
    f = contract_fixture
    runtime = f.start()
    runner = EvidenceCandidateRunner(runtime, policy=policy())
    started, release = asyncio.Event(), asyncio.Event()
    f.model_stall = started, release
    task = asyncio.create_task(runner.entry_once())
    try:
        await asyncio.wait_for(started.wait(), 1)
        f.token["audit"] = {"isSus": True}
        with pytest.raises(EvidenceSafetyRejected, match="UNSAFE:TOKEN_V2_IS_SUS"):
            await runtime._collect_for_assessment(mint=MINT, pool=POOL, dex="raydium")
        release.set()
        await task
        assert runner.events[-1].status == "BUY_BLOCKED" and runner.events[-1].reason == "ASSESSMENT_SUPERSEDED"
        assert runtime.portfolio()["sol_balance"] == 3.0 and not runtime._approvals
        assert not any(call.url.path.endswith("/order") for call in f.contract_calls)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_rpc_time_request_is_one_shot_for_the_exact_slot_and_session():
    calls = []

    async def handler(request):
        payload = json.loads(request.content)
        calls.append(payload["method"])
        result = {"context": {"slot": 101}} if len(calls) == 1 else 1
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})

    now = utc_now()
    clock = lambda: now
    transport = FixtureContractTransport(handler, KEYS)
    with duckdb.connect() as conn, duckdb.connect() as other_conn:
        def budget(connection):
            return CandidateBudget(lambda: 0, wall_clock=clock, connection=connection, profile=EVIDENCE_PROFILE)

        owner, foreign = budget(conn), budget(other_conn)

        async def request(limits, method, params, account_id=None):
            ref = uuid4()
            await transport.request(
                limits, clock, "rpc", params={}, request_id=ref, account_request_id=account_id,
                body=json.dumps({"jsonrpc": "2.0", "id": str(ref), "method": method, "params": params}).encode(),
            )
            return ref

        account = await request(owner, "getAccountInfo", [MINT, {"encoding": "base64", "commitment": "finalized"}])
        with pytest.raises(FixtureTransportRejected, match="RPC_CONTEXT_MISMATCH"):
            await request(foreign, "getBlockTime", [101], account)
        await request(owner, "getBlockTime", [101], account)
        with pytest.raises(FixtureTransportRejected, match="RPC_CONTEXT_MISMATCH"):
            await request(owner, "getBlockTime", [101], account)
        assert calls == ["getAccountInfo", "getBlockTime"]
