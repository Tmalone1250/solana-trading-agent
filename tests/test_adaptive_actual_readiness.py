import asyncio
from contextlib import closing
import ctypes
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
import json
import ssl

import duckdb
import httpx
import pytest

import adaptive_contract_transport as contracts
import adaptive_linux_clock as linux_clock
from adaptive_actual_paper import ActualPaperPlan, main, prepare_runtime
from adaptive_adverse_store import AdverseStore, SafetyStoreRejected
from adaptive_budget import ACTUAL_PROFILE, EVIDENCE_PROFILE, AttemptDenied, CandidateBudget
from adaptive_candidate_runner import EvidenceCandidateRunner
from adaptive_candidate_session import EvidenceCandidateSession
from adaptive_contract_transport import ActualActivationDenied, ActualContractTransport, ActualProviderCredentials
from adaptive_mint_evidence import MintEvidenceRejected
from adaptive_paper import ActualPaperRuntime
from adaptive_telemetry import PATH, create_adaptive_telemetry_app
from db import utc_now
from tests.test_adaptive_contract_runtime import KEYS, contract_fixture, policy, setup
from tests.test_adaptive_paper import MINT, POOL

OFFLINE_CREDENTIALS = ActualProviderCredentials("offlineTestJupiterKey_0001", "offlineTestGeminiKey_0002")
OPENING = datetime(2026, 12, 1, 17, 52, tzinfo=timezone.utc)
START_BEFORE = datetime(2026, 12, 1, 17, 54, tzinfo=timezone.utc)
STOP_AT = datetime(2026, 12, 1, 18, 10, 15, tzinfo=timezone.utc)


def freeze_actual_gate(monkeypatch, instant):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz):
            assert tz is timezone.utc
            return instant

    monkeypatch.setattr(contracts, "datetime", FrozenDateTime)


@pytest.mark.parametrize("instant", [OPENING, START_BEFORE, STOP_AT - timedelta(microseconds=1)])
def test_actual_gate_pins_one_grant_and_allows_running_protection_until_stop(monkeypatch, instant):
    freeze_actual_gate(monkeypatch, instant)
    assert contracts._require_actual_activation() == contracts.ActualSessionGrant(
        owner=UUID("64f94b8a-8b67-4180-a767-4c4b5c5d45f8"),
        session_id=UUID("70aa0fed-bedb-4d58-9432-069df8da5a65"),
        plan_digest="29aeaf5fc27c062e31de4efd8e5d239089ea7fb0e3bbfc428413099eee707a57",
        profile_digest="0a2437130c775512305851bacf74b4120ee288865cc430bf00744f422c0b76dd",
        session_db=(
            "/home/tmalone1250/.chibi/sessions/70aa0fed-bedb-4d58-9432-069df8da5a65/"
            "session.actual-paper.adaptive.duckdb"
        ),
        startup="new", start_before=START_BEFORE, stop_at=STOP_AT,
    )


@pytest.mark.parametrize("instant", [OPENING - timedelta(microseconds=1), STOP_AT])
def test_actual_activation_fails_before_configuration_credentials_storage_or_client(tmp_path, monkeypatch, instant):
    freeze_actual_gate(monkeypatch, instant)

    def unexpected(*args, **kwargs):
        pytest.fail("Activation must be denied before side effects")

    monkeypatch.setattr(contracts.httpx, "AsyncHTTPTransport", unexpected)
    with pytest.raises(ActualActivationDenied, match="ACTUAL_PAPER_ACTIVATION_DISABLED"):
        ActualContractTransport(OFFLINE_CREDENTIALS)
    with pytest.raises(ActualActivationDenied):
        ActualPaperRuntime(None, None, credentials=None, safety_directory=None, owner=None, min_liquidity_usd=None)
    with pytest.raises(ActualActivationDenied):
        prepare_runtime(None, None)
    for credential_args in (["--prompt-credentials"], ["--credentials-file", str(tmp_path / "never-read")]):
        with pytest.raises(SystemExit) as denied:
            main(["--start", str(tmp_path / "never-read.actual-paper.json"), "--session-mode", "new", *credential_args])
        assert denied.value.code == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_closed_actual_adapter_even_if_objects_are_allocated_without_constructor(monkeypatch):
    freeze_actual_gate(monkeypatch, OPENING - timedelta(microseconds=1))
    transport = object.__new__(ActualContractTransport)
    with pytest.raises(ActualActivationDenied):
        await transport.request(None, None, "order", params={})
    with pytest.raises(ActualActivationDenied):
        transport._client()
    with pytest.raises(ActualActivationDenied):
        object.__new__(ActualPaperRuntime)._data_mode()


def test_actual_and_fixture_credential_types_and_store_identities_do_not_mix(tmp_path):
    with pytest.raises(ValueError, match="SCOPED_PROVIDER_CREDENTIALS"):
        ActualProviderCredentials(KEYS.jupiter, KEYS.gemini)
    assert OFFLINE_CREDENTIALS.jupiter not in repr(OFFLINE_CREDENTIALS)
    directory = tmp_path / "example.actual-safety"
    owner = AdverseStore.provision(directory, profile=ACTUAL_PROFILE)
    with pytest.raises(SafetyStoreRejected, match="STORE_UNAVAILABLE"):
        AdverseStore(directory, owner, profile=EVIDENCE_PROFILE)
    store = AdverseStore(directory, owner, profile=ACTUAL_PROFILE)
    store.close()
    journal = tmp_path / "test.duckdb"
    now = utc_now()
    with closing(duckdb.connect(str(journal))) as connection:
        CandidateBudget(lambda: 0, wall_clock=lambda: now, connection=connection, profile=ACTUAL_PROFILE)
        with pytest.raises(AttemptDenied, match="INVALID_CANDIDATE_JOURNAL_HEAD"):
            CandidateBudget(
                lambda: 0, wall_clock=lambda: now, connection=connection, profile=EVIDENCE_PROFILE, resume=True,
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["ok", "redirect", "cancelled", "limited"])
async def test_actual_https_factory_and_charged_request_offline_only(monkeypatch, variant):
    # Substitute trusted internals only within this test. Production has no override arguments.
    now = utc_now()
    grant = contracts.ActualSessionGrant(
        uuid4(), uuid4(), "offline-plan", "offline-profile", "", "new",
        now + timedelta(seconds=60), now + timedelta(seconds=960),
    )
    monkeypatch.setattr(contracts, "_require_actual_activation", lambda: grant)
    with pytest.raises(TypeError, match="SCOPED_PROVIDER_CREDENTIALS"):
        ActualContractTransport(KEYS)
    calls, closed, options = [], [], []
    started = asyncio.Event()
    with duckdb.connect() as conn:
        budget = CandidateBudget(
            lambda: 0, wall_clock=lambda: now, connection=conn, profile=ACTUAL_PROFILE, session_id=grant.session_id,
        )

        async def responder(request):
            calls.append(request)
            assert conn.execute("SELECT provider, protection FROM adaptive_candidate_budget_events").fetchall() == [
                ("jupiter", False),
            ]
            assert request.url == httpx.URL("https://api.jup.ag/tokens/v2/search", params={"query": MINT})
            assert request.headers["x-api-key"] == OFFLINE_CREDENTIALS.jupiter
            assert "x-goog-api-key" not in request.headers and "X-Chibi-Fixture-Request-ID" not in request.headers
            if variant == "cancelled":
                started.set()
                await asyncio.Event().wait()
            if variant == "limited":
                return httpx.Response(429, headers={"Retry-After": "30"})
            if variant == "redirect":
                return httpx.Response(302, headers={"Location": "https://unapproved.invalid/"})
            return httpx.Response(200, json=[{"id": MINT, "decimals": 6}])

        class QuietTransport(httpx.MockTransport):
            async def aclose(self):
                closed.append(True)
                await super().aclose()

        def create_network_boundary(**kwargs):
            options.append(kwargs)
            return QuietTransport(responder)

        monkeypatch.setattr(contracts.httpx, "AsyncHTTPTransport", create_network_boundary)
        actual = ActualContractTransport(OFFLINE_CREDENTIALS)
        actual._bind_owned_budget(budget)
        dispatch = actual.request(budget, lambda: now, "token_search", params={"query": MINT})
        if variant == "redirect":
            with pytest.raises(contracts.FixtureTransportRejected, match="REDIRECT_DENIED"):
                await dispatch
        elif variant == "limited":
            with pytest.raises(contracts.FixtureTransportRejected, match="RATE_LIMITED"):
                await dispatch
            assert budget.status_snapshot()["ordinary_halted"]
        elif variant == "cancelled":
            task = asyncio.create_task(dispatch)
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert await dispatch == [{"id": MINT, "decimals": 6}]
        assert len(calls) == len(closed) == len(options) == 1
        assert options[0]["trust_env"] is False and options[0]["retries"] == 0
        tls = options[0]["verify"]
        assert tls.verify_mode == ssl.CERT_REQUIRED and tls.check_hostname and tls.get_ca_certs()


def test_linux_clock_read_only_status_and_discontinuity_fail_closed(monkeypatch):
    class Query:
        status = 0
        state = 0

        def __call__(self, buf):
            data = ctypes.cast(buf, ctypes.POINTER(linux_clock._Timex)).contents
            assert data.modes == 0
            data.status, data.maxerror, data.esterror = self.status, 60_000, 2500
            return self.state

    query = Query()
    monkeypatch.setattr(linux_clock, "CDLL", lambda *_args, **_kwargs: type("Lib", (), {"adjtimex": query})())
    assert linux_clock.read_kernel_clock().maximum_error_us == 60_000
    clock = linux_clock.LinuxPaperClock()
    baseline = clock.evidence()
    baseline.validate()
    query.status = 0x0040
    with pytest.raises(MintEvidenceRejected, match="CLOCK_UNVERIFIED"):
        clock.evidence().validate()
    query.status = 0
    query.state = -1
    assert not linux_clock.read_kernel_clock().synchronized
    query.state = 0
    later = type(baseline)(baseline.utc + timedelta(seconds=1), baseline.monotonic + 1.26, True)
    with pytest.raises(MintEvidenceRejected, match="CLOCK_DISCONTINUITY"):
        later.elapsed_from(baseline)


def test_structural_preflight_uses_only_explicit_paths_and_paper_profile(tmp_path, setup, capsys):
    source, _ = setup[0](
        quote_policy="metis_candidate", max_positions=1, tx_fee_sol=0.00001,
        approval_age_seconds=15.0, price_age_seconds=15.0, quote_age_seconds=5.0,
        max_entry_drift_pct=1.0, max_negative_entry_drift_pct=1.0, max_worst_case_drift_pct=1.5,
        max_impact_pct=1.0, max_slippage_bps=50,
    )
    profile = tmp_path / "fixture.actual-paper.adaptive.json"
    source.rename(profile)
    store = tmp_path / "owned.actual-safety"
    owner = AdverseStore.provision(store, profile=ACTUAL_PROFILE)
    db = tmp_path / "fresh-session" / "fixture.actual-paper.adaptive.duckdb"
    plan = ActualPaperPlan(
        mode="paper", startup="new", owner=owner, safety_directory=store, profile_path=profile,
        session_db=db, runner_policy=policy(),
    )
    path = tmp_path / "fixture.actual-paper.json"
    path.write_text(plan.model_dump_json())
    assert main(["--check-config", str(path)]) == 0
    assert "ACTIVATION_DISABLED" in capsys.readouterr().out
    assert not db.parent.exists()
    path.write_text(json.dumps(plan.model_dump(mode="json") | {"mode": "live", "activate": True}))
    with pytest.raises(SystemExit) as rejected:
        main(["--check-config", str(path)])
    assert rejected.value.code == 2 and not db.parent.exists()


@pytest.mark.asyncio
async def test_read_only_telemetry_publishes_only_owned_offline_mode_and_safety(contract_fixture):
    f = contract_fixture
    f.decision = "PASS"
    runtime = f.start()
    runner = EvidenceCandidateRunner(runtime, policy=policy())
    session = EvidenceCandidateSession(runtime, runner)
    await runner.entry_once()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_adaptive_telemetry_app(session)), base_url="http://local",
    ) as client:
        budget_before = runtime._candidate_budget.status_snapshot()
        response = await client.get(PATH)
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        payload = response.json()
        assert payload["data_mode"] == "offline_contract_fixture"
        view = payload["candidate_session"]
        assert (view["provenance"], view["real_provider_status"]) == (
            "offline_real_contract_fixture", "ACTIVATION_DISABLED",
        )
        assert view["safety"]["status"] == "VALID_BOUNDED" and view["safety"]["upstream_market_age_seconds"] is None
        assert view["safety"]["token_supplemental_status"] == "UNKNOWN"
        assert view["clock_status"] == "injected_fixture"
        assert any(row["provider"] == "rpc" for row in view["budget"]["usage"])
        assert (await client.post(PATH)).status_code == 405
        assert runtime._candidate_budget.status_snapshot() == budget_before
        assert all(key not in response.text for key in (KEYS.jupiter, KEYS.gemini))
        f.token["audit"] = {"isSus": True}
        f.advance(61)
        await runner.entry_once()
        adverse = (await client.get(PATH)).json()["candidate_session"]["safety"]
        assert adverse["persistent_veto"] and adverse["reason"] == "TOKEN_V2_IS_SUS"

    class PretendActual:
        def snapshot(self):
            snapshot = session.snapshot()
            snapshot["candidate_session"]["provenance"] = "actual_market_paper"
            snapshot["candidate_session"]["real_provider_status"] = "AUTHORIZED"
            return snapshot

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_adaptive_telemetry_app(PretendActual())), base_url="http://local",
    ) as client:
        forged = await client.get(PATH)
        assert forged.status_code == 503 and forged.headers["Cache-Control"] == "no-store"
