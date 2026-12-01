"""Read-only preflight and hard-disabled entry point for actual-market paper."""

import argparse
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from adaptive_contract_transport import ActualActivationDenied, _require_actual_activation
from adaptive_paper import ActualPaperRuntime, load_adaptive_profile
from adaptive_runner import RunnerPolicy


class ActualPaperPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["paper"]
    startup: Literal["new", "exit-only"]
    owner: UUID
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


def prepare_runtime(plan, credentials):
    """Future launcher composition. Credentials are explicit and held in memory."""
    _require_actual_activation()
    if type(plan) is not ActualPaperPlan:
        raise ValueError("ACTUAL_PAPER_PLAN_REQUIRED")
    plan.preflight()
    return ActualPaperRuntime(
        plan.profile_path, plan.session_db, credentials=credentials,
        safety_directory=plan.safety_directory, owner=plan.owner,
        min_liquidity_usd=plan.runner_policy.min_liquidity_usd, resume=plan.startup == "exit-only",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("--check-config", metavar="ABSOLUTE_PLAN_JSON", type=Path)
    command.add_argument("--start", metavar="ABSOLUTE_PLAN_JSON", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.start is not None:
            _require_actual_activation()
        path = args.check_config
        if (
            not path.is_absolute() or path.resolve() != path or not path.is_file()
            or not path.name.endswith(".actual-paper.json") or path.stat().st_size > 32_768
        ):
            raise ValueError("ACTUAL_PAPER_PLAN_PATH_INVALID")
        ActualPaperPlan.model_validate_json(path.read_bytes()).preflight()
    except ActualActivationDenied:
        parser.exit(2, "ACTUAL_PAPER_ACTIVATION_DISABLED\n")
    except (OSError, ValueError, ValidationError):
        parser.exit(2, "ACTUAL_PAPER_CONFIG_PREFLIGHT_FAILED\n")
    print("ACTUAL_PAPER_CONFIG_STRUCTURE_VALID; ACTIVATION_DISABLED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
