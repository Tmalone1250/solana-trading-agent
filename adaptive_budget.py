"""Outbound attempt accounting for the offline candidate smoke profile."""

from collections import Counter, deque
from datetime import timedelta, timezone
from math import ceil, isfinite
from threading import Lock
from uuid import uuid4


ROLLING = {"jupiter": 8, "dexscreener": 8, "rugcheck": 1, "gecko": 1, "gemini": 1}
ORDINARY = {"jupiter": 18, "dexscreener": 12, "rugcheck": 5, "gecko": 5, "gemini": 5}
RESERVED = {"jupiter": 64, "dexscreener": 96}
CADENCE = {"jupiter": 15, "dexscreener": 10}


class AttemptDenied(ValueError):
    """A candidate request would violate the offline attempt profile."""


class CandidateBudget:
    """Single offline session with atomic rolling and session attempt limits."""

    def __init__(self, clock, *, wall_clock=None, connection=None, lock=None):
        self._clock = clock
        self._started = clock()
        if not isfinite(self._started):
            raise AttemptDenied("INVALID_MONOTONIC_CLOCK")
        self._last = self._started
        self._lock = lock if lock is not None else Lock()
        self._connection = connection
        self._wall_clock = wall_clock
        if connection is not None:
            self._initialize_journal()
        self._window = deque()
        self._counts = Counter()
        self._blocked = {}
        self._halt_entries = False
        self._last_protection = {}

    def _utc(self):
        now = self._wall_clock()
        if now.utcoffset() is None:
            raise AttemptDenied("INVALID_UTC_CLOCK")
        return now.astimezone(timezone.utc)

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
            "INSERT INTO adaptive_candidate_session VALUES (?, ?, ?, ?)",
            [str(uuid4()), start, start + timedelta(seconds=900), start + timedelta(seconds=960)],
        )
        self._sequence = 0

    def _record(self, elapsed, provider, *, protection=None, backoff=None):
        if self._connection is not None:
            self._connection.execute(
                "INSERT INTO adaptive_candidate_budget_events VALUES (?, ?, ?, ?, ?, ?)",
                [self._sequence, self._last_utc, elapsed, provider, protection, backoff],
            )
            self._sequence += 1

    def _elapsed(self):
        now = self._clock()
        if not isfinite(now) or now < self._last:
            raise AttemptDenied("INVALID_MONOTONIC_CLOCK")
        if self._connection is not None:
            utc = self._utc()
            if utc < self._last_utc:
                raise AttemptDenied("UTC_CLOCK_ROLLBACK")
            self._last_utc = utc
        self._last = now
        return now - self._started

    def _past_deadline(self, elapsed, deadline):
        return elapsed >= deadline or (
            self._connection is not None
            and (self._last_utc - self._started_utc).total_seconds() >= deadline
        )

    def phase(self):
        with self._lock:
            elapsed = self._elapsed()
            if self._past_deadline(elapsed, 960):
                return "ENDED"
            if self._past_deadline(elapsed, 900):
                return "SHUTDOWN"
            return "ENTRY"

    def backoff(self, provider, seconds):
        with self._lock:
            elapsed = self._elapsed()
            if provider not in ROLLING or not isfinite(seconds) or seconds < 0:
                raise AttemptDenied("INVALID_BACKOFF")
            self._record(elapsed, provider, backoff=seconds)
            self._blocked[provider] = max(self._blocked.get(provider, 0), elapsed + seconds)
            self._halt_entries = True

    def require_entry_reserve(self):
        """Prove the adverse-phase reserve through the end of shutdown."""
        with self._lock:
            elapsed = self._elapsed()
            if self._past_deadline(elapsed, 900) or self._halt_entries:
                raise AttemptDenied("ENTRY_HALTED")
            # Half-open [elapsed, 960): the first attempt can occur immediately.
            for provider, cadence in CADENCE.items():
                required = ceil((960 - elapsed) / cadence)
                if RESERVED[provider] - self._counts[provider, True] < required:
                    raise AttemptDenied("INSUFFICIENT_PROTECTION_RESERVE")

    def charge(self, provider, *, protection=False):
        """Charge before I/O. A failed or cancelled request remains counted."""
        with self._lock:
            elapsed = self._elapsed()
            allocation = RESERVED if protection else ORDINARY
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
            key = provider, protection
            if self._counts[key] >= allocation[provider]:
                raise AttemptDenied("SESSION_ATTEMPT_LIMIT")
            reserved_rolling = 60 // CADENCE[provider] if provider in CADENCE else 0
            lane_cap = reserved_rolling if protection else ROLLING[provider] - reserved_rolling
            if sum((source, lane) == key for _, source, lane in self._window) >= lane_cap:
                raise AttemptDenied("ROLLING_ATTEMPT_LIMIT")
            self._record(elapsed, provider, protection=protection)
            self._counts[key] += 1
            self._window.append((elapsed, provider, protection))
            if protection:
                self._last_protection[provider] = elapsed
