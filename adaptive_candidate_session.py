"""In-process synthetic candidate ownership and read-only dashboard projection."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal

from adaptive_candidate_protection import SyntheticCandidateProtection


class SyntheticCandidateSession:
    """Own an injected synthetic runtime. No listener or network transport is started."""

    def __init__(self, runtime, runner=None):
        if not runtime._candidate or runtime._evidence_safety is not None or (
            (runner is None and not runtime._recovered_candidate)
            or (runner is not None and (runtime._recovered_candidate or runner.runtime is not runtime))
        ):
            raise ValueError("Explicit synthetic candidate runtime ownership required")
        self._runtime = runtime
        self._runner = runner
        self._protection = (
            runner.protection if runner is not None else SyntheticCandidateProtection(runtime)
        )
        self._status = "READY"
        self._task = None

    async def __aenter__(self):
        if self._status != "READY":
            raise RuntimeError("Synthetic candidate session already used")
        self._status = "RUNNING"
        self._task = asyncio.create_task(self._supervise())
        return self

    async def _supervise(self):
        try:
            run = self._runner.run if self._runner is not None else self._protection.run
            await run()
        except asyncio.CancelledError:
            self._status = "CANCELLED"
            raise
        except Exception:
            self._status = "FAILED"
        else:
            self._status = "COMPLETED"

    async def __aexit__(self, *_):
        if not self._task.done():
            self._task.cancel()
        # Drain cancellation before closing the only database owner.
        await asyncio.gather(self._task, return_exceptions=True)
        if self._task.cancelled():
            self._status = "CANCELLED"
        self._runtime.close()

    def snapshot(self):
        """Copy ledger, protection and candidate state on the owning event loop."""
        runtime = self._runtime
        with runtime._db._lock:
            book = runtime.portfolio()
            positions = book["chart_positions"]
            budget = runtime._candidate_budget.status_snapshot()
            clock_ok = budget["phase"] != "CLOCK_UNAVAILABLE"
            now = runtime._clock() if clock_ok else runtime._candidate_budget._last_utc
            pending = runtime._pending_candidate_exit()
            session_pnl = runtime.candidate_session_pnl()
            loss_limit = book["daily_start_sol"] * runtime.profile.daily_loss_fraction
            daily_halted = book["daily_pnl_sol"] <= -loss_limit
            protection = self._protection.status
            views = [self._position_view(row, now, protection, clock_ok) for row in positions]
            degraded = (
                runtime._protection_degraded or not clock_ok
                or any(row["mark_status"] == "stale" for row in views)
            )
            events = [self._event_view(event, now, clock_ok) for event in self._runner.events] if self._runner else []
            return {
                "cash_sol": book["sol_balance"], "max_positions": 0 if runtime._recovered_candidate else 1,
                "daily_pnl_sol": book["daily_pnl_sol"], "daily_loss_limit_sol": loss_limit,
                "daily_loss_halted": daily_halted,
                "positions": views,
                "closed_trades": runtime.closed_trades(),
                "candidate_session": {
                    "status": self._status, "recovered_exit_only": runtime._recovered_candidate,
                    "configured_positions": runtime.profile.max_positions, "session_pnl_sol": float(session_pnl),
                    "entry_halt": self._entry_halt(budget, positions, pending, degraded, daily_halted, session_pnl),
                    "protection": protection, "protection_degraded": degraded,
                    "pending_exit": pending[-1] if pending else None,
                    "unresolved_exposure": bool(positions) and (
                        budget["phase"] in ("ENDED", "CLOCK_UNAVAILABLE")
                        or self._status in ("FAILED", "CANCELLED", "COMPLETED")
                    ),
                    "budget": budget, "events": events, "latest_settlement": self._latest_settlement(),
                },
            }

    def _entry_halt(self, budget, positions, pending, degraded, daily_halted, pnl):
        if budget["phase"] != "ENTRY":
            return budget["phase"]
        if self._status in ("FAILED", "CANCELLED", "COMPLETED"):
            return self._status
        if self._runtime._recovered_candidate:
            return "RECOVERED_EXIT_ONLY"
        if daily_halted or pnl <= Decimal("-0.03"):
            return "LOSS_LIMIT"
        if degraded or pending:
            return "PROTECTION_DEGRADED"
        if budget["ordinary_halted"]:
            return "PROVIDER_BACKOFF_HALT"
        if any(row["remaining"] == 0 for row in budget["usage"] if row["lane"] == "ordinary"):
            return "ORDINARY_PROVIDER_BUDGET_EXHAUSTED"
        if positions:
            return "ENTRY_SLOT_OCCUPIED"
        return None

    @staticmethod
    def _event_view(event, now, clock_ok):
        evidence_at = datetime.fromisoformat(event.evidence_at) if event.evidence_at else None
        return {
            **asdict(event),
            "evidence_status": (
                "unavailable" if evidence_at is None else
                "current" if clock_ok and 0 <= (now - evidence_at).total_seconds() <= 15 else "stale"
            ),
            "evidence_source": "synthetic_request" if evidence_at is not None else None,
        }

    def _position_view(self, row, now, protection, clock_ok):
        sampled = self._protection._market
        market = sampled if sampled and (
            sampled.pool, sampled.mint, sampled.dex, str(self._protection._lifecycle)
        ) == (row["pair_address"], row["mint"], row["dex_id"], row["lifecycle_id"]) else None
        current = clock_ok and market is not None and (
            0 <= (now - market.observed_at).total_seconds() < 15
            and 0 <= self._runtime._monotonic() - self._protection._market_started < 15
        )
        return {
            **{key: row[key] for key in (
                "lifecycle_id", "mint", "symbol", "pair_address", "dex_id", "opened_at",
                "entry_sol", "entry_fee_sol", "remaining_cost_basis_sol",
            )},
            "holding_seconds": max(0, (now - datetime.fromisoformat(row["opened_at"])).total_seconds()),
            "mark_sol": float(market.price_native * Decimal(row["token_amount"]).scaleb(-row["decimals"]))
            if current else None,
            "mark_status": "current" if current else "stale" if market else "unavailable",
            "mark_observed_at": market.observed_at if market else None,
            "mark_source": "DEXSCREENER_PINNED_PAIR" if market else None,
            "price_status": "SOL" if market else "PRICE_UNAVAILABLE",
            "quote_status": "unavailable", "quote_source": None, "quote_observed_at": None,
            "assessment": None, "protection": protection,
        }

    def _latest_settlement(self):
        row = self._runtime._db._conn.execute(
            "SELECT side, quote FROM adaptive_fills ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        side, raw = row
        quote = json.loads(raw)
        sensitivity = quote["extra_cost_sensitivity_lamports"]
        return {
            **{key: quote[key] for key in (
                "lifecycle_id", "quoted_output", "minimum_output", "simulated_output", "assumed_network_fee_sol",
            )},
            "side": side, "extra_cost_10_bps_lamports": sensitivity["10"],
            "extra_cost_50_bps_lamports": sensitivity["50"],
        }
