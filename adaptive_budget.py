"""Outbound attempt accounting for the offline candidate smoke profile."""

from collections import Counter, deque
from datetime import timedelta, timezone
from math import ceil, isfinite
from threading import Lock
from uuid import UUID, uuid4


ROLLING = {"jupiter": 8, "dexscreener": 8, "rugcheck": 1, "gecko": 1, "gemini": 1}
ORDINARY = {"jupiter": 18, "dexscreener": 12, "rugcheck": 5, "gecko": 5, "gemini": 5}
RESERVED = {"jupiter": 64, "dexscreener": 96}
EVIDENCE_ORDINARY = {"jupiter": 13, "dexscreener": 12, "gecko": 5, "gemini": 5, "rpc": 10}
EVIDENCE_ROLLING = {**ROLLING, "rpc": 2}
EVIDENCE_ROLLING.pop("rugcheck")
EVIDENCE_PROFILE = "evidence-paper-fixture-205-v1"
ACTUAL_PROFILE = "actual-market-paper-205-v1"
EVIDENCE_BUDGETS = (EVIDENCE_PROFILE, ACTUAL_PROFILE)
SYNTHETIC_PROFILE = "synthetic-205-v1"
CADENCE = {"jupiter": 15, "dexscreener": 10}


class AttemptDenied(ValueError):
    """A candidate request would violate the offline attempt profile."""


class CandidateBudget:
    """Single offline session with atomic rolling and session attempt limits."""

    def __init__(
        self, clock, *, wall_clock=None, connection=None, lock=None, resume=False,
        profile=SYNTHETIC_PROFILE, session_id=None, continuous=False,
    ):
        if profile not in (SYNTHETIC_PROFILE, *EVIDENCE_BUDGETS):
            raise AttemptDenied("UNKNOWN_BUDGET_PROFILE")
        if session_id is not None and (profile != ACTUAL_PROFILE or type(session_id) is not UUID or not session_id.int):
            raise AttemptDenied("INVALID_PLANNED_SESSION_ID")
        if profile in EVIDENCE_BUDGETS and (connection is None or wall_clock is None):
            raise AttemptDenied("EVIDENCE_BUDGET_REQUIRES_JOURNAL")
        if continuous and (profile != ACTUAL_PROFILE or session_id is None):
            raise AttemptDenied("CONTINUOUS_ACTUAL_AUTHORIZATION_REQUIRED")
        self.continuous = continuous
        self._profile = profile
        self._ordinary = EVIDENCE_ORDINARY if profile in EVIDENCE_BUDGETS else ORDINARY
        self._rolling = EVIDENCE_ROLLING if profile in EVIDENCE_BUDGETS else ROLLING
        self._clock = clock
        self._started = clock()
        if not isfinite(self._started):
            raise AttemptDenied("INVALID_MONOTONIC_CLOCK")
        self._last = self._started
        self._lock = lock if lock is not None else Lock()
        self._connection = connection
        self._wall_clock = wall_clock
        self._base_elapsed = 0.0
        self._deadline_credit = 0.0
        self._resume_utc = None
        self._resume_clock_invalid = False
        self._recorded_phase = "ENTRY"
        self._sequence = 0
        self.session_id = session_id
        self._window = deque()
        self._counts = Counter()
        self._blocked = {}
        self._halt_entries = False
        self._drain_started = None
        self._last_protection = {}
        if resume:
            if connection is None or wall_clock is None:
                raise AttemptDenied("RECOVERY_CLOCK_OR_JOURNAL_MISSING")
            with self._lock:
                self._recover_journal()
        elif connection is not None:
            self._initialize_journal()
            if continuous:
                self._resume_utc = self._started_utc

    def _utc(self):
        now = self._wall_clock()
        if now.utcoffset() is None:
            raise AttemptDenied("INVALID_UTC_CLOCK")
        return now.astimezone(timezone.utc)

    def _cutoffs(self, start):
        # Equal timestamps encode a continuous journal without changing the legacy schema.
        return (start, start) if self.continuous else (
            start + timedelta(seconds=900), start + timedelta(seconds=960),
        )

    def _initialize_journal(self):
        # The owner creates this only for a new isolated candidate database.
        # Existing journals are evidence and cannot be silently reset.
        start = self._started_utc = self._last_utc = self._utc()
        self._connection.execute(
            "CREATE TABLE adaptive_candidate_session ("
            "session_id UUID PRIMARY KEY, started_at TIMESTAMPTZ NOT NULL, "
            "entry_ends_at TIMESTAMPTZ NOT NULL, shutdown_ends_at TIMESTAMPTZ NOT NULL)"
        )
        self._connection.execute(
            "CREATE TABLE adaptive_candidate_budget_events ("
            "sequence INTEGER PRIMARY KEY, happened_at TIMESTAMPTZ NOT NULL, "
            "elapsed_seconds DOUBLE NOT NULL, provider VARCHAR NOT NULL, "
            "protection BOOLEAN, backoff_seconds DOUBLE)"
        )
        self._connection.execute(
            "CREATE TABLE adaptive_candidate_journal_head ("
            "session_id UUID PRIMARY KEY, profile VARCHAR NOT NULL, event_count INTEGER NOT NULL)"
        )
        self.session_id = self.session_id or uuid4()
        self._connection.execute(
            "INSERT INTO adaptive_candidate_session VALUES (?, ?, ?, ?)",
            [str(self.session_id), start, *self._cutoffs(start)],
        )
        self._connection.execute(
            "INSERT INTO adaptive_candidate_journal_head VALUES (?, ?, 0)",
            [str(self.session_id), self._profile],
        )

    def _recover_journal(self):
        sessions = self._connection.execute(
            "SELECT session_id, started_at, entry_ends_at, shutdown_ends_at "
            "FROM adaptive_candidate_session LIMIT 2"
        ).fetchall()
        if len(sessions) != 1:
            raise AttemptDenied("INVALID_CANDIDATE_SESSION")
        expected_session_id = self.session_id
        self.session_id, start, entry_end, end = sessions[0]
        if expected_session_id is not None and self.session_id != expected_session_id:
            raise AttemptDenied("RECOVERY_SESSION_ID_MISMATCH")
        self._started_utc = self._last_utc = start
        if not isinstance(self.session_id, UUID) or start is None or (entry_end, end) != self._cutoffs(start):
            raise AttemptDenied("INVALID_CANDIDATE_SESSION")
        journal = self._connection.execute(
            "SELECT sequence, happened_at, elapsed_seconds, provider, protection, backoff_seconds "
            "FROM adaptive_candidate_budget_events ORDER BY sequence LIMIT 4097"
        ).fetchall()
        head = self._connection.execute(
            "SELECT session_id, profile, event_count FROM adaptive_candidate_journal_head LIMIT 2"
        ).fetchall()
        if len(journal) >= 4096 or head != [(self.session_id, self._profile, len(journal))]:
            raise AttemptDenied("INVALID_CANDIDATE_JOURNAL_HEAD")
        last_elapsed = 0.0
        unpaired = Counter()
        for sequence, utc, elapsed, provider, protection, backoff in journal:
            if (
                sequence != self._sequence or utc is None or elapsed is None or not isfinite(elapsed)
                or elapsed < last_elapsed or utc < self._last_utc
                or elapsed - last_elapsed > (utc - self._last_utc).total_seconds() + 2
                or elapsed > (utc - start).total_seconds() + 2
            ):
                raise AttemptDenied("INVALID_CANDIDATE_JOURNAL_TIME")
            self._last_utc, last_elapsed = utc, elapsed
            self._sequence += 1
            if provider == "clock" and protection is None and backoff is None:
                continue
            if provider not in self._rolling:
                raise AttemptDenied("INVALID_CANDIDATE_JOURNAL_PROVIDER")
            if type(protection) is bool and backoff is None:
                if self.continuous and not protection:
                    self._continuous_entry_check()
                self._check_attempt(provider, protection, elapsed)
                self._apply_attempt(provider, protection, elapsed)
                unpaired[provider] += 1
            elif (
                protection is None and backoff is not None and isfinite(backoff)
                and backoff >= 0 and unpaired[provider] > 0
            ):
                unpaired[provider] -= 1
                self._apply_backoff(provider, elapsed, backoff)
            else:
                raise AttemptDenied("INVALID_CANDIDATE_JOURNAL_EVENT")
        now = self._utc()
        if now < self._last_utc:
            raise AttemptDenied("UTC_CLOCK_ROLLBACK")
        # Give no rolling/cadence/backoff credit for time outside this process.
        # UTC can shorten the session horizon, including after a forward jump.
        self._base_elapsed = last_elapsed
        self._deadline_credit = max(0, (now - start).total_seconds() - last_elapsed)
        self._resume_utc = self._last_utc = now
        self._record(last_elapsed, "clock")

    def _record(self, elapsed, provider, *, protection=None, backoff=None):
        if self._connection is not None:
            self._connection.execute("BEGIN")
            try:
                updated = self._connection.execute(
                    "UPDATE adaptive_candidate_journal_head SET event_count = event_count + 1 "
                    "WHERE session_id = ? AND event_count = ? RETURNING event_count",
                    [str(self.session_id), self._sequence],
                ).fetchone()
                if updated != (self._sequence + 1,):
                    raise AttemptDenied("INVALID_CANDIDATE_JOURNAL_HEAD")
                self._connection.execute(
                    "INSERT INTO adaptive_candidate_budget_events VALUES (?, ?, ?, ?, ?, ?)",
                    [self._sequence, self._last_utc, elapsed, provider, protection, backoff],
                )
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
            self._sequence += 1

    def _elapsed(self):
        if self._resume_clock_invalid:
            raise AttemptDenied("RECOVERY_CLOCK_INVALID")
        now = self._clock()
        if not isfinite(now) or now < self._last:
            self._resume_clock_invalid = self._resume_utc is not None
            raise AttemptDenied("INVALID_MONOTONIC_CLOCK")
        if self._connection is not None:
            utc = self._utc()
            if utc < self._last_utc:
                self._resume_clock_invalid = self._resume_utc is not None
                raise AttemptDenied("UTC_CLOCK_ROLLBACK")
            if self._resume_utc is not None and abs(
                (utc - self._resume_utc).total_seconds() - (now - self._started)
            ) > 2:
                self._resume_clock_invalid = True
                raise AttemptDenied("UTC_CLOCK_DISCONTINUITY")
            self._last_utc = utc
        self._last = now
        return self._base_elapsed + (now - self._started)

    def _past_deadline(self, elapsed, deadline):
        return not self.continuous and (elapsed + self._deadline_credit >= deadline or (
            self._connection is not None
            and (self._last_utc - self._started_utc).total_seconds() >= deadline
        ))

    def phase(self):
        with self._lock:
            return self._checkpoint_phase(self._elapsed())

    def _checkpoint_phase(self, elapsed):
        phase = "ENTRY"
        if self.continuous and self._drain_started is not None:
            phase = "ENDED" if elapsed - self._drain_started >= 60 else "SHUTDOWN"
        elif self._past_deadline(elapsed, 960):
            phase = "ENDED"
        elif self._past_deadline(elapsed, 900):
            phase = "SHUTDOWN"
        if phase != self._recorded_phase:
            self._record(elapsed, "clock")
            self._recorded_phase = phase
        return phase

    @property
    def profile(self):
        return self._profile

    def attempted_providers(self):
        """Return providers with durable attempts, including replayed attempts."""
        with self._lock:
            return {provider for provider, _lane in self._counts}

    def has_exit_attempt(self):
        with self._lock:
            return self._counts["jupiter", True] < RESERVED["jupiter"]

    def status_snapshot(self):
        """Inspect previously charged counts and clocks without advancing the journal."""
        with self._lock:
            try:
                utc = self._utc()
            except AttemptDenied:
                utc = None
            tick = self._clock()
            elapsed = self._base_elapsed + (tick - self._started)
            phase = "ENTRY"
            if (
                self._resume_clock_invalid or utc is None or not isfinite(tick)
                or tick < self._last or utc < self._last_utc
                or (self._resume_utc is not None and abs(
                    (utc - self._resume_utc).total_seconds() - (tick - self._started)
                ) > 2)
            ):
                phase = "CLOCK_UNAVAILABLE"
            elif self.continuous and self._drain_started is not None:
                phase = "ENDED" if elapsed - self._drain_started >= 60 else "SHUTDOWN"
            elif not self.continuous and max((utc - self._started_utc).total_seconds(), elapsed + self._deadline_credit) >= 960:
                phase = "ENDED"
            elif not self.continuous and max((utc - self._started_utc).total_seconds(), elapsed + self._deadline_credit) >= 900:
                phase = "SHUTDOWN"
            usage = []
            for protection, caps in ((False, self._ordinary), (True, RESERVED)):
                for provider, capacity in caps.items():
                    used = self._counts[provider, protection]
                    usage.append({
                        "provider": provider, "lane": "reserved" if protection else "ordinary",
                        "used": used, "remaining": capacity - used,
                    })
            return {
                "session_id": self.session_id, "phase": phase,
                "started_at": self._started_utc,
                "entry_ends_at": None if self.continuous else self._cutoffs(self._started_utc)[0],
                "shutdown_ends_at": None if self.continuous else self._cutoffs(self._started_utc)[1],
                "usage": usage, "ordinary_halted": self._halt_entries,
                "providers_in_backoff": sorted(
                    provider for provider, end in self._blocked.items() if elapsed < end
                ) if phase != "CLOCK_UNAVAILABLE" else None,
            }

    def backoff(self, provider, seconds):
        with self._lock:
            elapsed = self._elapsed()
            if provider not in self._rolling or not isfinite(seconds) or seconds < 0:
                raise AttemptDenied("INVALID_BACKOFF")
            self._record(elapsed, provider, backoff=seconds)
            self._apply_backoff(provider, elapsed, seconds)

    def _apply_backoff(self, provider, elapsed, seconds):
        self._blocked[provider] = max(self._blocked.get(provider, 0), elapsed + seconds)
        self._halt_entries = True

    def halt_entries(self):
        """Stop ordinary I/O immediately. Resumed sessions are already exit-only."""
        with self._lock:
            self._halt_entries = True

    def begin_drain(self):
        """Start the 60-second operator shutdown reserve once, on the budget clock."""
        with self._lock:
            self._halt_entries = True
            if self.continuous and self._drain_started is None:
                self._drain_started = self._elapsed()

    def _continuous_entry_check(self):
        if any(self._counts[provider, False] >= cap for provider, cap in self._ordinary.items()):
            raise AttemptDenied("ORDINARY_PROVIDER_BUDGET_EXHAUSTED")
        if any(self._counts[provider, True] for provider in RESERVED):
            # Full 960-second coverage must be available before a new exposure.
            raise AttemptDenied("INSUFFICIENT_PROTECTION_RESERVE")

    def require_dispatch(self, *, protection):
        """Recheck cutoff after the durable charge and client preparation."""
        with self._lock:
            elapsed = self._elapsed()
            cutoff = 960 if protection else 900
            if self._past_deadline(elapsed, cutoff):
                raise AttemptDenied("REQUEST_CUTOFF")
            if not protection and self._halt_entries:
                raise AttemptDenied("ENTRY_HALTED")
            if self.continuous:
                if self._drain_started is not None:
                    remaining = 60 - (elapsed - self._drain_started)
                    if remaining <= 0:
                        raise AttemptDenied("REQUEST_CUTOFF")
                    return remaining
                return float("inf")
            used = elapsed + self._deadline_credit
            if self._connection is not None:
                used = max(used, (self._last_utc - self._started_utc).total_seconds())
            return cutoff - used

    def require_entry_reserve(self):
        """Prove the adverse-phase reserve through the end of shutdown."""
        with self._lock:
            elapsed = self._elapsed()
            if self._checkpoint_phase(elapsed) != "ENTRY" or self._halt_entries:
                raise AttemptDenied("ENTRY_HALTED")
            if self.continuous:
                self._continuous_entry_check()
                return
            # Half-open [elapsed, 960): the first attempt can occur immediately.
            for provider, cadence in CADENCE.items():
                required = ceil((960 - elapsed) / cadence)
                if RESERVED[provider] - self._counts[provider, True] < required:
                    raise AttemptDenied("INSUFFICIENT_PROTECTION_RESERVE")

    def charge(self, provider, *, protection=False):
        """Charge before I/O. A failed or cancelled request remains counted."""
        with self._lock:
            elapsed = self._elapsed()
            phase = self._checkpoint_phase(elapsed)
            if self.continuous:
                if phase == "ENDED":
                    raise AttemptDenied("REQUEST_CUTOFF")
                if not protection:
                    self._continuous_entry_check()
            self._check_attempt(provider, protection, elapsed)
            self._record(elapsed, provider, protection=protection)
            self._apply_attempt(provider, protection, elapsed)

    def _check_attempt(self, provider, protection, elapsed):
        allocation = RESERVED if protection else self._ordinary
        if provider not in allocation or self._past_deadline(elapsed, 960 if protection else 900):
            raise AttemptDenied("REQUEST_OUT_OF_SCOPE")
        if not protection and self._halt_entries:
            raise AttemptDenied("ENTRY_HALTED")
        if elapsed < self._blocked.get(provider, 0):
            raise AttemptDenied("PROVIDER_BACKOFF")
        if protection and elapsed < self._last_protection.get(provider, -CADENCE[provider]) + CADENCE[provider]:
            raise AttemptDenied("PROTECTION_CADENCE")
        while self._window and elapsed - self._window[0][0] >= 60:
            self._window.popleft()
        if len(self._window) >= 19 or sum(self._counts.values()) >= 205:
            raise AttemptDenied("GLOBAL_ATTEMPT_LIMIT")
        if (
            self._profile in EVIDENCE_BUDGETS and not protection
            and sum(not lane for _, _, lane in self._window) >= 9
        ):
            raise AttemptDenied("ORDINARY_ROLLING_LIMIT")
        key = provider, protection
        if self._counts[key] >= allocation[provider]:
            raise AttemptDenied("SESSION_ATTEMPT_LIMIT")
        reserved_rolling = 60 // CADENCE[provider] if provider in CADENCE else 0
        lane_cap = reserved_rolling if protection else self._rolling[provider] - reserved_rolling
        if sum((source, lane) == key for _, source, lane in self._window) >= lane_cap:
            raise AttemptDenied("ROLLING_ATTEMPT_LIMIT")

    def _apply_attempt(self, provider, protection, elapsed):
        key = provider, protection
        self._counts[key] += 1
        self._window.append((elapsed, provider, protection))
        if protection:
            self._last_protection[provider] = elapsed
