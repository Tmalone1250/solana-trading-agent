"""Offline-only adaptive paper execution and portfolio boundary (CGPT-001)."""

from __future__ import annotations

import fcntl
import json
import math
import os
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat,
    PositiveInt, StringConstraints, ValidationError, model_validator,
)

from adaptive_adverse_store import SCHEMA as EVIDENCE_SAFETY_SCHEMA, AdverseStore
from adaptive_budget import ACTUAL_PROFILE, EVIDENCE_PROFILE, SYNTHETIC_PROFILE, AttemptDenied, CandidateBudget
from adaptive_contract_transport import (
    ActualContractTransport, FixtureContractTransport, _require_actual_activation,
)
from adaptive_evidence_safety import EntrySafetyEvidence, EvidenceSafety, EvidenceSafetyRejected
from adaptive_linux_clock import LinuxPaperClock
from adaptive_mint_evidence import ClockEvidence, mint_provenance
from adaptive_candidate_settlement import (
    NETWORK_FEE_SOL, BoundCandidateQuote, SettlementIdentity, SyntheticSafety, check_entry_quote,
)
from adaptive_quote_transport import (
    candidate_observation, fetch_candidate_quote, fetch_gemini_entry, fetch_pinned_market,
)
from adaptive_quote import CandidateQuote, validate_metis_candidate
from config import LAMPORTS_PER_SOL, SOL_MINT, AgentConfig
from breakout_ignition import normalize_and_filter_candles
from db import AgentDatabase, utc_now
from executor_node import (
    AUTHORITATIVE_APPROVAL_PRICE_SOURCE, E4AValidationError,
    _evaluate_e4b_route_pool, _parse_strict_int,
    _validate_e4a_approval_provenance, _validate_e4a_quote_receipt,
    _validate_e4a_quote_timing_and_expiry, _validate_e4e_pre_execution_safety,
    extract_raw_price_impact, fetch_jupiter_order,
)
from ohlcv_client import OhlcvFetchResult, evaluate_ohlcv_provenance
from state import ActivePosition, FocusState, PendingOrder, is_valid_pool_address
from state_ledger import get_inflight_buy_reservations

Positive = Annotated[FiniteFloat, Field(gt=0)]
Nonnegative = Annotated[FiniteFloat, Field(ge=0)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
AtomicAmount = Annotated[int, Field(gt=0, le=2**63 - 1)]


class AdaptiveRejected(ValueError):
    """The order failed the adaptive paper policy."""


class _OfflineAgentConfig(AgentConfig):
    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        return (init_settings,)


class AdaptivePaperProfile(BaseModel):
    """Strict JSON configuration with synthetic endpoints and no credential inputs."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    execution_mode: Literal["paper"]
    quote_policy: Literal["strict", "metis_candidate"] = "strict"
    starting_sol: Positive = 3.0
    trade_sol: Positive = 0.1
    max_positions: PositiveInt = 10
    max_exposure_sol: Positive = 1.0
    min_cash_sol: Nonnegative = 0.5
    tx_fee_sol: Nonnegative
    daily_loss_fraction: Annotated[FiniteFloat, Field(gt=0, le=1)]
    approval_age_seconds: Positive
    price_age_seconds: Positive
    safety_age_seconds: Positive
    quote_age_seconds: Positive
    max_entry_drift_pct: Nonnegative
    max_negative_entry_drift_pct: Nonnegative
    max_worst_case_drift_pct: Nonnegative
    max_impact_pct: Nonnegative
    max_slippage_bps: Annotated[int, Field(ge=0, le=10000)]
    min_block_headroom: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def validate_budget(self):
        for value in (
            self.starting_sol, self.trade_sol, self.max_exposure_sol,
            self.min_cash_sol, self.tx_fee_sol,
        ):
            atoms = Decimal(str(value)) * LAMPORTS_PER_SOL
            if atoms != atoms.to_integral_value() or atoms > 2**53 - 1:
                raise ValueError("SOL amounts must be representable in atomic units")
        if self.trade_sol > self.max_exposure_sol:
            raise ValueError("Trade size exceeds the nominal exposure limit")
        if self.starting_sol < self.trade_sol + self.tx_fee_sol + self.min_cash_sol:
            raise ValueError("Starting cash cannot fund one trade, fee and reserve")
        return self

    def execution_checks(self) -> AgentConfig:
        return _OfflineAgentConfig(
            EXECUTION_MODE="paper",
            JUPITER_BASE_URL="https://jupiter.invalid",
            JUPITER_TOKENS_V2_BASE_URL="https://tokens.invalid",
            RUGCHECK_BASE_URL="https://rugcheck.invalid",
            SOLANA_RPC_URL="https://rpc.invalid",
            WHALE_STRATEGY_ENABLED=False,
            ENABLE_X_DISCOVERY=False,
            ENABLE_HELIUS_WHALE_WEBHOOK=False,
            MAX_BUY_APPROVAL_AGE_SECONDS=self.approval_age_seconds,
            MAX_APPROVAL_PRICE_AGE_SECONDS=self.price_age_seconds,
            PRE_EXECUTION_SAFETY_TTL_SECONDS=self.safety_age_seconds,
            MAX_QUOTE_AGE_SECONDS=self.quote_age_seconds,
            MAX_ENTRY_PRICE_DRIFT_PCT=self.max_entry_drift_pct,
            MAX_NEGATIVE_ENTRY_DRIFT_PCT=self.max_negative_entry_drift_pct,
            MAX_WORST_CASE_ENTRY_DRIFT_PCT=self.max_worst_case_drift_pct,
            MAX_ENTRY_PRICE_IMPACT_PCT=self.max_impact_pct,
            MAX_ACCEPTED_SLIPPAGE_BPS=self.max_slippage_bps,
            MIN_BLOCK_HEIGHT_HEADROOM=self.min_block_headroom,
            REQUIRE_PINNED_POOL_ROUTE_IN_PAPER=True,
        )


def load_adaptive_profile(
    config_path: Path, db_path: Path, *, resume: bool = False,
) -> AdaptivePaperProfile:
    if not config_path.is_absolute() or not config_path.name.endswith(".adaptive.json"):
        raise ValueError("Specify an absolute .adaptive.json profile path")
    if config_path.resolve() != config_path or not config_path.is_file():
        raise ValueError("Expected a regular, canonical adaptive profile file")
    profile = AdaptivePaperProfile.model_validate_json(config_path.read_bytes())
    if (
        not db_path.is_absolute()
        or not db_path.name.endswith(".adaptive.duckdb")
        or db_path.resolve() != db_path
        or not db_path.parent.parent.is_dir()
    ):
        raise ValueError("Specify an absolute, canonical .adaptive.duckdb path")
    if resume:
        if not db_path.is_file() or db_path.stat().st_nlink != 1:
            raise ValueError("Expected a dedicated adaptive database file")
    elif db_path.parent.exists():
        raise ValueError("New adaptive databases require a new directory")
    return profile


class _AdaptiveInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class EntryApproval(_AdaptiveInput):
    order_id: UUID
    mint: Name
    symbol: Name
    pool: Name
    dex: Name
    evidence_version: PositiveInt
    amount_atomic: AtomicAmount
    approved_at: AwareDatetime
    price_observed_at: AwareDatetime
    price_native: Positive
    decimals: Annotated[int, Field(ge=0, le=18)]


class AdaptiveBuy(_AdaptiveInput):
    side: Literal["BUY"] = "BUY"
    order_id: UUID
    mint: Name
    evidence_version: PositiveInt


class AdaptiveSell(_AdaptiveInput):
    side: Literal["SELL"] = "SELL"
    order_id: UUID
    lifecycle_id: UUID
    position_version: PositiveInt
    amount_atomic: AtomicAmount
    reason: Literal["PROTECTION", "DISCRETIONARY_EXIT"]
    evidence_expires_at: AwareDatetime | None = None


class PositionObservation(_AdaptiveInput):
    observed_at: AwareDatetime
    mark_sol: Nonnegative | None
    liquidity_usd: Nonnegative | None


@dataclass(frozen=True)
class CandleEvidence:
    pool: str
    interval_seconds: Literal[60, 300]
    candle_open_epoch: int
    fetch: OhlcvFetchResult


@dataclass(frozen=True)
class _Approval:
    evidence: EntryApproval
    candle: CandleEvidence | None
    synthetic_safety: SyntheticSafety | None = None
    safety_evidence: EntrySafetyEvidence | None = None
    evidence_clock: ClockEvidence | None = None


class AdaptivePaperRuntime:
    """Single-owner offline seam. All transport calls go through the injected mock handler."""

    _budget_profile = SYNTHETIC_PROFILE
    _evidence_safety = None
    _contract_fixture = None
    _planned_session_id = None
    _continuous_actual = False

    def __init__(
        self, config_path: Path, db_path: Path, *, handler, resume: bool = False,
        clock=None, monotonic_clock=monotonic, synthetic_safety=None, synthetic_resume=False,
    ):
        self._synthetic_safety = synthetic_safety
        self._clock = clock or (lambda: utc_now())
        self._monotonic = monotonic_clock
        self.profile = load_adaptive_profile(config_path, db_path, resume=resume)
        self._check_runtime_profile()
        if not callable(handler):
            raise TypeError("An offline HTTP handler is required")
        self._recovered_candidate = self._candidate and resume
        if self._recovered_candidate and (synthetic_resume is not True or not callable(clock)):
            raise AdaptiveRejected("CANDIDATE_RESUME_DISABLED")
        self._config = self.profile.execution_checks()
        self._transport = httpx.MockTransport(handler)
        self._approvals: dict[str, _Approval] = {}
        self._evidence_versions: dict[str, int] = {}
        self._exit_claims: set[str] = set()
        self._protection_degraded = self._recovered_candidate
        self._protection_owner = None
        self._directory_fd = self._own_directory(db_path, resume)
        try:
            self._db = self._open_database(db_path, resume)
        except BaseException:
            os.close(self._directory_fd)
            raise
        try:
            if self._recovered_candidate:
                self._validate_candidate_ledger()
            self._candidate_budget = (
                CandidateBudget(self._monotonic, wall_clock=self._clock,
                                connection=self._db._conn, lock=self._db._lock,
                                resume=self._recovered_candidate, profile=self._budget_profile,
                                session_id=self._planned_session_id, continuous=self._continuous_actual)
                if self._candidate else None
            )
            if self._recovered_candidate:
                self._reconcile_candidate_exit()
        except BaseException:
            self.close()
            raise

    def _check_runtime_profile(self):
        pass

    def _ownership_profile(self):
        omitted = {"quote_policy"} if self.profile.quote_policy == "strict" else None
        return self.profile.model_dump_json(exclude=omitted)

    @property
    def _candidate(self):
        return self.profile.quote_policy == "metis_candidate"

    @property
    def _candidate_transport(self):
        return self._contract_fixture or self._transport

    @property
    def _network_fee(self):
        return NETWORK_FEE_SOL if self._candidate else self.profile.tx_fee_sol

    def _candidate_safety_for(self, mint, now):
        if not callable(self._synthetic_safety):
            raise AdaptiveRejected("SYNTHETIC_SAFETY_UNAVAILABLE")
        try:
            evidence = self._synthetic_safety(mint)
            if type(evidence) is not SyntheticSafety:
                raise AdaptiveRejected("SYNTHETIC_SAFETY_UNAVAILABLE")
            clean = SyntheticSafety.model_validate(evidence.model_dump())
        except ValidationError:
            raise AdaptiveRejected("SYNTHETIC_SAFETY_MALFORMED") from None
        clean.assert_safe(mint, now)
        return clean

    def candidate_session_pnl(self):
        # Each candidate settlement records only its incremental PnL contribution.
        total = self._db._conn.execute(
            "SELECT sum(CAST(json_extract(quote, '$.session_pnl_delta_sol') AS DECIMAL(20,9))) "
            "FROM adaptive_fills"
        ).fetchone()[0]
        return total if total is not None else Decimal(0)

    def _candidate_loss_check(self):
        if self.candidate_session_pnl() <= Decimal("-0.03"):
            raise AdaptiveRejected("CANDIDATE_SESSION_LOSS_HIT")

    def _require_candidate_entry_reserve(self):
        if self._recovered_candidate:
            raise AdaptiveRejected("CANDIDATE_RECOVERY_EXIT_ONLY")
        if self._protection_degraded or self._pending_candidate_exit():
            raise AdaptiveRejected("CANDIDATE_PROTECTION_DEGRADED")
        try:
            self._candidate_budget.require_entry_reserve()
        except AttemptDenied as exc:
            raise AdaptiveRejected(str(exc)) from None

    @staticmethod
    def _settlement_identity(order, request, *, approval=None, decimals=None):
        buying = type(request) is AdaptiveBuy
        return SettlementIdentity(
            request.order_id, request.order_id if buying else request.lifecycle_id,
            request.evidence_version if buying else request.position_version, order.side,
            SOL_MINT if buying else order.mint, order.mint if buying else SOL_MINT,
            order.amount_atomic, approval.decimals if buying else decimals, order.pair_address, order.dex_id,
            (approval.approved_at, approval.price_observed_at, approval.price_native) if buying else None,
        )

    def _own_directory(self, db_path: Path, resume: bool) -> int:
        if not resume:
            db_path.parent.mkdir(mode=0o700, exist_ok=False)
        fd = os.open(db_path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _open_database(self, db_path: Path, resume: bool) -> AgentDatabase:
        marker = db_path.parent / ".chibi-adaptive-paper"
        # Preserve ownership markers for strict-mode databases created before policy selection.
        digest = sha256(self._ownership_profile().encode()).hexdigest()
        expected_marker = f"CGPT-001\n{db_path.name}\n{digest}\n"
        if resume and (
            marker.is_symlink() or not marker.is_file() or marker.read_text() != expected_marker
            or Path(f"{db_path}.wal").is_symlink()
        ):
            raise ValueError("Adaptive database ownership or profile does not match")
        db = AgentDatabase(
            str(db_path), starting_sol=self.profile.starting_sol, initialize=not self._recovered_candidate,
        )
        try:
            if resume:
                db._conn.execute("SELECT order_id FROM adaptive_fills LIMIT 0")
                db._conn.execute("SELECT status FROM adaptive_exit_attempts LIMIT 0")
            else:
                db._conn.execute(
                    "CREATE TABLE adaptive_fills (order_id VARCHAR PRIMARY KEY, mint VARCHAR, side VARCHAR, quote JSON)"
                )
                db._conn.execute(
                    "CREATE TABLE adaptive_exit_attempts (order_id VARCHAR, lifecycle_id VARCHAR, "
                    "attempted_at TIMESTAMPTZ, status VARCHAR)"
                )
                if self._candidate:
                    db._conn.execute(
                        "CREATE TABLE adaptive_candidate_protection ("
                        "id INTEGER PRIMARY KEY CHECK (id = 1), hard_loss VARCHAR NOT NULL)"
                    )
                    db._conn.execute(
                        "CREATE TABLE adaptive_candidate_exits ("
                        "lifecycle_id UUID PRIMARY KEY, order_id UUID NOT NULL UNIQUE, "
                        "position_version BIGINT NOT NULL, quantity BIGINT NOT NULL, "
                        "trigger VARCHAR NOT NULL)"
                    )
                with marker.open("x") as stream:
                    stream.write(expected_marker)
        except BaseException:
            db.close()
            raise
        return db

    def _candidate_hard_loss(self, requested=None):
        db = self._db
        with db._lock:
            rows = db._conn.execute(
                "SELECT id, hard_loss FROM adaptive_candidate_protection LIMIT 2"
            ).fetchall()
            if not rows:
                if requested is not None and not self._recovered_candidate:
                    db._conn.execute("INSERT INTO adaptive_candidate_protection VALUES (1, ?)", [str(requested)])
                    return requested
                if requested is not None:
                    raise AdaptiveRejected("CANDIDATE_RECOVERY_PROTECTION_CONFIG_MISSING")
                return None
            try:
                if len(rows) == 1 and rows[0][0] == 1:
                    value = Decimal(rows[0][1])
                    if value.is_finite() and 0 < value <= 1 and (requested is None or requested == value):
                        return value
            except (InvalidOperation, TypeError):
                pass
            raise AdaptiveRejected("INVALID_CANDIDATE_PROTECTION_CONFIG")

    def _validate_candidate_ledger(self):
        """Reconcile the owned fixture book against immutable fills before accepting resume."""
        db = self._db
        conn = db._conn
        state = self.portfolio()
        positions = state["chart_positions"]
        if state["whale_positions"] or len(positions) > 1 or get_inflight_buy_reservations(db.db_path):
            raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_EXPOSURE")
        self._candidate_hard_loss()
        fills = {}
        open_fills = {}
        trade_evidence = Counter()
        cash_atoms = round(self.profile.starting_sol * LAMPORTS_PER_SOL)
        quote_source = (
            "ACTUAL_METIS_PAPER_ORDER" if self._budget_profile == ACTUAL_PROFILE else "SYNTHETIC_METIS_ORDER"
        )
        fee_atoms = round(self._network_fee * LAMPORTS_PER_SOL)
        for order_id, mint, side, raw in conn.execute(
            "SELECT order_id, mint, side, quote FROM adaptive_fills ORDER BY rowid LIMIT 206"
        ).fetchall():
            if len(fills) >= 205 or order_id in fills:
                raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_FILLS")
            fill = json.loads(raw)
            lifecycle = fill["lifecycle_id"]
            qty, out = fill["input_atomic"], fill["simulated_output"]
            pool, dex, decimals = (fill[key] for key in ("observation_pool", "observation_dex", "decimals"))
            if (
                side not in ("BUY", "SELL") or fill["source"] != quote_source
                or (fill["order_id"], fill["side"]) != (order_id, side)
                or str(UUID(order_id)) != order_id or str(UUID(lifecycle)) != lifecycle
                or not is_valid_pool_address(mint) or not is_valid_pool_address(pool, mint=mint)
                or not isinstance(dex, str) or not dex
                or type(decimals) is not int or not 0 <= decimals <= 18
                or any(type(amount) is not int or amount <= 0 for amount in (qty, out, fill["version"]))
                or (fill["input_mint"], fill["output_mint"]) != (
                    (SOL_MINT, mint) if side == "BUY" else (mint, SOL_MINT)
                )
            ):
                raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_FILLS")
            if side == "BUY":
                if lifecycle != order_id or open_fills:
                    raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_BUY")
                open_fills[lifecycle] = (mint, pool, dex, decimals, out, qty)
                cash_atoms -= qty + fee_atoms
                pnl_atoms = -fee_atoms
            else:
                entry = open_fills.pop(lifecycle, None)
                if entry is None or entry[:5] != (mint, pool, dex, decimals, qty):
                    raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_SELL")
                cash_atoms += out - fee_atoms
                pnl_atoms = out - fee_atoms - entry[-1]
            if fill["session_pnl_delta_sol"] != pnl_atoms / LAMPORTS_PER_SOL:
                raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_PNL")
            fills[order_id] = fill
            trade_pnl = None if side == "BUY" else pnl_atoms / LAMPORTS_PER_SOL
            trade_evidence[side, mint, qty, out, pool, dex, trade_pnl] += 1
        trades = conn.execute(
            "SELECT side, mint, in_amount, out_amount, pair_address, dex_id, pnl_sol, mode, strategy, "
            "tx_fee_sol, fee_status FROM trades LIMIT 206"
        ).fetchall()
        if (
            any(row[7:] != ("paper", "ADAPTIVE_PAPER", self._network_fee, "PAPER_ASSUMED") for row in trades)
            or Counter(row[:7] for row in trades) != trade_evidence
            or cash_atoms < 0 or cash_atoms != round(state["sol_balance"] * LAMPORTS_PER_SOL)
            or len(positions) != len(open_fills)
        ):
            raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_LEDGER")
        for position in positions:
            lifecycle = position["lifecycle_id"]
            current = (
                position["mint"], position["pair_address"], position["dex_id"], position["decimals"],
                position["token_amount"], round(position["remaining_cost_basis_sol"] * LAMPORTS_PER_SOL),
            )
            if (
                open_fills.get(lifecycle) != current or position["entry_fee_sol"] != self._network_fee
                or type(position["position_version"]) is not int or position["position_version"] < 1
            ):
                raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_POSITION")
        pending = conn.execute(
            "SELECT lifecycle_id, order_id, position_version, quantity, trigger "
            "FROM adaptive_candidate_exits LIMIT 2"
        ).fetchall()
        if len(pending) > 1:
            raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_INTENT")
        for lifecycle, order_id, version, qty, trigger in pending:
            fill = fills.get(str(order_id))
            if (
                trigger not in ("HARD_STOP", "SESSION_SHUTDOWN") or lifecycle == order_id
                or version is None or version < 1 or qty is None or qty < 1
            ):
                raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_INTENT")
            if fill is not None:
                if (
                    str(lifecycle) in open_fills or
                    (fill["side"], fill["lifecycle_id"], fill["version"], fill["input_atomic"])
                    != ("SELL", str(lifecycle), version, qty)
                ):
                    raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_INTENT")
            elif not positions or (
                positions[0]["lifecycle_id"] != str(lifecycle)
                or positions[0]["token_amount"] != qty or positions[0]["position_version"] < version
            ):
                raise AdaptiveRejected("INVALID_CANDIDATE_RECOVERY_INTENT")

    def close(self) -> None:
        if self._directory_fd is not None:
            self._db.close()
            os.close(self._directory_fd)
            self._directory_fd = None

    def portfolio(self) -> dict:
        return self._db.get_state(persist_daily_rollover=False)

    def closed_trades(self) -> list[dict]:
        return self._db.get_recent_closed_trades()

    def _check_candle(self, approval: EntryApproval, candle: CandleEvidence, now: datetime) -> None:
        if candle.pool != approval.pool or candle.interval_seconds not in (60, 300):
            raise AdaptiveRejected("CANDLE_POOL_OR_INTERVAL_MISMATCH")
        as_of = approval.approved_at.timestamp()
        ok, _ = evaluate_ohlcv_provenance(
            candle.fetch, decision_timestamp=now.timestamp(),
            max_cache_age_seconds=self.profile.price_age_seconds, clock_skew_seconds=0,
        )
        fetched_at = candle.fetch.fetched_at
        if not ok or not isinstance(fetched_at, (int, float)) or not math.isfinite(fetched_at):
            raise AdaptiveRejected("INELIGIBLE_CANDLE_PROVENANCE")
        closed_at = candle.candle_open_epoch + candle.interval_seconds
        if not (0 < closed_at <= candle.fetch.last_ok_at <= fetched_at <= as_of):
            raise AdaptiveRejected("CANDLE_NOT_CLOSED_AT_OBSERVATION")
        rows, _, _ = normalize_and_filter_candles(
            candle.fetch.candles, bar_minutes=candle.interval_seconds // 60,
            decision_timestamp=as_of,
        )
        if not any(row["timestamp"] == candle.candle_open_epoch for row in rows):
            raise AdaptiveRejected("CANDLE_MISSING_FROM_EVIDENCE")

    def approve(
        self, approval: EntryApproval, *, candle: CandleEvidence | None = None,
        synthetic_safety: SyntheticSafety | None = None,
    ) -> None:
        """Register the authoritative version produced by an upstream deterministic caller."""
        if self._evidence_safety is not None:
            raise AdaptiveRejected("EVIDENCE_RUNTIME_COLLECTION_REQUIRED")
        approval = EntryApproval.model_validate(approval.model_dump())
        if (
            approval.mint == SOL_MINT
            or not is_valid_pool_address(approval.mint)
            or not is_valid_pool_address(approval.pool, mint=approval.mint)
        ):
            raise AdaptiveRejected("INVALID_CANONICAL_POOL_OR_MINT")
        if approval.amount_atomic != round(self.profile.trade_sol * LAMPORTS_PER_SOL):
            raise AdaptiveRejected("INVALID_TRADE_SIZE")
        if synthetic_safety is not None:
            if not self._candidate or type(synthetic_safety) is not SyntheticSafety:
                raise AdaptiveRejected("SYNTHETIC_SAFETY_UNAVAILABLE")
            synthetic_safety = SyntheticSafety.model_validate(synthetic_safety.model_dump())
            synthetic_safety.assert_safe(approval.mint, self._clock())
        snapshot = _Approval(approval, deepcopy(candle), synthetic_safety)
        self._validate_approval(snapshot, self._clock())
        with self._db._lock:
            self._register_approval(snapshot)

    def _register_approval(self, snapshot):
        approval = snapshot.evidence
        if approval.evidence_version <= self._evidence_versions.get(approval.mint, 0):
            raise AdaptiveRejected("EVIDENCE_VERSION_NOT_ADVANCED")
        self._evidence_versions[approval.mint] = approval.evidence_version
        self._approvals[approval.mint] = snapshot

    def _check_evidence_safety(self, snapshot, *, quote=None):
        return self._evidence_safety.check(
            snapshot.safety_evidence, snapshot.evidence, snapshot.evidence_clock, quote=quote,
        )

    def invalidate_approval(self, mint: str, version: int) -> bool:
        """Revoke an approval when newer evidence cannot support an entry."""
        if not is_valid_pool_address(mint) or type(version) is not int:
            return False
        with self._db._lock:
            if version <= self._evidence_versions.get(mint, 0):
                return False
            self._evidence_versions[mint] = version
            self._approvals.pop(mint, None)
            return True

    def _validate_approval(self, snapshot: _Approval, now: datetime) -> PendingOrder:
        a = snapshot.evidence
        if self._candidate and now.utcoffset() is None:
            raise AdaptiveRejected("INVALID_CANDIDATE_CLOCK")
        if self._candidate and (now - a.price_observed_at).total_seconds() > 15:
            raise AdaptiveRejected("CANDIDATE_APPROVAL_OR_MARK_STALE")
        if not a.price_observed_at <= a.approved_at <= now:
            raise AdaptiveRejected("APPROVAL_TIME_ORDER_INVALID")
        if snapshot.candle is not None:
            self._check_candle(a, snapshot.candle, now)
        order = PendingOrder(
            side="BUY", mint=a.mint, symbol=a.symbol, pair_address=a.pool, dex_id=a.dex,
            amount_atomic=a.amount_atomic, reason="ADAPTIVE_ENTRY", strategy="ADAPTIVE_PAPER",
            target_state_after_fill=FocusState.IN_POSITION,
            approved_at=a.approved_at.isoformat(), approval_price_observed_at=a.price_observed_at.isoformat(),
            approval_pair_address=a.pool, approval_price_native=a.price_native,
            approval_price_source=AUTHORITATIVE_APPROVAL_PRICE_SOURCE, token_decimals=a.decimals,
        )
        _validate_e4a_approval_provenance(order, self._config, now_dt=now, adaptive=True)
        return order

    def forget_approval(self, mint: str) -> None:
        """Release scheduler bookkeeping after its only candidate and worker are retired."""
        with self._db._lock:
            self._approvals.pop(mint, None)
            self._evidence_versions.pop(mint, None)

    def _position(self, lifecycle_id: str) -> dict | None:
        book = self._db.get_state()["chart_positions"]
        return next((p for p in book if p.get("lifecycle_id") == lifecycle_id), None)

    def observe(self, lifecycle_id: UUID, version: int, observation: PositionObservation) -> bool:
        """Patch mark-only data against the current lifecycle and version under lock."""
        observation = PositionObservation.model_validate(observation.model_dump())
        observed_at = observation.observed_at
        if observed_at > self._clock() or type(version) is not int:
            return False
        identity = str(lifecycle_id)
        db = self._db
        with db._lock:
            position = self._position(identity)
            if (
                position is None or position["position_version"] != version
                or identity in self._exit_claims
                or observed_at < datetime.fromisoformat(position["opened_at"])
                or (position.get("observation") and observed_at <= datetime.fromisoformat(
                    position["observation"]["observed_at"]
                ))
            ):
                return False
            position["position_version"] = version + 1
            position["observation"] = observation.model_dump(mode="json")
            book = db.get_state()["chart_positions"]
            book = [position if p.get("lifecycle_id") == identity else p for p in book]
            db.update_lane_positions_only(lane="chart", positions=book)
            return True

    def _pending_candidate_exit(self):
        return self._db._conn.execute(
            "SELECT lifecycle_id, order_id, position_version, quantity, trigger "
            "FROM adaptive_candidate_exits LIMIT 1"
        ).fetchone()

    def _protection_request(self, lifecycle, trigger=None):
        """Persist the intent before quote I/O and rebind only its current version."""
        db = self._db
        with db._lock:
            pending = self._pending_candidate_exit()
            if pending:
                previous_lifecycle, order_id, version, quantity, trigger = pending
                if previous_lifecycle != lifecycle:
                    raise AdaptiveRejected("CANDIDATE_EXIT_LIFECYCLE_CHANGED")
                self._assert_unfilled(order_id)
            elif trigger is None:
                return None
            position = self._position(str(lifecycle))
            if position is None:
                raise AdaptiveRejected("CANDIDATE_EXIT_POSITION_UNAVAILABLE")
            current_version = position["position_version"]
            current_quantity = position["token_amount"]
            if pending is None:
                order_id = uuid4()
                db._conn.execute(
                    "INSERT INTO adaptive_candidate_exits VALUES (?, ?, ?, ?, ?)",
                    [str(lifecycle), str(order_id), current_version, current_quantity, trigger],
                )
            elif current_quantity != quantity or current_version < version:
                raise AdaptiveRejected("CANDIDATE_EXIT_QUANTITY_OR_VERSION_CHANGED")
            elif current_version != version:
                db._conn.execute(
                    "UPDATE adaptive_candidate_exits SET position_version = ? WHERE lifecycle_id = ?",
                    [current_version, str(lifecycle)],
                )
            return AdaptiveSell(
                order_id=order_id, lifecycle_id=lifecycle, position_version=current_version,
                amount_atomic=current_quantity, reason="PROTECTION",
            )

    def _reconcile_candidate_exit(self):
        """Clear settled intent only after the atomic fill exists and exposure is gone."""
        db = self._db
        with db._lock:
            pending = self._pending_candidate_exit()
            if pending and self._position(str(pending[0])) is None and db._conn.execute(
                "SELECT 1 FROM adaptive_fills WHERE order_id = ? AND side = 'SELL'",
                [str(pending[1])],
            ).fetchone():
                db._conn.execute(
                    "DELETE FROM adaptive_candidate_exits WHERE lifecycle_id = ?", [str(pending[0])],
                )
                return True
            return False

    async def _protection_market(self, position):
        return await fetch_pinned_market(
            self._candidate_transport, self._candidate_budget, self._clock, protection=True,
            pool=position["pair_address"], mint=position["mint"], dex=position["dex_id"],
        )

    async def inspect_candidate_quote(
        self, order: PendingOrder,
    ) -> CandidateQuote:
        """Inspect a quote using ordinary capacity, including SELL previews."""
        if self._candidate:
            with self._db._lock:
                if self._exit_claims or self._pending_candidate_exit():
                    raise AdaptiveRejected("EXIT_ALREADY_IN_FLIGHT")
        return await self._candidate_quote(order, protection=False)

    async def _candidate_quote(self, order: PendingOrder, *, protection: bool) -> CandidateQuote:

        if not self._candidate or order.side not in ("BUY", "SELL"):
            raise AdaptiveRejected("CANDIDATE_POLICY_REQUIRED")
        if not is_valid_pool_address(order.pair_address, mint=order.mint) or not order.dex_id:
            raise AdaptiveRejected("INVALID_OBSERVATION_IDENTITY")
        is_buy = order.side == "BUY"
        input_mint, output_mint = (SOL_MINT, order.mint) if is_buy else (order.mint, SOL_MINT)
        evidence_buy = is_buy and self._evidence_safety is not None
        if evidence_buy:
            sample = self._evidence_safety.entry_clock()
            started_at, observed_at = sample.monotonic, sample.utc
        else:
            started_at, observed_at = self._monotonic(), self._clock()
        if not math.isfinite(started_at) or observed_at.utcoffset() is None:
            raise AdaptiveRejected("INVALID_CANDIDATE_CLOCK")
        try:
            response = await fetch_candidate_quote(
                self._candidate_transport, self._candidate_budget, self._clock,
                input_mint=input_mint, output_mint=output_mint, amount=order.amount_atomic,
                protection=protection,
            )
        except AttemptDenied as exc:
            raise AdaptiveRejected(str(exc)) from None
        finally:
            if evidence_buy:
                received = self._evidence_safety.entry_clock()
        receipt = validate_metis_candidate(
            response, input_mint=input_mint, output_mint=output_mint, amount=order.amount_atomic,
            observed_at=observed_at, started_at=started_at,
        )
        # The candidate transport has no qualified block-height source.
        if receipt.last_valid_block_height is not None:
            raise AdaptiveRejected("CANDIDATE_BLOCK_EXPIRY_UNVERIFIABLE")
        now, tick = (received.utc, received.monotonic) if evidence_buy else (self._clock(), self._monotonic())
        if now.utcoffset() is None or now < observed_at:
            raise AdaptiveRejected("INVALID_CANDIDATE_CLOCK")
        receipt.assert_current(now, tick)
        return receipt

    async def _quote(self, order: PendingOrder, client: httpx.AsyncClient) -> tuple[dict, int, datetime]:
        is_buy = order.side == "BUY"
        input_mint, output_mint = (SOL_MINT, order.mint) if is_buy else (order.mint, SOL_MINT)
        requested_at = self._clock()
        response = await fetch_jupiter_order(
            input_mint=input_mint, output_mint=output_mint, amount_atomic=order.amount_atomic,
            config=self._config, client=client,
        )
        if (
            not isinstance(response, dict)
            or response.get("inputMint") != input_mint
            or response.get("outputMint") != output_mint
            or _parse_strict_int(response.get("inAmount"), "IN_AMOUNT") != order.amount_atomic
        ):
            raise AdaptiveRejected("QUOTE_IDENTITY_OR_QUANTITY_MISMATCH")
        out = _parse_strict_int(response.get("outAmount"), "OUT_AMOUNT")
        threshold = _parse_strict_int(response.get("otherAmountThreshold"), "OTHER_AMOUNT_THRESHOLD")
        if not threshold <= out <= 2**53 - 1:
            raise AdaptiveRejected("INVALID_QUOTE_OUTPUT_BOUNDS")
        _, _, _, rejection = _evaluate_e4b_route_pool(order, response)
        if rejection:
            raise AdaptiveRejected(rejection)
        target_key = "outputMint" if is_buy else "inputMint"
        if not any(hop["swapInfo"].get(target_key) == order.mint for hop in response["routePlan"]):
            raise AdaptiveRejected("WRONG_TARGET_ROUTE_DIRECTION")
        if is_buy:
            await _validate_e4a_quote_receipt(
                order, response, out, self._config, quote_received_at=requested_at,
                client=client, adaptive=True, now_dt=self._clock(),
            )
        else:
            await _validate_e4a_quote_timing_and_expiry(
                response, self._config, quote_received_at=requested_at, client=client,
                stage="PAPER_EXIT", is_live=False, now_dt=self._clock(),
            )
        return response, out, requested_at

    def _assert_unfilled(self, order_id: UUID) -> None:
        if self._db._conn.execute(
            "SELECT 1 FROM adaptive_fills WHERE order_id = ?", [str(order_id)]
        ).fetchone():
            raise AdaptiveRejected("ORDER_ALREADY_SETTLED")

    def _assert_quote_age(self, requested_at: datetime) -> None:
        if (self._clock() - requested_at).total_seconds() > self.profile.quote_age_seconds:
            raise AdaptiveRejected("STALE_QUOTE_AT_SETTLEMENT")

    async def execute(self, request: AdaptiveBuy | AdaptiveSell) -> None:
        # Type and validation block legacy, partial, reentry and malformed constructed orders.
        async with httpx.AsyncClient(transport=self._transport, trust_env=False) as client:
            if type(request) is AdaptiveBuy:
                await self._buy(AdaptiveBuy.model_validate(request.model_dump()), client)
            elif type(request) is AdaptiveSell:
                await self._sell(AdaptiveSell.model_validate(request.model_dump()), client)
            else:
                raise TypeError("Expected an explicitly typed adaptive BUY or full SELL")

    async def _buy(self, request: AdaptiveBuy, client: httpx.AsyncClient) -> None:
        db = self._db
        fee = self._network_fee
        with db._lock:
            self._assert_unfilled(request.order_id)
            snapshot = self._approvals.get(request.mint)
            if snapshot is None or (
                snapshot.evidence.evidence_version != request.evidence_version
                or snapshot.evidence.order_id != request.order_id
            ):
                raise AdaptiveRejected("MISSING_OR_STALE_APPROVAL")
            now = self._check_evidence_safety(snapshot).utc if self._evidence_safety else self._clock()
            order = self._validate_approval(snapshot, now)
            if db._conn.execute(
                "SELECT 1 FROM adaptive_fills WHERE side = 'BUY' AND mint = ?", [request.mint]
            ).fetchone():
                raise AdaptiveRejected("REENTRY_DISABLED")
            if self._candidate:
                self._candidate_loss_check()
                self._require_candidate_entry_reserve()
            slots = 1 if self._candidate else self.profile.max_positions
            spent = order.amount_atomic / LAMPORTS_PER_SOL
            reservation, rejection = db.reserve_buy_slot(
                lane="chart", mint=request.mint, required_sol=spent, tx_fee_sol=fee,
                max_lane_positions=slots, max_open_positions=slots,
                daily_max_loss_pct=self.profile.daily_loss_fraction,
                paper_min_sol_reserve=self.profile.min_cash_sol,
                max_nominal_exposure_sol=self.profile.max_exposure_sol,
            )
            if reservation is None:
                raise AdaptiveRejected(rejection)
        try:
            safety_started = self._clock()
            candidate = safety = None
            if self._candidate:
                if self._evidence_safety is not None:
                    safety = snapshot.safety_evidence
                else:
                    safety = snapshot.synthetic_safety
                    if safety is None:
                        safety = self._candidate_safety_for(order.mint, safety_started)
                    safety.assert_safe(order.mint, safety_started)
                identity = self._settlement_identity(order, request, approval=snapshot.evidence)
                candidate = BoundCandidateQuote(
                    identity, await self._candidate_quote(order, protection=False),
                )
                out, quote, requested_at = candidate.quote.simulated_output, None, candidate.quote.observed_at
            else:
                await _validate_e4e_pre_execution_safety(
                    order, config=self._config, db=db, client=client, adaptive=True, now_dt=self._clock(),
                )
                quote, out, requested_at = await self._quote(order, client)
            with db._lock:
                self._assert_unfilled(request.order_id)
                if self._approvals.get(request.mint) is not snapshot:
                    raise AdaptiveRejected("APPROVAL_SUPERSEDED")
                now = self._check_evidence_safety(snapshot).utc if self._evidence_safety else self._clock()
                current_order = self._validate_approval(snapshot, now)
                if candidate is not None:
                    identity = self._settlement_identity(current_order, request, approval=snapshot.evidence)
                    self._candidate_loss_check()
                    price = (
                        safety.market.price_native if type(safety) is EntrySafetyEvidence else snapshot.evidence.price_native
                    )
                    check_entry_quote(candidate, price)
                else:
                    self._assert_quote_age(requested_at)
                if candidate is None and (now - safety_started).total_seconds() > self.profile.safety_age_seconds:
                    raise AdaptiveRejected("STALE_EXECUTION_SAFETY")
                state = db.get_state()
                if state["daily_pnl_sol"] <= -state["daily_start_sol"] * self.profile.daily_loss_fraction:
                    raise AdaptiveRejected("DAILY_MAX_LOSS_HIT_AT_SETTLEMENT")
                reserved_atoms = sum(
                    round(item["sol_amount"] * LAMPORTS_PER_SOL)
                    for item in get_inflight_buy_reservations(db.db_path)
                    if item["owner_active"]
                )
                free_atoms = round(state["sol_balance"] * LAMPORTS_PER_SOL) - reserved_atoms
                if free_atoms < round(self.profile.min_cash_sol * LAMPORTS_PER_SOL):
                    raise AdaptiveRejected("INSUFFICIENT_SOL_WITH_PAPER_RESERVE_AT_SETTLEMENT")
                opened = now.isoformat()
                position = ActivePosition(
                    mint=order.mint, symbol=order.symbol, token_amount=out, decimals=order.token_decimals,
                    entry_sol=spent, opened_at=opened, pair_address=order.pair_address, dex_id=order.dex_id,
                    strategy=order.strategy, entry_fee_sol=fee, accumulated_fees_sol=fee,
                    fee_accounting_status="PAPER_ASSUMED",
                ).model_dump()
                position.update(lifecycle_id=str(request.order_id), position_version=1)
                self._settle(
                    request.order_id, order, opened, quote, requested_at, out, spent, -spent - fee, -fee, position,
                    candidate=candidate, identity=identity if candidate else None, safety=safety,
                    entry_snapshot=snapshot,
                )
        finally:
            db.release_buy_reservation(reservation)

    def _check_exit_evidence(self, request: AdaptiveSell) -> None:
        expiry = request.evidence_expires_at
        if expiry is not None and self._clock() >= expiry:
            raise AdaptiveRejected("EXIT_EVIDENCE_EXPIRED")

    async def estimate_exit(self, request: AdaptiveSell) -> dict | None:
        """Validate a full-size quote for observation, without claiming or settling an exit."""
        if self.profile.quote_policy != "strict":
            raise AdaptiveRejected("CANDIDATE_PREVIEW_DISABLED")
        with self._db._lock:
            position = self._position(str(request.lifecycle_id))
            if not position or position["position_version"] != request.position_version:
                return None
            if position["token_amount"] != request.amount_atomic:
                return None
        order = self._exit_order(request, position)
        async with httpx.AsyncClient(transport=self._transport, trust_env=False) as client:
            quote, out, requested_at = await self._quote(order, client)
        with self._db._lock:
            if self._position(str(request.lifecycle_id)) != position:
                return None
            self._assert_quote_age(requested_at)
        return {"gross_sol": out / LAMPORTS_PER_SOL, "observed_at": requested_at,
                "source": "JUPITER_ORDER", "router": quote["router"],
                "pool": position["pair_address"], "quantity": order.amount_atomic}

    @staticmethod
    def _exit_order(request: AdaptiveSell, position: dict) -> PendingOrder:
        return PendingOrder(
            side="SELL", mint=position["mint"], symbol=position["symbol"],
            pair_address=position["pair_address"], dex_id=position["dex_id"],
            amount_atomic=request.amount_atomic, reason=request.reason,
            strategy="ADAPTIVE_PAPER", target_state_after_fill=FocusState.SCANNING,
        )

    async def _sell(self, request: AdaptiveSell, client: httpx.AsyncClient) -> None:
        db = self._db
        identity = str(request.lifecycle_id)
        with db._lock:
            self._check_exit_evidence(request)
            self._assert_unfilled(request.order_id)
            position = self._position(identity)
            if position is None or (
                position["position_version"] != request.position_version
                or position["token_amount"] != request.amount_atomic
            ):
                raise AdaptiveRejected("POSITION_IDENTITY_VERSION_OR_QUANTITY_CHANGED")
            if self._candidate:
                pending = self._pending_candidate_exit()
                if pending and pending[:4] != (
                    request.lifecycle_id, request.order_id, request.position_version, request.amount_atomic,
                ):
                    raise AdaptiveRejected("CANDIDATE_EXIT_PENDING")
            if identity in self._exit_claims:
                raise AdaptiveRejected("EXIT_ALREADY_IN_FLIGHT")
            self._exit_claims.add(identity)
        status = "RETRYABLE_FAILURE"
        try:
            order = self._exit_order(request, position)
            candidate = None
            if self._candidate:
                identity_bound = self._settlement_identity(order, request, decimals=position["decimals"])
                candidate = BoundCandidateQuote(
                    identity_bound, await self._candidate_quote(order, protection=True),
                )
                out, quote, requested_at = candidate.quote.simulated_output, None, candidate.quote.observed_at
            else:
                quote, out, requested_at = await self._quote(order, client)
            with db._lock:
                self._check_exit_evidence(request)
                if candidate is None:
                    self._assert_quote_age(requested_at)
                self._assert_unfilled(request.order_id)
                current = self._position(identity)
                if current != position:
                    raise AdaptiveRejected("POSITION_CHANGED_BEFORE_SETTLEMENT")
                received = out / LAMPORTS_PER_SOL
                cash_delta = received - self._network_fee
                if db.get_state()["sol_balance"] + cash_delta < 0:
                    raise AdaptiveRejected("INSUFFICIENT_CASH_FOR_EXIT_FEE")
                pnl = round(cash_delta - position["remaining_cost_basis_sol"], 9)
                settlement_identity = self._settlement_identity(
                    self._exit_order(request, current), request, decimals=current["decimals"],
                ) if candidate else None
                self._settle(
                    request.order_id, order, position["opened_at"], quote, requested_at, out, received, cash_delta, pnl,
                    candidate=candidate, identity=settlement_identity,
                )
                status = "SETTLED"
        finally:
            with db._lock:
                self._exit_claims.discard(identity)
                if status != "SETTLED":
                    db._conn.execute(
                        "INSERT INTO adaptive_exit_attempts VALUES (?, ?, ?, ?)",
                        [str(request.order_id), identity, self._clock(), status],
                    )

    def _settle(
        self, order_id: UUID, order: PendingOrder, opened: str, quote: dict | None, requested_at: datetime, out: int,
        sol_value: float, cash_delta: float, pnl_delta: float, position: dict | None = None,
        *, candidate=None, identity=None, safety=None, entry_snapshot=None,
    ) -> None:
        if candidate is not None:
            safety_record = None
            if type(safety) is EntrySafetyEvidence:
                safety_record = safety.as_record()
                safety_record["approval_monotonic"] = entry_snapshot.evidence_clock.monotonic
                safety_record["evidence_version"] = entry_snapshot.evidence.evidence_version
                if self._contract_fixture is not None:
                    safety_record["decision_key"] = f"entry_{safety.ticket.hex}"
                    safety_record["decision"] = "ENTER"
            elif safety is not None:
                safety_record = safety.model_dump(mode="json")
            quote_evidence = candidate.evidence(safety_record, pnl_delta)
            if self._evidence_safety is not None:
                quote_evidence["runtime_profile"] = self._budget_profile
            if self._contract_fixture is not None:
                actual = self._data_mode() == "actual_market_paper"
                quote_evidence["transport_provenance"] = "restricted_https" if actual else "fixed_endpoint_offline_fixture"
                if actual:
                    quote_evidence["source"] = "ACTUAL_METIS_PAPER_ORDER"
            impact = str(candidate.quote.impact_pct)
        else:
            quote_evidence = {
                "source": "JUPITER_ORDER", "requested_at": requested_at.isoformat(),
                "input_mint": quote["inputMint"], "output_mint": quote["outputMint"],
                "in_amount": order.amount_atomic, "out_amount": out,
                "min_out_amount": int(quote["otherAmountThreshold"]),
                "router": quote["router"], "pool": order.pair_address,
                "last_valid_block_height": int(quote["lastValidBlockHeight"]),
            }
            impact = extract_raw_price_impact(quote)
        serialized = json.dumps(quote_evidence)
        if candidate is not None:
            if self._evidence_safety is not None and order.side == "BUY":
                self._require_candidate_entry_reserve()
                if self._approvals.get(order.mint) is not entry_snapshot:
                    raise AdaptiveRejected("APPROVAL_SUPERSEDED")
                sample = self._check_evidence_safety(entry_snapshot, quote=candidate.quote)
                candidate.check(identity, sample.utc, sample.monotonic)
            else:
                now = self._clock()
                candidate.check(identity, now, self._monotonic())
                if order.side == "SELL" and self._candidate_budget.phase() == "ENDED":
                    raise AdaptiveRejected("CANDIDATE_SHUTDOWN_ENDED")
                if safety is not None:
                    self._require_candidate_entry_reserve()
                    safety.assert_safe(order.mint, now)
                    if (now - identity.approval[1]).total_seconds() > 15:
                        raise AdaptiveRejected("CANDIDATE_APPROVAL_OR_MARK_STALE")
        self._db.apply_trade_settlement(
            lane="chart", side=order.side, mint=order.mint, opened_at=opened,
            sol_delta=cash_delta, pnl_delta=pnl_delta, new_pos_dict=position,
            adaptive_order_id=str(order_id),
            adaptive_quote_evidence=serialized,
            reconciled_trade_row={
                "mode": "paper", "side": order.side, "mint": order.mint, "symbol": order.symbol,
                "in_amount": order.amount_atomic, "out_amount": out, "sol_value": sol_value,
                "reason": order.reason, "strategy": order.strategy, "opened_at": opened,
                "pnl_sol": pnl_delta if order.side == "SELL" else None,
                "pair_address": order.pair_address, "dex_id": order.dex_id,
                "tx_fee_sol": self._network_fee, "fee_status": "PAPER_ASSUMED",
                "jupiter_price_impact_raw": impact,
            },
        )


@dataclass
class _PendingAssessment:
    version: int
    evidence: EntrySafetyEvidence
    requested: bool = False
    action: str | None = None


class EvidencePaperRuntime(AdaptivePaperRuntime):
    """Explicit mock-only paper profile, unavailable through the existing startup paths."""

    _budget_profile = EVIDENCE_PROFILE

    def __init__(
        self, config_path, db_path, *, handler, clock, monotonic_clock, clock_synchronized,
        safety_directory: Path, owner: UUID, min_liquidity_usd, historical_fixture=None,
        fixture_keys=None, resume=False,
    ):
        if not all(callable(source) for source in (handler, clock, monotonic_clock, clock_synchronized)):
            raise TypeError("Explicit offline fixture handler and clock inputs required")
        if historical_fixture is not None and not callable(historical_fixture):
            raise TypeError("Expected an injected historical fixture source")
        if (
            type(owner) is not UUID or owner.int == 0 or not safety_directory.is_absolute()
            or str(safety_directory) != os.path.normpath(safety_directory)
        ):
            raise ValueError("Invalid evidence safety ownership parameters")
        if type(min_liquidity_usd) not in (Decimal, int, float):
            raise ValueError("Expected a numeric liquidity minimum")
        minimum = Decimal(str(min_liquidity_usd))
        if not minimum.is_finite() or minimum <= 0:
            raise ValueError("Expected a positive finite liquidity minimum")
        self._ownership = (EVIDENCE_SAFETY_SCHEMA, self._budget_profile, str(safety_directory), str(owner), str(minimum))
        self._liquidity_minimum = minimum
        self._pending_assessments: dict[str, _PendingAssessment] = {}
        self._assessment_version = 0
        self._last_safety = None
        if fixture_keys is not None:
            self._contract_fixture = FixtureContractTransport(handler, fixture_keys)
            self._ownership += ("fixed-endpoint-fixture-v1",)
        self._safety_store = None
        if not resume or self._continuous_actual:
            self._safety_store = AdverseStore(safety_directory, owner, profile=self._budget_profile)
        self._evidence_safety = EvidenceSafety(
            self, self._safety_store, owner, self._clock_sampler(clock_synchronized), minimum, historical_fixture,
        )
        try:
            super().__init__(
                config_path, db_path, handler=handler, clock=clock, monotonic_clock=monotonic_clock,
                resume=resume, synthetic_resume=resume,
            )
        except BaseException:
            if self._safety_store is not None:
                self._safety_store.close()
            raise

    def _clock_sampler(self, synchronized):
        return lambda: ClockEvidence(self._clock(), self._monotonic(), synchronized())

    def _data_mode(self):
        return "offline_contract_fixture" if type(self._contract_fixture) is FixtureContractTransport else "mock"

    def _check_runtime_profile(self):
        profile = self.profile
        if (
            not self._candidate or profile.starting_sol != 3.0 or profile.trade_sol != 0.1
            or profile.max_exposure_sol != 1.0 or profile.min_cash_sol != 0.5
        ):
            raise AdaptiveRejected("INCOMPATIBLE_EVIDENCE_PAPER_PROFILE")

    def _ownership_profile(self):
        return json.dumps((super()._ownership_profile(), self._ownership))

    def close(self):
        try:
            super().close()
        finally:
            if self._safety_store is not None:
                self._safety_store.close()

    def _discard_owned_entry(self, mint):
        self._approvals.pop(mint, None)
        self._pending_assessments.pop(mint, None)

    async def _collect_for_assessment(self, *, mint, pool, dex):
        with self._db._lock:
            self._candidate_loss_check()
            self._require_candidate_entry_reserve()
        try:
            evidence = await self._evidence_safety.collect(mint=mint, pool=pool, dex=dex)
            with self._db._lock:
                self._evidence_safety.finish(evidence)
                self._evidence_safety.check_current(evidence)
        except EvidenceSafetyRejected as exc:
            self._last_safety = (mint, exc.status, exc.reason, None)
            raise
        with self._db._lock:
            self._last_safety = (mint, "VALID_BOUNDED", "MANDATORY_EVIDENCE_VALID", evidence)
            self._require_candidate_entry_reserve()
            version = max(self._assessment_version, self._evidence_versions.get(mint, 0)) + 1
            self._assessment_version = version
            pending = _PendingAssessment(version, evidence)
            self._pending_assessments[mint] = pending
            return evidence.ticket, version, self._assessment_context(pending)

    @staticmethod
    def _assessment_context(pending):
        evidence = pending.evidence
        context = candidate_observation(evidence.token, evidence.market, mint_provenance(evidence.profile))
        context.update({
            "version": pending.version, "collection_id": str(evidence.ticket),
            "context_slot": evidence.mint.slot, "estimated_slot_time": evidence.mint.block_time.isoformat(),
            "actual_chain_state_age": None, "upstream_market_age": None,
            "safety_status": "VALID_BOUNDED", "historical_supplemental_status": evidence.historical,
        })
        return context

    def _assessment(self, mint, ticket, version):
        pending = self._pending_assessments.get(mint)
        if pending is None or pending.version != version or pending.evidence.ticket != ticket:
            raise AdaptiveRejected("ASSESSMENT_SUPERSEDED")
        return pending, self._evidence_safety.check_current(pending.evidence)

    async def _request_assessment(self, mint, ticket, version):
        with self._db._lock:
            pending, _ = self._assessment(mint, ticket, version)
            if self._contract_fixture is None or pending.requested:
                raise AdaptiveRejected("KEYED_ASSESSMENT_UNAVAILABLE")
            pending.requested = True
            context = self._assessment_context(pending)
        action = await fetch_gemini_entry(
            self._contract_fixture, self._candidate_budget, self._clock,
            key=f"entry_{ticket.hex}", evidence=context,
        )
        with self._db._lock:
            if self._pending_assessments.get(mint) is pending:
                pending.action = action
        return action

    def _require_current_assessment(self, mint, ticket, version):
        with self._db._lock:
            self._assessment(mint, ticket, version)

    def _discard_assessment(self, mint, ticket):
        with self._db._lock:
            pending = self._pending_assessments.get(mint)
            if pending is not None and pending.evidence.ticket == ticket:
                self._pending_assessments.pop(mint)

    def _forget_assessment_approval(self, mint, version):
        with self._db._lock:
            approval = self._approvals.get(mint)
            if approval is not None and approval.evidence.evidence_version == version:
                self._approvals.pop(mint)

    def _approve_assessment(self, mint, ticket, version):
        with self._db._lock:
            self._require_candidate_entry_reserve()
            self._candidate_loss_check()
            pending, now = self._assessment(mint, ticket, version)
            if self._contract_fixture is not None and pending.action != "ENTER":
                raise AdaptiveRejected("KEYED_ENTER_REQUIRED")
            self._pending_assessments.pop(mint)
            evidence = pending.evidence
            approval = EntryApproval(
                order_id=uuid4(), mint=mint, symbol=evidence.token.symbol or mint,
                pool=evidence.market.pool, dex=evidence.market.dex,
                evidence_version=version,
                amount_atomic=round(self.profile.trade_sol * LAMPORTS_PER_SOL),
                approved_at=now.utc, price_observed_at=evidence.market.observed_at,
                price_native=float(evidence.market.price_native), decimals=evidence.token.decimals,
            )
            snapshot = _Approval(approval, None, safety_evidence=evidence, evidence_clock=now)
            self._check_evidence_safety(snapshot)
            self._validate_approval(snapshot, now.utc)
            self._register_approval(snapshot)
            return approval.model_copy()

    async def collect_and_approve(self, *, mint, pool, dex):
        """Keep the earlier fixture-only settlement seam available for direct tests."""
        if self._contract_fixture is not None:
            raise AdaptiveRejected("KEYED_ASSESSMENT_REQUIRED")
        ticket, version, _ = await self._collect_for_assessment(mint=mint, pool=pool, dex=dex)
        try:
            return self._approve_assessment(mint, ticket, version)
        finally:
            self._discard_assessment(mint, ticket)


class ActualPaperRuntime(EvidencePaperRuntime):
    """Owned actual-market paper runtime behind an explicit activation grant."""

    _budget_profile = ACTUAL_PROFILE

    def __init__(
        self, config_path, db_path, *, credentials, safety_directory, owner, min_liquidity_usd,
        resume=False, plan=None,
    ):
        grant = _require_actual_activation()
        from adaptive_actual_paper import ActualPaperPlan, _match_grant

        if type(plan) is not ActualPaperPlan or (
            (config_path, db_path, safety_directory, owner, min_liquidity_usd, resume)
            != (plan.profile_path, plan.session_db, plan.safety_directory, plan.owner,
                plan.runner_policy.min_liquidity_usd, plan.startup == "exit-only")
        ):
            raise AdaptiveRejected("ACTUAL_SESSION_GRANT_MISMATCH")
        _match_grant(plan, grant, utc_now())
        self._planned_session_id = grant.session_id
        self._continuous_actual = grant.continuous
        if grant.continuous:
            self._runner_policy_digest = sha256(plan.runner_policy.model_dump_json().encode()).hexdigest()
        self._kernel_clock = LinuxPaperClock()
        self._contract_fixture = ActualContractTransport(credentials)

        async def unavailable(_):
            raise AdaptiveRejected("MOCK_TRANSPORT_DISABLED_FOR_ACTUAL_PAPER")

        super().__init__(
            config_path, db_path, handler=unavailable, clock=self._kernel_clock.utc,
            monotonic_clock=self._kernel_clock.monotonic, clock_synchronized=self._kernel_clock.evidence,
            safety_directory=safety_directory, owner=owner, min_liquidity_usd=min_liquidity_usd, resume=resume,
        )

        try:
            if not grant.continuous and self._candidate_budget.status_snapshot()["shutdown_ends_at"] > grant.stop_at:
                raise AdaptiveRejected("ACTUAL_SESSION_HORIZON_MISMATCH")
            self._contract_fixture._bind_owned_budget(self._candidate_budget)
            if grant.continuous and resume and not (
                self.portfolio()["chart_positions"] or self._pending_candidate_exit()
            ):
                # Reconciliation ran under exit-only rules before reopening admission.
                self._recovered_candidate = self._protection_degraded = False
        except BaseException:
            self.close()
            raise

    def _own_directory(self, db_path, resume):
        if not resume:
            self._safety_store.claim_actual_session(self._planned_session_id)
        elif self._continuous_actual:
            self._safety_store.require_actual_claim(self._planned_session_id)
        return super()._own_directory(db_path, resume)

    def _ownership_profile(self):
        base = super()._ownership_profile()
        if self._continuous_actual:
            return json.dumps((base, "CGPT-005", self._runner_policy_digest))
        return base

    def _check_runtime_profile(self):
        super()._check_runtime_profile()
        grant = _require_actual_activation()
        if sha256(self.profile.model_dump_json().encode()).hexdigest() != grant.profile_digest:
            raise AdaptiveRejected("ACTUAL_PROFILE_GRANT_MISMATCH")

    def _clock_sampler(self, _):
        return self._kernel_clock.evidence

    def _data_mode(self):
        _require_actual_activation()
        if type(self._contract_fixture) is not ActualContractTransport or type(self._kernel_clock) is not LinuxPaperClock:
            raise AdaptiveRejected("ACTUAL_SOURCE_OWNERSHIP_INVALID")
        return "actual_market_paper"
