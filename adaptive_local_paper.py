"""Run the CGPT-005 paper owner and its read-only loopback telemetry together."""

import argparse
import asyncio
from contextlib import nullcontext
from dataclasses import asdict
import json
import os
from pathlib import Path
import socket
import stat
from uuid import UUID, uuid4

from uvicorn import Server

from adaptive_actual_paper import _load_plan, _run_owned, _sha, _supervise, prepare_runtime
from adaptive_candidate_runner import denial_code
from adaptive_candidate_session import EvidenceCandidateSession
from adaptive_contract_transport import ActualSessionGrant, _local_paper_grant
from adaptive_linux_clock import LinuxPaperClock
from adaptive_paper_credentials import load_actual_credentials, prompt_actual_credentials
from adaptive_telemetry import HOST, PORT, local_adaptive_telemetry_config


# Normalized policy approved for the previous session and retained by CGPT-005.
PLAN_DIGEST = "29aeaf5fc27c062e31de4efd8e5d239089ea7fb0e3bbfc428413099eee707a57"
PROFILE_DIGEST = "0a2437130c775512305851bacf74b4120ee288865cc430bf00744f422c0b76dd"


def _private_directory(path):
    info = path.stat(follow_symlinks=False)
    if path.resolve() != path or not stat.S_ISDIR(info.st_mode) or (
        info.st_uid != os.geteuid() or info.st_mode & 0o077
    ):
        raise ValueError("LOCAL_PAPER_DIRECTORY_NOT_PRIVATE")


def _read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or (
            info.st_nlink != 1 or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
        ):
            raise ValueError("LOCAL_PAPER_FILE_NOT_PRIVATE")
        contents = stream.read(32_769)
        if len(contents) > 32_768:
            raise ValueError("LOCAL_PAPER_FILE_TOO_LARGE")
        return contents


def _write_private_once(path, contents, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    with os.fdopen(fd, "wb") as stream:
        stream.write(contents)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _approved_plan(root):
    for path in (root, root / "config", root / "sessions", root / "safety"):
        _private_directory(path)
    original = root / "config" / "session.actual-paper.json"
    _read_private(original)
    plan = _load_plan(original)
    if (
        _sha(plan) != PLAN_DIGEST
        or plan.safety_directory != root / "safety" / "owned.actual-safety"
        or plan.session_db.parent.parent != root / "sessions"
        or plan.profile_path.parent != root / "config"
    ):
        raise ValueError("LOCAL_PAPER_APPROVED_PLAN_MISMATCH")
    _private_directory(plan.safety_directory)
    _read_private(plan.profile_path)
    return plan


def _authorization_file(plan):
    return plan.safety_directory / ".cgpt-005-local-paper.json"


def _initialize(root):
    plan = _approved_plan(root)
    # Any existing session or claim may represent earlier exposure or usage.
    # Look at metadata only. An ambiguous previous launch requires reconciliation.
    if any((root / "sessions").iterdir()) or any(plan.safety_directory.glob(".session-*.claimed")):
        raise ValueError("LOCAL_PAPER_PRIOR_SESSION_REQUIRES_RECONCILIATION")
    if _sha(plan.preflight()) != PROFILE_DIGEST:
        raise ValueError("LOCAL_PAPER_APPROVED_PROFILE_MISMATCH")
    authorization = {
        "directive": "CGPT-005", "profile": PROFILE_DIGEST, "owner": str(plan.owner),
        "session_id": str(uuid4()), "maximum_attempts": 205,
    }
    _write_private_once(_authorization_file(plan), json.dumps(authorization).encode(), mode=0o400)
    print("LOCAL_PAPER_AUTHORIZATION_INITIALIZED", flush=True)


def _authorized_plan(root):
    plan = _approved_plan(root)
    contents = json.loads(_read_private(_authorization_file(plan)))
    session_id = UUID(contents["session_id"])
    if contents != {
        "directive": "CGPT-005", "profile": PROFILE_DIGEST, "owner": str(plan.owner),
        "session_id": str(session_id), "maximum_attempts": 205,
    } or session_id in (plan.owner, plan.session_id) or not session_id.int:
        raise ValueError("LOCAL_PAPER_AUTHORIZATION_MISMATCH")
    directory = root / "sessions" / str(session_id)
    claim = f".session-{session_id}.claimed"
    if any(path != directory for path in directory.parent.iterdir()) or any(
        path.name != claim for path in plan.safety_directory.glob(".session-*.claimed")
    ):
        raise ValueError("LOCAL_PAPER_SESSION_HISTORY_MISMATCH")
    resume = os.path.lexists(directory)
    if resume:
        _private_directory(directory)
    current = plan.model_copy(update={
        "session_id": session_id,
        "session_db": directory / plan.session_db.name,
        # Reconcile the durable book in exit-only mode before considering admission.
        "startup": "exit-only" if resume else "new",
    })
    if _sha(current.preflight()) != PROFILE_DIGEST:
        raise ValueError("LOCAL_PAPER_APPROVED_PROFILE_MISMATCH")
    return current, ActualSessionGrant(
        current.owner, session_id, _sha(current), PROFILE_DIGEST,
        str(current.session_db), current.startup, None, None,
    )


class _TelemetryServer(Server):
    def capture_signals(self):
        return nullcontext()


async def _log_status(session):
    previous = None
    while True:
        state = session.snapshot()["candidate_session"]
        latest = state["events"][-1] if state["events"] else {}
        decision = latest.get("reason") or latest.get("status")
        status = tuple(state[key] for key in ("entry_halt", "protection", "clock_status")) + (decision,)
        if status != previous:
            print(json.dumps({
                "event": "PAPER_STATUS", "entry_halt": status[0], "protection": status[1],
                "clock": status[2], "latest_decision": status[3],
                "attempts": sum(row["used"] for row in state["budget"]["usage"]),
            }), flush=True)
            previous = status
        await asyncio.sleep(5)


async def _serve(plan, credentials):
    # Bind before claiming a session or making any outbound request.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST, PORT))
        listener.setblocking(False)

        async def supervise(runtime, runner, stop):
            runtime._evidence_safety.entry_clock()
            session = EvidenceCandidateSession(runtime, runner)
            session._status = "RUNNING"
            server = _TelemetryServer(local_adaptive_telemetry_config(
                session, access_log=False, proxy_headers=False, log_level="warning",
            ))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            trading = logging = None
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        if serving.done():
                            await serving
                            raise ValueError("LOCAL_PAPER_TELEMETRY_START_FAILED")
                        await asyncio.sleep(0.02)
                print("LOCAL_PAPER_TELEMETRY_READY", flush=True)
                logging = asyncio.create_task(_log_status(session))
                trading = asyncio.create_task(_supervise(runtime, runner, stop))
                complete, _ = await asyncio.wait((trading, serving, logging), return_when=asyncio.FIRST_COMPLETED)
                if trading not in complete:
                    runtime._candidate_budget.halt_entries()
                    stop.set()
                outcome = await trading
                if trading not in complete:
                    raise ValueError("LOCAL_PAPER_TELEMETRY_OR_STATUS_FAILED")
                return outcome
            finally:
                server.should_exit = True
                if logging is not None:
                    logging.cancel()
                    await asyncio.gather(logging, return_exceptions=True)
                await asyncio.gather(serving, return_exceptions=True)

        return await _run_owned(
            plan, lambda current: prepare_runtime(current, credentials), supervise=supervise,
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("initialize", "credentials", "serve"))
    args = parser.parse_args(argv)
    root = Path.home() / ".chibi"
    try:
        if args.action == "initialize":
            _initialize(root)
            return 0
        plan, grant = _authorized_plan(root)
        token = _local_paper_grant.set(grant)
        try:
            path = root / "config" / "local-paper.credentials.env"
            if args.action == "credentials":
                if os.path.lexists(path):
                    raise ValueError("LOCAL_PAPER_CREDENTIAL_FILE_ALREADY_EXISTS")
                credentials = prompt_actual_credentials()
                _write_private_once(path, (
                    f"JUPITER_API_KEY={credentials.jupiter}\nGEMINI_API_KEY={credentials.gemini}\n"
                ).encode())
                print("LOCAL_PAPER_CREDENTIALS_SAVED", flush=True)
                return 0
            credentials = load_actual_credentials(path)
            LinuxPaperClock().evidence().validate()
            outcome = asyncio.run(_serve(plan, credentials))
            print(json.dumps(asdict(outcome)), flush=True)
            return int(outcome.status in ("UNRESOLVED", "FAILED"))
        finally:
            _local_paper_grant.reset(token)
    except FileExistsError:
        parser.exit(2, "LOCAL_PAPER_STATE_ALREADY_EXISTS\n")
    except OSError:
        parser.exit(2, "LOCAL_PAPER_IO_OR_LISTENER_UNAVAILABLE\n")
    except Exception as exc:
        parser.exit(2, denial_code(exc) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
