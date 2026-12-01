import asyncio
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import os
import signal
import sys
import warnings

import duckdb
import httpx
import pytest

import adaptive_actual_paper as launcher
import adaptive_contract_transport as transport
import adaptive_paper_credentials as credential_input
from adaptive_actual_paper import _run_owned
from adaptive_adverse_store import AdverseStore, SafetyStoreRejected
from adaptive_budget import ACTUAL_PROFILE, CandidateBudget, AttemptDenied, EVIDENCE_PROFILE
from adaptive_contract_transport import ActualActivationDenied, FixtureContractTransport
from adaptive_linux_clock import KernelClockStatus
from adaptive_mint_evidence import ClockEvidence
from adaptive_paper_credentials import inspect_credential_presence, load_actual_credentials
from db import utc_now
from tests.test_adaptive_contract_runtime import KEYS, attempts, contract_fixture, policy, setup
from tests.test_adaptive_paper import MINT


def private_file(path, body, mode=0o600):
    path.write_bytes(body)
    path.chmod(mode)
    return path


@pytest.mark.parametrize(("content", "mode", "expected"), [
    (b"JUPITER_API_KEY='valid_shape_only'\nexport GEMINI_API_KEY=abc-xyz # comment\n", 0o600,
     ("PRESENT_NONEMPTY", "PRESENT_NONEMPTY")),
    (b"JUPITER_API_KEY=changeMe\nGEMINI_API_KEY=''\n", 0o400, ("PLACEHOLDER", "MISSING")),
    (b"JUPITER_API_KEY=fixture-jup\nOTHER_KEY=ignored\n", 0o600, ("PLACEHOLDER", "MISSING")),
    (b"JUPITER_API_KEY=a\nJUPITER_API_KEY=b\n", 0o600, ("UNREADABLE", "UNREADABLE")),
    (b"JUPITER_API_KEY without_assignment\n", 0o600, ("UNREADABLE", "UNREADABLE")),
    (b"JUPITER_API_KEY=\"${INHERITED}\"\n", 0o600, ("UNREADABLE", "UNREADABLE")),
    (b"OTHER_KEY='first\nJUPITER_API_KEY=ambiguous\n'\n", 0o600, ("UNREADABLE", "UNREADABLE")),
    (b"JUPITER_API_KEY=an_ignored_value\n", 0o644, ("UNREADABLE", "UNREADABLE")),
    (b"x" * 65_537, 0o600, ("UNREADABLE", "UNREADABLE")),
])
def test_presence_reports_only_scoped_status(tmp_path, content, mode, expected):
    path = private_file(tmp_path / "inputs", content, mode)
    result = inspect_credential_presence(path)
    assert (result.jupiter, result.gemini) == expected
    assert "valid_shape" not in repr(result) and "an_ignored_value" not in repr(result)


def test_missing_link_and_production_key_load_denied(tmp_path, monkeypatch):
    missing = tmp_path / "missing"
    assert inspect_credential_presence(missing).jupiter == "MISSING"
    file = private_file(tmp_path / "inputs", b"")
    link = tmp_path / "link"
    link.symlink_to(file)
    assert inspect_credential_presence(link).gemini == "UNREADABLE"

    def unexpected(*args):
        pytest.fail("The hard gate must run before reading paths or credentials")

    monkeypatch.setattr(launcher, "_load_plan", unexpected)
    monkeypatch.setattr(launcher, "load_actual_credentials", unexpected)
    monkeypatch.setattr(launcher, "prompt_actual_credentials", unexpected)
    for flags in (["--credentials-file", str(file)], ["--prompt-credentials"]):
        with pytest.raises(SystemExit) as exit_:
            launcher.main(["--start", str(missing), "--session-mode", "new", *flags])
        assert exit_.value.code == 2
    with pytest.raises(ActualActivationDenied):
        load_actual_credentials(file)


@pytest.mark.parametrize(("max_us", "est_us", "accepted"), [
    (250_000, 250_000, True), (250_001, 200, False), (200, 250_001, False),
    (0, 0, True), (None, 1, False), (1, -1, False),
])
def test_proposed_kernel_error_policy_is_inclusive(max_us, est_us, accepted):
    assert KernelClockStatus(0, 0, max_us, est_us).synchronized is accepted


def test_actual_session_authorization_claim_and_recovery_uuid_are_single_session(tmp_path):
    path = tmp_path / "scope.actual-safety"
    owner, session = AdverseStore.provision(path, profile=ACTUAL_PROFILE), uuid4()
    store = AdverseStore(path, owner, profile=ACTUAL_PROFILE)
    try:
        store.claim_actual_session(session)
        with pytest.raises(SafetyStoreRejected, match="CLAIM_FAILED"):
            store.claim_actual_session(session)
    finally:
        store.close()

    reopened = AdverseStore(path, owner, profile=ACTUAL_PROFILE)
    try:
        with pytest.raises(SafetyStoreRejected, match="CLAIM_FAILED"):
            reopened.claim_actual_session(session)
    finally:
        reopened.close()

    now = utc_now()
    with closing(duckdb.connect(str(tmp_path / "isolated.duckdb"))) as database:
        args = {"wall_clock": lambda: now, "connection": database, "profile": ACTUAL_PROFILE}
        budget = CandidateBudget(lambda: 0, session_id=session, **args)
        assert budget.session_id == session
        with pytest.raises(AttemptDenied, match="RECOVERY_SESSION_ID_MISMATCH"):
            CandidateBudget(lambda: 0, resume=True, session_id=uuid4(), **args)
        replay = CandidateBudget(lambda: 0, resume=True, session_id=session, **args)
        assert replay.session_id == budget.session_id


@pytest.mark.asyncio
async def test_cutoff_is_rechecked_after_charge_before_provider_dispatch(monkeypatch):
    now, monotonic = utc_now(), [899.0]
    async def fail(_):
        pytest.fail("Quote must stay undispatched after cutoff")

    with duckdb.connect() as conn:
        budget = CandidateBudget(lambda: monotonic[0], wall_clock=lambda: now, connection=conn, profile=EVIDENCE_PROFILE)
        transport = FixtureContractTransport(fail, KEYS)
        original = transport._client

        def delayed_client():
            monotonic[0] += 900
            return original()

        monkeypatch.setattr(transport, "_client", delayed_client)
        with pytest.raises(AttemptDenied, match="REQUEST_CUTOFF"):
            await transport.request(budget, lambda: now, "token_search", params={"query": MINT})
        assert conn.execute("SELECT provider, protection FROM adaptive_candidate_budget_events").fetchall() == [
            ("jupiter", False),
        ]


async def _open_position(f):
    async with asyncio.timeout(3):
        while not f.runtimes or not f.runtimes[-1].portfolio()["chart_positions"]:
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
async def test_signal_immediately_stops_ordinary_entry_and_settles_one_protected_exit(contract_fixture, sig):
    f = contract_fixture
    f.protection_mark = "0.1"
    original = signal.getsignal(sig)
    task = asyncio.create_task(_run_owned(
        SimpleNamespace(runner_policy=policy()), lambda _: f.start(),
    ))
    try:
        await _open_position(f)
        runtime = f.runtimes[-1]
        assert runtime.portfolio()["sol_balance"] == pytest.approx(2.89999)
        os.kill(os.getpid(), sig)
        result = await asyncio.wait_for(task, 3)
        assert result.status == "DRAINED" and result.cash_sol == pytest.approx(2.99973)
        assert result.closed_lifecycles == 1 and not result.pending_exit
        assert f.contract_calls[-1].url.params["outputMint"] != MINT
        assert signal.getsignal(sig) == original
        assert runtime._directory_fd is None
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_partial_startup_restores_handlers_and_closes_owned_runtime(contract_fixture):
    f = contract_fixture
    prior = [signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)]
    with pytest.raises(ValueError, match="liquidity minimum"):
        await _run_owned(SimpleNamespace(runner_policy=policy(min_liquidity_usd=1500.0)), lambda _: f.start())
    assert [signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)] == prior
    assert f.runtimes[-1]._directory_fd is None and not f.contract_calls


@pytest.mark.asyncio
async def test_cancelled_launcher_preserves_exit_intent_then_resumes_same_journal(contract_fixture):
    f = contract_fixture
    f.protection_mark = "0.1"
    plan = SimpleNamespace(runner_policy=policy())
    task = asyncio.create_task(_run_owned(plan, lambda _: f.start(), install_signals=False))
    await _open_position(f)
    session = f.runtimes[-1]._candidate_budget.session_id
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    f.advance(15)
    (f.directory / "safety.sqlite").rename(f.directory / "moved.sqlite")
    f.synchronized = False

    def reopen(_):
        runtime = f.start(resume=True, session=0)
        assert runtime._candidate_budget.session_id == session
        assert runtime._pending_candidate_exit()[4] == "SESSION_SHUTDOWN"
        assert attempts(runtime)[0] == ("gecko", False)
        return runtime

    result = await asyncio.wait_for(_run_owned(plan, reopen, install_signals=False), 3)
    assert result.status == "DRAINED" and result.cash_sol == pytest.approx(2.99973)
    assert not result.unresolved_exposure
    assert f.contract_calls[-1].url.path == "/swap/v2/order"


@pytest.mark.asyncio
async def test_cutoff_reports_unresolved_and_recovery_does_not_reissue_after_horizon(contract_fixture):
    f = contract_fixture
    f.protection_mark = "0.1"
    plan = SimpleNamespace(runner_policy=policy())
    stop = asyncio.Event()
    task = asyncio.create_task(_run_owned(plan, lambda _: f.start(), stop=stop, install_signals=False))
    await _open_position(f)
    f.advance(960)
    count = len(f.contract_calls)
    stop.set()
    result = await asyncio.wait_for(task, 3)
    assert result.status == "UNRESOLVED" and result.pending_exit
    assert result.cash_sol == pytest.approx(2.89999) and len(f.contract_calls) == count
    result = await asyncio.wait_for(
        _run_owned(plan, lambda _: f.start(resume=True, session=0), install_signals=False), 3,
    )
    assert result.status == "UNRESOLVED" and result.pending_exit and len(f.contract_calls) == count


def test_committed_examples_validate_as_nonsecret_plan_and_profile():
    from adaptive_paper import AdaptivePaperProfile

    examples = Path("dashboard/examples")
    plan = launcher.ActualPaperPlan.model_validate_json((examples / "session.actual-paper.json").read_bytes())
    profile = AdaptivePaperProfile.model_validate_json(
        (examples / "profile.actual-paper.adaptive.json").read_bytes(),
    )
    assert plan.mode == profile.execution_mode == "paper"
    assert plan.session_id and plan.owner != plan.session_id
    assert profile.max_positions == 1 and profile.quote_age_seconds == 5


def test_reviewed_grant_binds_exact_plan_profile_mode_and_start_horizon(monkeypatch):
    from adaptive_contract_transport import ActualSessionGrant
    from adaptive_paper import AdaptivePaperProfile

    now = utc_now()
    examples = Path("dashboard/examples")
    plan = launcher.ActualPaperPlan.model_validate_json((examples / "session.actual-paper.json").read_bytes())
    profile = AdaptivePaperProfile.model_validate_json((examples / "profile.actual-paper.adaptive.json").read_bytes())
    monkeypatch.setattr(launcher.ActualPaperPlan, "preflight", lambda _: profile)
    grant = ActualSessionGrant(
        plan.owner, plan.session_id, launcher._sha(plan), launcher._sha(profile), str(plan.session_db), "new",
        now + timedelta(seconds=5), now + timedelta(seconds=1_000),
    )
    launcher._match_grant(plan, grant, now)
    for changed in (
        plan.model_copy(update={"session_id": uuid4()}),
        plan.model_copy(update={"safety_directory": Path("/elsewhere.actual-safety")}),
        plan.model_copy(update={"startup": "exit-only"}),
    ):
        with pytest.raises(ActualActivationDenied):
            launcher._match_grant(changed, grant, now)
    with pytest.raises(ActualActivationDenied):
        launcher._match_grant(plan, grant, now + timedelta(seconds=5))


FAKE_JUPITER = "mock_jupiter_secret_123"
FAKE_GEMINI = "mock_gemini_secret_456"


@pytest.fixture
def secure_terminal(monkeypatch):
    terminal = SimpleNamespace(
        O_RDWR=os.O_RDWR, O_NOCTTY=os.O_NOCTTY, O_CLOEXEC=os.O_CLOEXEC,
        open=lambda path, flags: 11, isatty=lambda fd: True,
        tcgetpgrp=lambda fd: 7, getpgrp=lambda: 7, close=lambda fd: None,
    )
    monkeypatch.setattr(credential_input, "os", terminal)
    monkeypatch.setattr(credential_input, "termios", SimpleNamespace(
        error=credential_input.termios.error, tcgetattr=lambda fd: [],
    ))
    monkeypatch.setattr(transport, "_require_actual_activation", lambda: None)
    return terminal


def test_prompt_reads_exactly_two_hidden_inputs_and_restores_stdin(secure_terminal, monkeypatch, capsys):
    provided = iter((FAKE_JUPITER, FAKE_GEMINI))
    prompts = []
    stdin = sys.stdin

    def hidden(prompt):
        assert sys.stdin is None
        prompts.append(prompt)
        return next(provided)

    monkeypatch.setattr(credential_input.getpass, "getpass", hidden)
    keys = credential_input.prompt_actual_credentials()
    assert keys == transport.ActualProviderCredentials(FAKE_JUPITER, FAKE_GEMINI)
    assert prompts == ["Jupiter API key: ", "Gemini API key: "]
    assert sys.stdin is stdin
    assert FAKE_JUPITER not in repr(keys) and FAKE_GEMINI not in repr(keys)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("problem", ["missing", "not_tty", "background", "termios"])
def test_prompt_rejects_unsuitable_terminal_before_reading(secure_terminal, monkeypatch, problem):
    def unavailable(*_):
        raise OSError(FAKE_JUPITER)

    if problem == "missing":
        secure_terminal.open = unavailable
    elif problem == "not_tty":
        secure_terminal.isatty = lambda fd: False
    elif problem == "background":
        secure_terminal.tcgetpgrp = lambda fd: 8
    else:
        monkeypatch.setattr(credential_input.termios, "tcgetattr", unavailable)
    monkeypatch.setattr(credential_input.getpass, "getpass", lambda _: pytest.fail("Use of unsuitable terminal"))
    with pytest.raises(ValueError, match="^SCOPED_CREDENTIALS_UNAVAILABLE$"):
        credential_input.prompt_actual_credentials()


@pytest.mark.parametrize("failure", ["warning", "tty_lost", "eof", "interrupt", "malformed", "placeholder", "duplicate"])
def test_prompt_fails_closed_without_fallback_or_secret_output(secure_terminal, monkeypatch, capsys, failure):
    stdin = sys.stdin

    def unavailable(*_):
        raise OSError(FAKE_JUPITER)

    def fake_getpass(prompt):
        if failure == "warning":
            warnings.warn(FAKE_JUPITER, credential_input.getpass.GetPassWarning)
            pytest.fail("Warning must abort before any fallback read")
        if failure == "eof":
            raise EOFError(FAKE_JUPITER)
        if failure == "interrupt":
            raise KeyboardInterrupt(FAKE_JUPITER)
        if prompt.startswith("Gemini"):
            return FAKE_GEMINI
        return {"malformed": "not valid!", "placeholder": "replace_this_secret", "duplicate": FAKE_GEMINI}[failure]

    if failure == "tty_lost":
        monkeypatch.setattr(credential_input.getpass, "os", SimpleNamespace(
            open=unavailable, O_RDWR=os.O_RDWR, O_NOCTTY=os.O_NOCTTY,
        ))
        monkeypatch.setattr(credential_input.getpass, "_raw_input", lambda *a, **kw: pytest.fail("Fallback read"))
    else:
        monkeypatch.setattr(credential_input.getpass, "getpass", fake_getpass)
    with pytest.raises(ValueError, match="^SCOPED_CREDENTIALS_UNAVAILABLE$") as denied:
        credential_input.prompt_actual_credentials()
    assert denied.value.__suppress_context__
    assert sys.stdin is stdin
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("flags", [
    ["--start", "/plan", "--credentials-file", "/keys", "--prompt-credentials"],
    ["--check-config", "/plan", "--prompt-credentials"],
])
def test_credential_options_reject_conflicts_before_io(monkeypatch, flags):
    def unexpected(*_):
        pytest.fail("Conflicting options reached startup")

    for name in ("_require_actual_activation", "_load_plan", "prompt_actual_credentials", "load_actual_credentials"):
        monkeypatch.setattr(launcher, name, unexpected)
    with pytest.raises(SystemExit) as denied:
        launcher.main(flags)
    assert denied.value.code == 2


@pytest.mark.parametrize("path", ["prompt", "file", "expired", "clock_invalid", "clock_jump", "wrong_grant"])
def test_start_rechecks_prompt_authorization_before_runtime(monkeypatch, tmp_path, capsys, path):
    from adaptive_paper import AdaptivePaperProfile

    now = utc_now()
    elapsed = 0
    examples = Path("dashboard/examples")
    plan = launcher.ActualPaperPlan.model_validate_json((examples / "session.actual-paper.json").read_bytes())
    profile = AdaptivePaperProfile.model_validate_json(
        (examples / "profile.actual-paper.adaptive.json").read_bytes(),
    )
    grant = transport.ActualSessionGrant(
        plan.owner, plan.session_id, launcher._sha(plan), launcher._sha(profile), str(plan.session_db), "new",
        now + timedelta(seconds=5), now + timedelta(seconds=1_000),
    )
    if path == "wrong_grant":
        plan = plan.model_copy(update={"session_id": uuid4()})
    monkeypatch.setattr(launcher.ActualPaperPlan, "preflight", lambda _: profile)
    monkeypatch.setattr(launcher, "_require_actual_activation", lambda: grant)
    monkeypatch.setattr(transport, "_require_actual_activation", lambda: grant)
    monkeypatch.setattr(launcher, "_load_plan", lambda _: plan)
    monkeypatch.setattr(launcher, "datetime", SimpleNamespace(now=lambda tz: now + timedelta(seconds=elapsed)))
    monkeypatch.setattr(launcher, "LinuxPaperClock", lambda: SimpleNamespace(evidence=lambda: ClockEvidence(
        now + timedelta(seconds=elapsed),
        float(elapsed) + (1.0 if elapsed and path == "clock_jump" else 0.0),
        elapsed == 0 or path != "clock_invalid",
    )))
    events = []
    keys = transport.ActualProviderCredentials(FAKE_JUPITER, FAKE_GEMINI)

    def prompt():
        nonlocal elapsed
        events.append("prompt")
        elapsed = 5 if path == "expired" else 1
        return keys

    def prepare(current, credentials):
        events.append("runtime")
        assert (current, credentials) == (plan, keys)

    async def run(current, open_runtime):
        open_runtime(current)
        return launcher.SessionOutcome("COMPLETED", 3.0, 0, False, False)

    monkeypatch.setattr(launcher, "prompt_actual_credentials", prompt)
    monkeypatch.setattr(launcher, "prepare_runtime", prepare)
    monkeypatch.setattr(launcher, "_run_owned", run)
    args = ["--start", "/plan", "--session-mode", "new"]
    if path == "file":
        file = private_file(tmp_path / "fixture", f"JUPITER_API_KEY={FAKE_JUPITER}\nGEMINI_API_KEY={FAKE_GEMINI}\n".encode())
        assert launcher.main([*args, "--credentials-file", str(file)]) == 0
        assert events == ["runtime"]
    elif path == "prompt":
        assert launcher.main([*args, "--prompt-credentials"]) == 0
        assert events == ["prompt", "runtime"]
    else:
        with pytest.raises(SystemExit) as denied:
            launcher.main([*args, "--prompt-credentials"])
        assert denied.value.code == 2
        assert events == ([] if path == "wrong_grant" else ["prompt"])
    assert sorted(p.name for p in tmp_path.iterdir()) == (["fixture"] if path == "file" else [])
    output = capsys.readouterr()
    assert all(key not in output.out + output.err for key in (FAKE_JUPITER, FAKE_GEMINI))
