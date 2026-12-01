from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import duckdb
import httpx
import pytest

import adaptive_local_paper as local
from adaptive_actual_paper import ActualPaperPlan, SessionOutcome, _sha, prepare_runtime
from adaptive_adverse_store import AdverseStore
from adaptive_budget import ACTUAL_PROFILE, AttemptDenied, CandidateBudget
from adaptive_candidate_runner import EvidenceCandidateRunner
from adaptive_candidate_session import EvidenceCandidateSession
from adaptive_contract_transport import ActualContractTransport, _local_paper_grant
from adaptive_paper import AdaptivePaperProfile
from adaptive_paper_credentials import load_dotenv_credentials
from adaptive_telemetry import PATH, create_adaptive_telemetry_app
from db import utc_now
from tests.test_adaptive_actual_readiness import OFFLINE_CREDENTIALS


@pytest.fixture
def approved_local(tmp_path, monkeypatch):
    for directory in ("config", "sessions", "safety"):
        (tmp_path / directory).mkdir(mode=0o700)
    safety = tmp_path / "safety/owned.actual-safety"
    owner = AdverseStore.provision(safety, profile=ACTUAL_PROFILE)
    examples = Path("dashboard/examples")
    plan = ActualPaperPlan.model_validate_json((examples / "session.actual-paper.json").read_bytes())
    profile = AdaptivePaperProfile.model_validate_json((examples / plan.profile_path.name).read_bytes())
    plan = plan.model_copy(update={
        "owner": owner, "safety_directory": safety,
        "profile_path": tmp_path / "config" / plan.profile_path.name,
        "session_db": tmp_path / "sessions" / str(plan.session_id) / plan.session_db.name,
    })
    local._write_private_once(plan.profile_path, profile.model_dump_json().encode())
    local._write_private_once(tmp_path / "config/session.actual-paper.json", plan.model_dump_json().encode())
    monkeypatch.setattr(local, "PLAN_DIGEST", _sha(plan))
    monkeypatch.setattr(local, "PROFILE_DIGEST", _sha(profile))
    return tmp_path, plan


@contextmanager
def owned(root):
    plan, grant = local._authorized_plan(root)
    token = _local_paper_grant.set(grant)
    try:
        runtime = prepare_runtime(plan, OFFLINE_CREDENTIALS)
        try:
            yield plan, runtime
        finally:
            runtime.close()
    finally:
        _local_paper_grant.reset(token)


def test_initialize_preserves_prior_claim_and_never_uses_prior_id(approved_local):
    root, old = approved_local
    with pytest.raises(FileNotFoundError):
        local._authorized_plan(root)
    previous = old.safety_directory / f".session-{old.session_id}.claimed"
    previous.touch()
    with pytest.raises(ValueError, match="LOCAL_PAPER_PRIOR_SESSION_REQUIRES_RECONCILIATION"):
        local._initialize(root)
    assert previous.is_file()
    previous.unlink()
    local._initialize(root)
    plan, grant = local._authorized_plan(root)
    assert grant.continuous and plan.session_id != old.session_id
    with pytest.raises(FileExistsError):
        local._initialize(root)
    assert local._authorized_plan(root)[1] == grant
    assert not plan.session_db.parent.exists()


def test_serve_loads_existing_dotenv_without_prompting(approved_local, monkeypatch):
    root, _ = approved_local
    local._initialize(root)
    plan, grant = local._authorized_plan(root)
    monkeypatch.setattr(local, "_authorized_plan", lambda _: (plan, grant))
    monkeypatch.setattr(local.LinuxPaperClock, "evidence", Mock())
    monkeypatch.delenv("JUPITER_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    env_file = root / ".env"
    env_file.write_text(
        'export JUPITER_API_KEY="local-jupiter-test-value" # comment\n'
        "GEMINI_API_KEY='AQ.local-gemini-test-value'\n"
        "EXECUTION_MODE=live\nTRADE_SIZE_SOL=5\n",
        encoding="utf-8",
    )

    async def serve(current, credentials):
        assert current is plan
        assert credentials.jupiter == "local-jupiter-test-value"
        assert credentials.gemini == "AQ.local-gemini-test-value"
        return SessionOutcome("COMPLETED", 3.0, 0, False, False)

    monkeypatch.setattr(local, "_serve", serve)
    assert local.main(["serve", "--env-file", str(env_file)]) == 0


@pytest.mark.parametrize("value", [
    "", "your_placeholder_key", "invalid secret with spaces", "local-gemini-test-value", "AQ.invalid-jupiter-value",
])
def test_dotenv_rejects_invalid_credentials(approved_local, monkeypatch, value):
    root, _ = approved_local
    local._initialize(root)
    _, grant = local._authorized_plan(root)
    monkeypatch.delenv("JUPITER_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    env_file = root / ".env"
    env_file.write_text(f'JUPITER_API_KEY="{value}"\nGEMINI_API_KEY=local-gemini-test-value\n')
    token = _local_paper_grant.set(grant)
    try:
        with pytest.raises(ValueError, match="^SCOPED_CREDENTIALS_UNAVAILABLE$"):
            load_dotenv_credentials(env_file)
    finally:
        _local_paper_grant.reset(token)


@pytest.mark.asyncio
async def test_owned_runtime_replays_actual_usage_and_permanent_backoff(approved_local, monkeypatch):
    root, _ = approved_local
    local._initialize(root)
    calls = []

    async def limited(request):
        calls.append(request.url.host)
        return httpx.Response(429, headers={"Retry-After": "30"})

    monkeypatch.setattr(ActualContractTransport, "_client", lambda _: httpx.AsyncClient(
        transport=httpx.MockTransport(limited),
    ))
    with owned(root) as (plan, runtime):
        runner = EvidenceCandidateRunner(runtime, policy=plan.runner_policy)
        with pytest.raises(ValueError, match="SAFETY_STORE_UNAVAILABLE"):
            with owned(root):
                pytest.fail("The second owner must not reach the ledger")
        await runner.entry_once()
        assert calls == ["api.geckoterminal.com"]
        assert runtime.portfolio()["sol_balance"] == 3.0
        session = EvidenceCandidateSession(runtime, runner)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_adaptive_telemetry_app(session)), base_url="http://local",
        ) as client:
            response = await client.get(PATH)
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
            payload = response.json()
            assert payload["data_mode"] == "actual_market_paper"
            view = payload["candidate_session"]
            assert view["entry_halt"] == "PROVIDER_BACKOFF_HALT"
            assert view["budget"]["entry_ends_at"] is None
            assert view["budget"]["shutdown_ends_at"] is None
            assert sum(row["used"] for row in view["budget"]["usage"]) == 1
            assert (await client.post(PATH)).status_code == 405
    with owned(root) as (resumed, runtime):
        assert resumed.session_id == plan.session_id and resumed.session_db == plan.session_db
        runner = EvidenceCandidateRunner(runtime, policy=resumed.runner_policy)
        assert not runtime._recovered_candidate
        assert runtime.portfolio()["sol_balance"] == 3.0
        assert runtime._candidate_budget.status_snapshot()["ordinary_halted"]
        await runner.entry_once()
        assert len(calls) == 1


def test_rolling_limits_and_shutdown_drain_keep_cumulative_reserve():
    start = utc_now()
    tick = 0
    with duckdb.connect() as db:
        args = {
            "wall_clock": lambda: start + timedelta(seconds=tick),
            "connection": db, "profile": ACTUAL_PROFILE, "session_id": uuid4(), "continuous": True,
        }
        budget = CandidateBudget(lambda: tick, **args)
        budget.charge("gecko")
        tick = 59
        with pytest.raises(AttemptDenied, match="ROLLING_ATTEMPT_LIMIT"):
            budget.charge("gecko")
        tick = 1000
        assert budget.phase() == "ENTRY"
        budget.require_entry_reserve()
        budget.begin_drain()
        assert budget.phase() == "SHUTDOWN"
        with pytest.raises(AttemptDenied, match="ENTRY_HALTED"):
            budget.charge("dexscreener")
        budget.charge("jupiter", protection=True)
        tick = 1060
        assert budget.phase() == "ENDED"
        with pytest.raises(AttemptDenied, match="REQUEST_CUTOFF"):
            budget.charge("jupiter", protection=True)
        replay = CandidateBudget(lambda: tick, resume=True, **args)
        assert replay.phase() == "ENTRY"
        with pytest.raises(AttemptDenied, match="INSUFFICIENT_PROTECTION_RESERVE"):
            replay.require_entry_reserve()
        assert sum(row["used"] for row in replay.status_snapshot()["usage"]) == 2


def test_exhausted_ordinary_lane_halts_other_providers_and_survives_replay():
    start = utc_now()
    tick = 0
    with duckdb.connect() as db:
        args = {
            "wall_clock": lambda: start + timedelta(seconds=tick),
            "connection": db, "profile": ACTUAL_PROFILE, "session_id": uuid4(), "continuous": True,
        }
        budget = CandidateBudget(lambda: tick, **args)
        for tick in range(0, 300, 60):
            budget.charge("gecko")
        replay = CandidateBudget(lambda: tick, resume=True, **args)
        with pytest.raises(AttemptDenied, match="ORDINARY_PROVIDER_BUDGET_EXHAUSTED"):
            replay.charge("rpc")
        replay.charge("jupiter", protection=True)
