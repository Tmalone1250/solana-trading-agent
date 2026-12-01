"""Autonomous discovery and entry inside the explicit synthetic candidate seam."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import re
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

from adaptive_budget import AttemptDenied
from adaptive_candidate_protection import SyntheticCandidateProtection
from adaptive_candidate_settlement import SyntheticSafety
from adaptive_evidence_safety import EvidenceSafetyRejected
from adaptive_paper import ActualPaperRuntime, AdaptiveBuy, AdaptiveRejected, EntryApproval, EvidencePaperRuntime
from adaptive_quote import CandidateQuoteRejected
from adaptive_quote_transport import (
    DiscoveryPool, candidate_observation, fetch_gecko_discovery, fetch_gemini_entry, fetch_pinned_market,
    fetch_rugcheck_safety, fetch_token_v2_search,
)
from adaptive_runner import RunnerPolicy, material_evidence_change
from config import LAMPORTS_PER_SOL


class SyntheticShield(BaseModel):
    """Exact-mint fixture injected locally while the Shield contract is unresolved."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    provenance: Literal["synthetic_fixture"]
    mint: str
    observed_at: AwareDatetime
    severities: tuple[Literal["info", "warning", "danger", "critical"], ...]


@dataclass
class EntryCandidate:
    identity: DiscoveryPool
    expires_at: float
    due: float
    version: int = 0
    decision: str | None = None
    evidence: dict | None = None


@dataclass(frozen=True)
class CandidateEvent:
    status: str
    observed_at: datetime
    mint: str | None
    pool: str | None
    dex: str | None
    version: int | None
    evidence_at: str | None
    reason: str | None


def denial_code(error):
    code = error.reason if isinstance(error, EvidenceSafetyRejected) else str(error)
    return code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code) else "EVIDENCE_OR_REQUEST_REJECTED"


class _CandidateRunner:
    """One bounded discovery worker alongside the independent protection task."""

    def __init__(self, runtime, policy):
        self.runtime = runtime
        self.policy = policy
        hard_loss = None if runtime._recovered_candidate else policy.hard_loss_fraction
        self.protection = SyntheticCandidateProtection(runtime, hard_loss_fraction=hard_loss)
        self.candidates: dict[str, EntryCandidate] = {}
        self.events = deque(maxlen=policy.history_size)
        self._entry_lock = asyncio.Lock()
        self._next_feed = float("-inf")
        self._version = 0
        # Each ENTER consumes a capped Gemini attempt, so this set is session-bounded.
        self._enter_attempted: set[str] = set()

    async def run(self):
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.protection.run())
            await self.run_entries()

    async def run_entries(self):
        if not self.runtime._recovered_candidate:
            while self.runtime._candidate_budget.phase() == "ENTRY":
                halt = await self.entry_once()
                if self.runtime._candidate_budget.continuous and halt in (
                    "ENTRY_HALTED", "ORDINARY_PROVIDER_BUDGET_EXHAUSTED",
                    "INSUFFICIENT_PROTECTION_RESERVE", "CANDIDATE_SESSION_LOSS_HIT",
                ):
                    break
                await asyncio.sleep(min(self.policy.discovery_interval, self.policy.retry_interval))

    def _event(self, status, mint=None, *, reason=None):
        row = self.candidates.get(mint)
        self.events.append(CandidateEvent(
            status, self.runtime._clock(), mint,
            row.identity.pool if row else None, row.identity.dex if row else None,
            row.version or None if row else None,
            row.evidence.get("price_observed_at") if row and row.evidence else None, reason,
        ))

    def _admission(self):
        runtime = self.runtime
        with runtime._db._lock:
            runtime._require_candidate_entry_reserve()
            runtime._candidate_loss_check()
            state = runtime.portfolio()
            if state["chart_positions"]:
                raise AdaptiveRejected("ENTRY_SLOT_OCCUPIED")
            if state["daily_pnl_sol"] <= -state["daily_start_sol"] * runtime.profile.daily_loss_fraction:
                raise AdaptiveRejected("DAILY_MAX_LOSS_HIT")
            needed_atoms = sum(
                round(value * LAMPORTS_PER_SOL)
                for value in (runtime.profile.trade_sol, runtime._network_fee, runtime.profile.min_cash_sol)
            )
            if round(state["sol_balance"] * LAMPORTS_PER_SOL) < needed_atoms:
                raise AdaptiveRejected("INSUFFICIENT_SOL_WITH_PAPER_RESERVE")

    async def entry_once(self):
        async with self._entry_lock:
            try:
                self._admission()
                await self._entry_cycle()
            except (AdaptiveRejected, AttemptDenied, CandidateQuoteRejected, EvidenceSafetyRejected) as exc:
                reason = denial_code(exc)
                if (
                    not self.runtime._candidate_budget.continuous or not self.events
                    or (self.events[-1].status, self.events[-1].reason) != ("ENTRY_BLOCKED", reason)
                ):
                    self._event("ENTRY_BLOCKED", reason=reason)
                return reason
            except ValidationError:
                self._event("ENTRY_EVIDENCE_INVALID")

    async def _entry_cycle(self):
        runtime = self.runtime
        transport = runtime._candidate_transport, runtime._candidate_budget, runtime._clock
        now = runtime._monotonic()
        for mint, candidate in tuple(self.candidates.items()):
            if now >= candidate.expires_at:
                del self.candidates[mint]
        if now >= self._next_feed:
            # The provider has one ordinary request in a rolling minute.
            self._next_feed = now + max(60, self.policy.discovery_interval)
            pools = await fetch_gecko_discovery(*transport, limit=self.policy.source_batch)
            for identity in sorted(pools, key=lambda item: (item.mint, item.pool, item.dex)):
                if len(self.candidates) >= self.policy.capacity:
                    break
                if identity.mint not in self.candidates and identity.mint not in self._enter_attempted:
                    self.candidates[identity.mint] = EntryCandidate(
                        identity, now + self.policy.residence_seconds, now,
                    )
                    self._event("DISCOVERED", identity.mint)
        for candidate in self.candidates.values():
            if candidate.due <= now and candidate.decision != "ENTER":
                candidate.due = now + max(60, self.policy.retry_interval)
                await self._assess(candidate, transport)
                break

    def _already_traded(self, candidate):
        runtime = self.runtime
        with runtime._db._lock:
            if runtime._db._conn.execute(
                "SELECT 1 FROM adaptive_fills WHERE side = 'BUY' AND mint = ?", [candidate.identity.mint]
            ).fetchone():
                candidate.decision = "ENTER"
                return True
        return False


class SyntheticCandidateRunner(_CandidateRunner):
    """One bounded discovery worker alongside the independent protection task."""

    def __init__(self, runtime, *, policy: RunnerPolicy, shield_fixture):
        profile = runtime.profile
        if (
            not runtime._candidate or runtime._recovered_candidate or runtime._evidence_safety is not None
            or not callable(shield_fixture)
            or (profile.starting_sol, profile.trade_sol, profile.max_exposure_sol, profile.min_cash_sol)
            != (3.0, 0.1, 1.0, 0.5)
        ):
            raise ValueError("A fresh candidate smoke profile and explicit Shield fixture are required")
        super().__init__(runtime, policy)
        self.shield_fixture = shield_fixture

    async def _assess(self, candidate, transport):
        runtime = self.runtime
        mint, pool, dex = candidate.identity.mint, candidate.identity.pool, candidate.identity.dex
        if self._already_traded(candidate):
            return
        token = await fetch_token_v2_search(*transport, mint=mint)
        if token.decimals is None or token.is_sus is True:
            raise CandidateQuoteRejected("TOKEN_ENTRY_EVIDENCE_REJECTED")
        sampled = runtime._monotonic()
        market = await fetch_pinned_market(*transport, pool=pool, mint=mint, dex=dex)
        if market.liquidity_usd <= 0 or float(market.liquidity_usd) < self.policy.min_liquidity_usd:
            raise CandidateQuoteRejected("MARKET_LIQUIDITY_UNAVAILABLE")
        evidence = candidate_observation(token, market, "synthetic_request")
        if candidate.decision in ("PASS", "INSUFFICIENT_EVIDENCE") and not material_evidence_change(
            candidate.evidence, evidence, self.policy.material_change_fraction,
        ):
            return
        self._version += 1
        version = candidate.version = self._version
        candidate.evidence = evidence
        shield = self.shield_fixture(mint)
        if type(shield) is not SyntheticShield or shield.mint != mint:
            raise CandidateQuoteRejected("SYNTHETIC_SHIELD_UNAVAILABLE")
        shield = SyntheticShield.model_validate(shield.model_dump())
        observed, severities = await fetch_rugcheck_safety(*transport, mint=mint)
        safety = SyntheticSafety(
            provenance=shield.provenance, mint=mint, shield_observed_at=shield.observed_at,
            shield_severities=shield.severities, rugcheck_observed_at=observed,
            rugcheck_severities=severities, token_is_sus=token.is_sus,
        )
        safety.assert_safe(mint, runtime._clock())
        order_id = uuid4()
        action = await fetch_gemini_entry(*transport, key=f"entry_{order_id.hex}", evidence={
            **evidence, "version": version, "shield": "synthetic_fixture", "rugcheck": "synthetic_fixture",
        })
        now, tick = runtime._clock(), runtime._monotonic()
        if (
            self.candidates.get(mint) is not candidate or candidate.version != version
            or candidate.evidence is not evidence or tick >= candidate.expires_at
            or not 0 <= tick - sampled <= 15
            or not 0 <= (now - market.observed_at).total_seconds() <= 15
        ):
            raise CandidateQuoteRejected("STALE_ENTRY_DECISION")
        candidate.decision = action
        self._event(action, mint)
        if action != "ENTER":
            return
        self._enter_attempted.add(mint)
        approved = False
        try:
            self._admission()
            runtime.approve(EntryApproval(
                order_id=order_id, mint=mint, symbol=token.symbol or mint, pool=pool, dex=dex,
                evidence_version=version, amount_atomic=round(runtime.profile.trade_sol * LAMPORTS_PER_SOL),
                approved_at=now, price_observed_at=market.observed_at,
                price_native=evidence["price_native"], decimals=token.decimals,
            ), synthetic_safety=safety)
            approved = True
            self._event("APPROVED", mint)
            await runtime.execute(AdaptiveBuy(order_id=order_id, mint=mint, evidence_version=version))
        except (AdaptiveRejected, AttemptDenied, CandidateQuoteRejected) as exc:
            self._event("BUY_BLOCKED", mint, reason=denial_code(exc))
        except ValidationError:
            self._event("BUY_BLOCKED", mint, reason="ENTRY_EVIDENCE_INVALID")
        else:
            self._event("BUY_SETTLED", mint)
        finally:
            if approved:
                runtime.forget_approval(mint)


class EvidenceCandidateRunner(_CandidateRunner):
    """Autonomous lifecycle over the explicit network-disabled contract fixture capability."""

    def __init__(self, runtime: EvidencePaperRuntime, *, policy: RunnerPolicy):
        if type(runtime) not in (EvidencePaperRuntime, ActualPaperRuntime) or runtime._data_mode() == "mock":
            raise ValueError("An owned fixed-endpoint offline fixture runtime is required")
        if runtime._liquidity_minimum != Decimal(str(policy.min_liquidity_usd)):
            raise ValueError("Evidence runner and runtime liquidity minimum must match")
        super().__init__(runtime, policy)

    async def _assess(self, candidate, _transport):
        runtime = self.runtime
        mint, pool, dex = candidate.identity.mint, candidate.identity.pool, candidate.identity.dex
        if self._already_traded(candidate):
            return
        ticket, version, context = await runtime._collect_for_assessment(mint=mint, pool=pool, dex=dex)
        approved = False
        try:
            if candidate.decision in ("PASS", "INSUFFICIENT_EVIDENCE") and not material_evidence_change(
                candidate.evidence, context, self.policy.material_change_fraction,
            ):
                return
            candidate.version = version
            candidate.evidence = context
            action = await runtime._request_assessment(mint, ticket, version)
            if action == "ENTER":
                self._enter_attempted.add(mint)
                candidate.decision = action
                self._event(action, mint)
            try:
                if (
                    self.candidates.get(mint) is not candidate or candidate.version != version
                    or candidate.evidence is not context or runtime._monotonic() >= candidate.expires_at
                ):
                    raise AdaptiveRejected("STALE_ENTRY_DECISION")
                if action != "ENTER":
                    runtime._require_current_assessment(mint, ticket, version)
                    candidate.decision = action
                    self._event(action, mint)
                    return
                self._admission()
                approval = runtime._approve_assessment(mint, ticket, version)
                approved = True
                self._event("APPROVED", mint)
                await runtime.execute(AdaptiveBuy(
                    order_id=approval.order_id, mint=mint, evidence_version=approval.evidence_version,
                ))
            except (AdaptiveRejected, AttemptDenied, CandidateQuoteRejected, EvidenceSafetyRejected) as exc:
                if action != "ENTER":
                    raise
                self._event("BUY_BLOCKED", mint, reason=denial_code(exc))
            except ValidationError:
                self._event("BUY_BLOCKED", mint, reason="ENTRY_EVIDENCE_INVALID")
            else:
                self._event("BUY_SETTLED", mint)
        finally:
            runtime._discard_assessment(mint, ticket)
            if approved:
                runtime._forget_assessment_approval(mint, version)
