"""Exclusively owned, cross-session storage for offline paper adverse evidence."""

from contextlib import closing
from datetime import datetime
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
from uuid import UUID, uuid4

from adaptive_budget import ACTUAL_PROFILE, EVIDENCE_BUDGETS, EVIDENCE_PROFILE
from adaptive_mint_evidence import ORIGIN
from state import is_valid_pool_address

CLUSTER = "solana-mainnet"
SCHEMA = "evidence-paper-safety-v1"
PROVENANCE = "offline_real_contract_fixture"
_RULES = {
    "TOKEN_V2_IS_SUS": ("jupiter-token-v2", "current"),
    "ACTIVE_MINT_OR_FREEZE_AUTHORITY": (ORIGIN, "current"),
    "HISTORICAL_DANGER": ("rugcheck-fixture-archive", "historical"),
    "HISTORICAL_RUGGED": ("rugcheck-fixture-archive", "historical"),
    "HISTORICAL_WARN": ("rugcheck-fixture-archive", "historical"),
}
_TABLES = (
    "CREATE TABLE ownership (owner TEXT NOT NULL, profile TEXT NOT NULL, "
    "cluster TEXT NOT NULL, schema_version TEXT NOT NULL, origin TEXT NOT NULL, "
    "floor TEXT NOT NULL, pending TEXT, digest TEXT NOT NULL)",
    "CREATE TABLE observations (mint TEXT NOT NULL, reason TEXT NOT NULL, source TEXT NOT NULL, "
    "observation_kind TEXT NOT NULL, observed_at TEXT NOT NULL, evidence_id TEXT NOT NULL, "
    "PRIMARY KEY (mint, reason)) WITHOUT ROWID",
)


class SafetyStoreRejected(ValueError):
    """The store cannot vouch for the persistent entry gate."""


def _owned(path):
    info = path.stat(follow_symlinks=False)
    if (
        not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
        or info.st_uid != os.geteuid() or info.st_mode & 0o077
    ):
        raise SafetyStoreRejected("SAFETY_STORE_OWNERSHIP_INVALID")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


class AdverseStore:
    """Calls are serialized by the runtime DB lock and a lifetime directory flock.

    Lock order: session DB lock, then SQLite operation (no lock or transaction spans
    fixture I/O). The pending ticket commits before collection. An interrupted
    collection or uncommitted adverse write leaves the durable entry gate closed.
    """

    @classmethod
    def provision(cls, directory: Path, *, profile=EVIDENCE_PROFILE):
        owner = uuid4()
        cls._validate_location(directory, owner)
        identity = cls._identity(owner, profile)
        directory.mkdir(mode=0o700, exist_ok=False)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = directory / "safety.sqlite"
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
            with closing(cls._connect(path)) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                for schema in _TABLES:
                    conn.execute(schema)
                state = (*identity, "0", None)
                conn.execute(
                    "INSERT INTO ownership VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (*state, cls._digest(state, [])),
                )
            os.fsync(fd)
            parent_fd = os.open(directory.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
        finally:
            os.close(fd)
        return owner

    @staticmethod
    def _validate_location(directory, owner):
        if (
            type(owner) is not UUID or owner.int == 0 or not directory.is_absolute()
            or directory.resolve() != directory or not directory.parent.is_dir()
        ):
            raise SafetyStoreRejected("SAFETY_STORE_OWNERSHIP_INVALID")

    @staticmethod
    def _identity(owner, profile):
        if profile not in EVIDENCE_BUDGETS:
            raise SafetyStoreRejected("SAFETY_STORE_PROFILE_INVALID")
        return str(owner), profile, CLUSTER, SCHEMA, ORIGIN

    @staticmethod
    def _connect(path):
        conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0, check_same_thread=False)
        try:
            conn.execute("PRAGMA trusted_schema=OFF")
            if conn.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                raise SafetyStoreRejected("SAFETY_STORE_JOURNAL_INVALID")
            conn.execute("PRAGMA synchronous=EXTRA")
        except BaseException:
            conn.close()
            raise
        return conn

    def __init__(self, directory: Path, owner: UUID, *, profile=EVIDENCE_PROFILE):
        self._validate_location(directory, owner)
        self.path = directory / "safety.sqlite"
        self._expected = self._identity(owner, profile)
        self._fd = self._conn = None
        try:
            self._fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            info = os.fstat(self._fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise SafetyStoreRejected("SAFETY_STORE_OWNERSHIP_INVALID")
            self._directory_id = info.st_dev, info.st_ino
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._file_stamp = _owned(self.path)
            self._check_files()
            self._conn = self._connect(self.path)
            if (
                self._conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or set(self._conn.execute("SELECT sql FROM sqlite_schema").fetchall())
                != {(statement,) for statement in _TABLES}
            ):
                raise SafetyStoreRejected("SAFETY_STORE_INTEGRITY_INVALID")
            self._file_stamp = _owned(self.path)
            self._data_version = self._conn.execute("PRAGMA data_version").fetchone()
            self._state(verify_digest=True)
        except (OSError, sqlite3.Error, ValueError):
            self.close()
            raise SafetyStoreRejected("SAFETY_STORE_UNAVAILABLE") from None

    def _check_files(self):
        info = self.path.parent.stat(follow_symlinks=False)
        if (
            self._directory_id != (info.st_dev, info.st_ino)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077
            or self._file_stamp != _owned(self.path)
        ):
            raise SafetyStoreRejected("SAFETY_STORE_OWNERSHIP_INVALID")
        for suffix in ("-wal", "-shm"):
            if os.path.lexists(f"{self.path}{suffix}"):
                raise SafetyStoreRejected("SAFETY_STORE_JOURNAL_INVALID")
        journal = Path(f"{self.path}-journal")
        if os.path.lexists(journal):
            _owned(journal)

    def claim_actual_session(self, session_id):
        """Burn a new-session authorization before the session directory is created."""
        if self._expected[1] != ACTUAL_PROFILE or type(session_id) is not UUID or not session_id.int:
            raise SafetyStoreRejected("ACTUAL_SESSION_CLAIM_INVALID")
        self.ready_floor()
        try:
            fd = os.open(
                f".session-{session_id}.claimed",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                dir_fd=self._fd,
            )
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(self._fd)
        except OSError:
            raise SafetyStoreRejected("ACTUAL_SESSION_CLAIM_FAILED") from None

    def require_actual_claim(self, session_id):
        if self._expected[1] != ACTUAL_PROFILE or type(session_id) is not UUID or not session_id.int:
            raise SafetyStoreRejected("ACTUAL_SESSION_CLAIM_INVALID")
        self._state()
        try:
            stamp = _owned(self.path.parent / f".session-{session_id}.claimed")
            if stamp[2] != 0:
                raise ValueError
        except (OSError, ValueError):
            raise SafetyStoreRejected("ACTUAL_SESSION_CLAIM_MISSING") from None

    def close(self):
        try:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
        finally:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    @staticmethod
    def _digest(state, observations):
        contents = json.dumps((state, observations), separators=(",", ":"))
        return sha256(contents.encode()).hexdigest()

    def _observations(self):
        return self._conn.execute("SELECT * FROM observations ORDER BY mint, reason").fetchall()

    def _state(self, *, verify_digest=False):
        try:
            self._check_files()
            rows = self._conn.execute("SELECT * FROM ownership LIMIT 2").fetchall()
            if len(rows) != 1 or rows[0][:5] != self._expected:
                raise ValueError
            if verify_digest:
                observations = self._observations()
                for observation in observations:
                    self._validate_observation(observation)
                if rows[0][-1] != self._digest(rows[0][:-1], observations):
                    raise ValueError
            if self._conn.execute("PRAGMA data_version").fetchone() != self._data_version:
                raise ValueError
            slot, ticket = rows[0][5:7]
            if (
                type(slot) is not str or len(slot) > 20 or str(int(slot)) != slot
                or not 0 <= int(slot) < 2**64
                or (ticket is not None and str(UUID(ticket)) != ticket)
            ):
                raise ValueError
            return int(slot), ticket
        except (AttributeError, OSError, sqlite3.Error, TypeError, ValueError):
            raise SafetyStoreRejected("SAFETY_STORE_UNAVAILABLE") from None

    @staticmethod
    def _validate_observation(row):
        mint, reason, source, kind, observed, evidence_id = row
        try:
            valid = (
                is_valid_pool_address(mint) and _RULES.get(reason) == (source, kind)
                and datetime.fromisoformat(observed).utcoffset() is not None
                and str(UUID(evidence_id)) == evidence_id
            )
        except (TypeError, ValueError, AttributeError):
            valid = False
        if not valid:
            raise SafetyStoreRejected("SAFETY_STORE_OBSERVATION_INVALID")

    def _write(self, sql, args=()):
        try:
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute(sql, args)
                state = self._conn.execute(
                    "SELECT owner, profile, cluster, schema_version, origin, floor, pending FROM ownership",
                ).fetchone()
                self._conn.execute("UPDATE ownership SET digest = ?", (self._digest(state, self._observations()),))
            stamp = _owned(self.path)
            if stamp[:2] != self._file_stamp[:2]:
                raise SafetyStoreRejected("SAFETY_STORE_OWNERSHIP_INVALID")
            self._file_stamp = stamp
        except (OSError, sqlite3.Error):
            raise SafetyStoreRejected("SAFETY_STORE_WRITE_FAILED") from None

    def begin(self, ticket):
        floor = self.ready_floor()
        self._write("UPDATE ownership SET pending = ?", (str(ticket),))
        return floor

    def ready_floor(self):
        floor, pending = self._state()
        if pending is not None:
            raise SafetyStoreRejected("SAFETY_COLLECTION_PENDING")
        return floor

    def _confirm_ticket(self, ticket):
        floor, pending = self._state()
        if pending != str(ticket):
            raise SafetyStoreRejected("SAFETY_COLLECTION_OWNERSHIP_LOST")
        return floor

    def record(self, ticket, mint, reason, observed, evidence_id):
        self._confirm_ticket(ticket)
        row = (mint, reason, *_RULES[reason], observed.isoformat(), str(evidence_id))
        self._validate_observation(row)
        self._write("INSERT OR IGNORE INTO observations VALUES (?, ?, ?, ?, ?, ?)", row)

    def finish(self, ticket, slot=None):
        floor = self._confirm_ticket(ticket)
        if slot is not None and (type(slot) is not int or not floor <= slot < 2**64):
            raise SafetyStoreRejected("SAFETY_SLOT_REGRESSED")
        self._write("UPDATE ownership SET floor = ?, pending = NULL", (str(floor if slot is None else slot),))

    def veto(self, mint):
        self._state()
        try:
            rows = self._conn.execute(
                "SELECT * FROM observations WHERE mint = ? ORDER BY reason", (mint,),
            ).fetchall()
        except sqlite3.Error:
            raise SafetyStoreRejected("SAFETY_STORE_UNAVAILABLE") from None
        for row in rows:
            self._validate_observation(row)
            if row[1] != "HISTORICAL_WARN":
                return row[1]
        return None
