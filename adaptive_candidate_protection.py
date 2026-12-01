"""Independent, explicitly synthetic position protection for the candidate runtime."""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal
from math import isfinite
from uuid import UUID

from adaptive_budget import AttemptDenied
from adaptive_paper import AdaptivePaperRuntime, AdaptiveRejected
from adaptive_quote import CandidateQuoteRejected


class SyntheticCandidateProtection:
    """Drive only the offline candidate seam. Entry decisions come from a separate caller."""

    def __init__(self, runtime: AdaptivePaperRuntime, *, hard_loss_fraction: float | None = None):
        if not runtime._candidate or runtime._protection_owner is not None:
            raise ValueError("A fresh, exclusively owned synthetic candidate runtime is required")
        if hard_loss_fraction is None and not runtime._recovered_candidate:
            raise ValueError("A synthetic hard stop is required")
        if hard_loss_fraction is not None and (
            not isfinite(hard_loss_fraction) or not 0 < hard_loss_fraction <= 1
        ):
            raise ValueError("Invalid synthetic hard stop")
        requested = Decimal(str(hard_loss_fraction)) if hard_loss_fraction is not None else None
        self._hard_loss = runtime._candidate_hard_loss(requested)
        runtime._protection_owner = self
        self._runtime = runtime
        self._lock = asyncio.Lock()
        self._lifecycle = None
        self._market_started = None
        self._market = None
        self.status = "IDLE"

    def _status(self, status, *, degraded=False):
        self.status = status
        self._runtime._protection_degraded = degraded

    async def run(self, stop=None):
        """Evaluate on a five-second local cadence until the fixed shutdown deadline."""
        loop = asyncio.get_running_loop()
        try:
            while True:
                next_tick = loop.time() + 5
                drain = stop is not None and stop.is_set()
                if not await self.tick(drain=drain):
                    return
                if stop is not None and not drain:
                    try:
                        await asyncio.wait_for(stop.wait(), max(0, next_tick - loop.time()))
                    except TimeoutError:
                        pass
                else:
                    await asyncio.sleep(max(0, next_tick - loop.time()))
        finally:
            self._runtime._protection_degraded = True

    async def tick(self, *, drain=False):
        """Evaluate one position, retaining unfilled exit intents for a fresh retry."""
        async with self._lock:
            try:
                return await self._tick(drain=drain)
            except AttemptDenied:
                self._status("CLOCK_UNAVAILABLE", degraded=True)
                return False
            except BaseException:
                self._status("PROTECTION_INTERRUPTED", degraded=True)
                raise

    async def _tick(self, *, drain):
        runtime = self._runtime
        runtime._reconcile_candidate_exit()
        positions = runtime.portfolio()["chart_positions"]
        budget = runtime._candidate_budget
        if drain:
            budget.begin_drain()
        phase = budget.phase()
        if phase == "ENDED":
            self._status("UNRESOLVED_AT_SHUTDOWN" if positions else "ENDED", degraded=True)
            return False
        if not positions:
            self._status("DRAINED" if drain else "IDLE" if phase == "ENTRY" else "SHUTDOWN")
            return not drain
        if len(positions) != 1:
            self._status("UNEXPECTED_EXPOSURE", degraded=True)
            return False

        position, = positions
        lifecycle = UUID(position["lifecycle_id"])
        if lifecycle != self._lifecycle:
            self._lifecycle = lifecycle
            self._market_started = self._market = None

        continuous_recovery = budget.continuous and runtime._recovered_candidate
        coverage_ends = budget.continuous and (
            runtime._clock() - datetime.fromisoformat(position["opened_at"])
        ).total_seconds() >= 900
        trigger = "SESSION_SHUTDOWN" if drain or phase == "SHUTDOWN" or continuous_recovery or coverage_ends else None
        request = runtime._protection_request(lifecycle, trigger)
        if request is not None:
            if budget.continuous and not budget.has_exit_attempt():
                self._status("PROTECTION_BUDGET_EXHAUSTED", degraded=True)
                return not drain
            await self._exit(request)
            return not (drain and self.status == "EXIT_SETTLED")

        if self._hard_loss is None:
            self._status("PROTECTION_CONFIG_UNAVAILABLE", degraded=True)
            return True
        now = runtime._monotonic()
        if self._market_started is None or now - self._market_started >= 10:
            self._market_started = now
            try:
                self._market = await runtime._protection_market(position)
            except (AttemptDenied, CandidateQuoteRejected):
                self._market = None
        with runtime._db._lock:
            current = runtime._position(str(lifecycle))
        if current is None:
            self._status("POSITION_CHANGED", degraded=True)
            return True
        position = current
        age = runtime._monotonic() - self._market_started
        if self._market is None or not (
            0 <= age < 15
            and 0 <= (runtime._clock() - self._market.observed_at).total_seconds() < 15
        ):
            self._status("MARK_UNAVAILABLE", degraded=True)
            return True

        units = Decimal(position["token_amount"]).scaleb(-position["decimals"])
        mark_less_fee = units * self._market.price_native - Decimal(str(runtime._network_fee))
        basis = Decimal(str(position["remaining_cost_basis_sol"])) + Decimal(str(position["entry_fee_sol"]))
        if mark_less_fee <= basis * (1 - self._hard_loss):
            await self._exit(runtime._protection_request(lifecycle, "HARD_STOP"))
        else:
            self._status("MONITORING")
        return True

    async def _exit(self, request):
        self._status("EXIT_PENDING", degraded=True)
        try:
            await self._runtime.execute(request)
        except (AdaptiveRejected, CandidateQuoteRejected):
            self._status("EXIT_UNAVAILABLE", degraded=True)
        else:
            self._runtime._reconcile_candidate_exit()
            self._status("EXIT_SETTLED")
