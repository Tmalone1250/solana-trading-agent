"""Read-only Linux synchronization evidence for an owned actual-paper runtime."""

from ctypes import CDLL, POINTER, Structure, byref, c_int, c_long, c_uint, sizeof
from dataclasses import dataclass
from datetime import datetime, timezone
import sys
from time import monotonic

from adaptive_mint_evidence import ClockEvidence

_TIME_OK = 0
MAX_KERNEL_CLOCK_ERROR_US = 250_000  # Candidate policy pending 4C ratification.
_UNCERTAIN_FLAGS = 0x0010 | 0x0020 | 0x0040 | 0x1000  # Leap insertion/deletion, unsynced, clock error.


# Linux LP64 struct timex. Unsupported ABIs fail closed before calling libc.
class _Timex(Structure):
    _fields_ = [
        ("modes", c_uint), ("offset", c_long), ("freq", c_long), ("maxerror", c_long),
        ("esterror", c_long), ("status", c_int), ("constant", c_long), ("precision", c_long),
        ("tolerance", c_long), ("time_seconds", c_long), ("time_subseconds", c_long),
        ("tick", c_long), ("ppsfreq", c_long), ("jitter", c_long), ("shift", c_int),
        ("stabil", c_long), ("jitcnt", c_long), ("calcnt", c_long), ("errcnt", c_long),
        ("stbcnt", c_long), ("tai", c_int), ("reserved", c_int * 11),
    ]


@dataclass(frozen=True)
class KernelClockStatus:
    state: int | None = None
    flags: int | None = None
    maximum_error_us: int | None = None
    estimated_error_us: int | None = None

    @property
    def synchronized(self):
        return (
            self.state == _TIME_OK and self.flags is not None and self.flags >= 0
            and not self.flags & _UNCERTAIN_FLAGS
            and self.maximum_error_us is not None and 0 <= self.maximum_error_us <= MAX_KERNEL_CLOCK_ERROR_US
            and self.estimated_error_us is not None and 0 <= self.estimated_error_us <= MAX_KERNEL_CLOCK_ERROR_US
        )


def read_kernel_clock():
    if not sys.platform.startswith("linux") or sizeof(c_long) != 8 or sizeof(_Timex) != 208:
        return KernelClockStatus()
    try:
        query = CDLL(None, use_errno=True).adjtimex
        query.argtypes = [POINTER(_Timex)]
        query.restype = c_int
        fields = _Timex()  # modes=0 is a status query, with no clock adjustment.
        state = query(byref(fields))
    except (AttributeError, OSError):
        return KernelClockStatus()
    if state < 0:
        return KernelClockStatus()
    return KernelClockStatus(state, fields.status, fields.maxerror, fields.esterror)


class LinuxPaperClock:
    """Keep UTC and monotonic under runtime ownership. Each BUY check queries Linux."""

    @staticmethod
    def utc():
        return datetime.now(timezone.utc)

    @staticmethod
    def monotonic():
        return monotonic()

    def evidence(self):
        status = read_kernel_clock()
        return ClockEvidence(self.utc(), self.monotonic(), status.synchronized)
