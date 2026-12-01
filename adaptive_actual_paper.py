"""Read-only preflight and hard-disabled entry point for actual-market paper."""

import argparse
import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import signal
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from adaptive_contract_transport import ActualActivationDenied, ActualSessionGrant, _require_actual_activation
from adaptive_candidate_runner import EvidenceCandidateRunner
from adaptive_linux_clock import LinuxPaperClock
from adaptive_paper import ActualPaperRuntime, load_adaptive_profile
from adaptive_paper_credentials import load_actual_credentials, prompt_actual_credentials
from adaptive_runner import RunnerPolicy


class ActualPaperPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["paper"]
    startup: Literal["new", "exit-only"]
    owner: UUID
    session_id: UUID | None = None
    safety_directory: Path
    profile_path: Path
    session_db: Path
    runner_policy: RunnerPolicy

    def preflight(self):
        paths = self.safety_directory, self.profile_path, self.session_db
        if (
            not self.owner.int or any(not path.is_absolute() or path.resolve() != path for path in paths)
            or not self.safety_directory.name.endswith(".actual-safety")
            or not self.profile_path.name.endswith(".actual-paper.adaptive.json")
            or not self.session_db.name.endswith(".actual-paper.adaptive.duckdb")
            or self.safety_directory == self.session_db.parent
            or self.safety_directory in self.session_db.parents
            or self.session_db.parent in self.safety_directory.parents
            or self.session_db.parent in self.profile_path.parents
        ):
            raise ValueError("ACTUAL_PAPER_PATH_OR_OWNER_INVALID")
        resume = self.startup == "exit-only"
        profile = load_adaptive_profile(self.profile_path, self.session_db, resume=resume)
        if (
            (profile.quote_policy, profile.starting_sol, profile.trade_sol, profile.max_positions,
             profile.max_exposure_sol, profile.min_cash_sol, profile.tx_fee_sol)
            != ("metis_candidate", 3.0, 0.1, 1, 1.0, 0.5, 0.00001)
            or (profile.approval_age_seconds, profile.price_age_seconds, profile.quote_age_seconds)
            != (15.0, 15.0, 5.0)
            or (profile.max_entry_drift_pct, profile.max_negative_entry_drift_pct,
                profile.max_worst_case_drift_pct, profile.max_impact_pct, profile.max_slippage_bps)
            != (1.0, 1.0, 1.5, 1.0, 50)
            or not self.safety_directory.parent.is_dir()
            or (not resume and not self.safety_directory.is_dir())
        ):
            raise ValueError("ACTUAL_PAPER_PROFILE_OR_STORAGE_INVALID")
        return profile


def _sha(model):
    return sha256(model.model_dump_json().encode()).hexdigest()


def _load_plan(path):
    if (
        not path.is_absolute() or path.resolve() != path or not path.is_file()
        or not path.name.endswith(".actual-paper.json") or path.stat().st_size > 32_768
    ):
        raise ValueError("ACTUAL_PAPER_PLAN_PATH_INVALID")
    return ActualPaperPlan.model_validate_json(path.read_bytes())


def _match_grant(plan, grant, now):
    if (
        type(grant) is not ActualSessionGrant or plan.session_id is None
        or not plan.session_id.int or plan.session_id == plan.owner
        or plan.owner != grant.owner or plan.session_id != grant.session_id
        or str(plan.session_db) != grant.session_db or plan.startup != grant.startup
        or _sha(plan) != grant.plan_digest
        or (not grant.continuous and (
            now >= grant.start_before or now >= grant.stop_at
            or (plan.startup == "new" and (grant.stop_at - now).total_seconds() <= 960)
        ))
        or _sha(plan.preflight()) != grant.profile_digest
    ):
        raise ActualActivationDenied("ACTUAL_SESSION_GRANT_MISMATCH")


def prepare_runtime(plan, credentials):
    """Create the exact reviewed session only after the hard authorization boundary."""
    grant = _require_actual_activation()
    if type(plan) is not ActualPaperPlan:
        raise ValueError("ACTUAL_PAPER_PLAN_REQUIRED")
    _match_grant(plan, grant, datetime.now(timezone.utc))
    return ActualPaperRuntime(
        plan.profile_path, plan.session_db, credentials=credentials,
        safety_directory=plan.safety_directory, owner=plan.owner,
        min_liquidity_usd=plan.runner_policy.min_liquidity_usd, resume=plan.startup == "exit-only",
        plan=plan,
    )


@dataclass(frozen=True)
class SessionOutcome:
    status: str
    cash_sol: float
    closed_lifecycles: int
    unresolved_exposure: bool
    pending_exit: bool


def _preserve_intent(runtime):
    runtime._reconcile_candidate_exit()
    positions = runtime.portfolio()["chart_positions"]
    if len(positions) == 1:
        runtime._protection_request(UUID(positions[0]["lifecycle_id"]), "SESSION_SHUTDOWN")
    return bool(positions)


async def _supervise(runtime, runner, stop):
    budget = runtime._candidate_budget
    if (runtime._recovered_candidate and not budget.continuous) or stop.is_set():
        budget.halt_entries()
        stop.set()

    protection = asyncio.create_task(runner.protection.run(stop))
    entry = None if stop.is_set() or runtime._recovered_candidate else asyncio.create_task(runner.run_entries())
    waiter = asyncio.create_task(stop.wait())
    tasks = {protection, waiter}
    if entry is not None:
        tasks.add(entry)
    failed = False
    try:
        while protection in tasks:
            completed, tasks = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if entry in completed and not entry.cancelled() and entry.exception() is not None:
                failed = True
                stop.set()
            if stop.is_set() or protection in completed:
                budget.halt_entries()
                if entry in tasks:
                    entry.cancel()
            if protection in completed and not protection.cancelled() and protection.exception() is not None:
                failed = True
    finally:
        budget.halt_entries()
        for task in (entry, protection, waiter):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*(task for task in (entry, protection, waiter) if task is not None),
                             return_exceptions=True)
        unresolved = _preserve_intent(runtime)
    failed = failed or runner.protection.status in ("CLOCK_UNAVAILABLE", "UNEXPECTED_EXPOSURE", "PROTECTION_INTERRUPTED")
    return SessionOutcome(
        "UNRESOLVED" if unresolved else "FAILED" if failed else "DRAINED" if stop.is_set() else "COMPLETED",
        runtime.portfolio()["sol_balance"],
        len(runtime.closed_trades()),
        unresolved,
        runtime._pending_candidate_exit() is not None,
    )


async def _run_owned(plan, open_runtime, *, stop=None, install_signals=True, supervise=_supervise):
    """Own the runtime and allow in-process supervision with or without telemetry."""
    loop = asyncio.get_running_loop()
    stop = asyncio.Event() if stop is None else stop
    runtime = None
    previous = {}

    def request_stop():
        if runtime is not None:
            runtime._candidate_budget.halt_entries()
        stop.set()

    try:
        if install_signals:
            for sig in (signal.SIGINT, signal.SIGTERM):
                handler = signal.getsignal(sig)
                loop.add_signal_handler(sig, request_stop)
                previous[sig] = handler
        runtime = open_runtime(plan)
        try:
            await asyncio.sleep(0)
            runner = EvidenceCandidateRunner(runtime, policy=plan.runner_policy)
            return await supervise(runtime, runner, stop)
        except BaseException:
            _preserve_intent(runtime)
            raise
    finally:
        try:
            if runtime is not None:
                runtime.close()
        finally:
            for sig, handler in previous.items():
                loop.remove_signal_handler(sig)
                signal.signal(sig, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("--check-config", metavar="ABSOLUTE_PLAN_JSON", type=Path)
    command.add_argument("--start", metavar="ABSOLUTE_PLAN_JSON", type=Path)
    credentials = parser.add_mutually_exclusive_group()
    credentials.add_argument("--credentials-file", type=Path)
    credentials.add_argument("--prompt-credentials", action="store_true")
    parser.add_argument("--session-mode", choices=("new", "exit-only"))
    args = parser.parse_args(argv)
    try:
        if args.start is None:
            if args.credentials_file is not None or args.prompt_credentials or args.session_mode is not None:
                raise ValueError("STRUCTURAL_PREFLIGHT_ONLY")
            _load_plan(args.check_config).preflight()
            print("ACTUAL_PAPER_CONFIG_STRUCTURE_VALID; ACTIVATION_DISABLED")
            return 0

        # This must precede every startup plan read, prompt, DB open and task start.
        grant = _require_actual_activation()
        if args.session_mode is None or (args.credentials_file is None and not args.prompt_credentials):
            raise ValueError("EXPLICIT_SESSION_MODE_AND_CREDENTIAL_SOURCE_REQUIRED")
        plan = _load_plan(args.start)
        if plan.startup != args.session_mode:
            raise ValueError("SESSION_MODE_MISMATCH")
        _match_grant(plan, grant, datetime.now(timezone.utc))
        clock = LinuxPaperClock() if plan.startup == "new" else None
        before_prompt = clock.evidence() if clock is not None else None
        if before_prompt is not None:
            before_prompt.validate()
        if args.prompt_credentials:
            scoped_keys = prompt_actual_credentials()
            if clock is not None:
                clock.evidence().elapsed_from(before_prompt)
            _match_grant(plan, grant, datetime.now(timezone.utc))
            outcome = asyncio.run(_run_owned(plan, lambda current: prepare_runtime(current, scoped_keys)))
        else:
            outcome = asyncio.run(_run_owned(
                plan, lambda current: prepare_runtime(current, load_actual_credentials(args.credentials_file)),
            ))
    except ActualActivationDenied:
        parser.exit(2, "ACTUAL_PAPER_ACTIVATION_DISABLED_OR_UNAUTHORIZED\n")
    except Exception:
        parser.exit(2, "ACTUAL_PAPER_PREFLIGHT_OR_SESSION_FAILED\n")
    print(json.dumps(asdict(outcome)))
    return 1 if outcome.status in ("UNRESOLVED", "FAILED") else 0


if __name__ == "__main__":
    # Keep one canonical plan class when the launcher is invoked with -m.
    from adaptive_actual_paper import main as cli_main

    raise SystemExit(cli_main())
