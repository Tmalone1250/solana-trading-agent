"""Strict, presence-only inspection of the two scoped dotenv definitions."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat

_NAMES = ("JUPITER_API_KEY", "GEMINI_API_KEY")
_LIMIT = 64 * 1024
_TARGET = re.compile(rb"^(?:export[ \t]+)?(JUPITER_API_KEY|GEMINI_API_KEY)\b")
_VALUE = re.compile(rb"""=[ \t]*(?:"([A-Za-z0-9_-]*)"|'([A-Za-z0-9_-]*)'|([A-Za-z0-9_-]*))(?:[ \t]+\#.*|[ \t]*)$""")


@dataclass(frozen=True)
class CredentialPresence:
    jupiter: str
    gemini: str


def _file_values(path: Path):
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("CREDENTIAL_FILE_INVALID")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return {"JUPITER_API_KEY": None, "GEMINI_API_KEY": None}
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or info.st_size > _LIMIT
        ):
            raise ValueError("CREDENTIAL_FILE_NOT_PRIVATE")
        contents = stream.read(_LIMIT + 1)
        if len(contents) > _LIMIT or b"\0" in contents:
            raise ValueError("CREDENTIAL_FILE_INVALID")

    values = {}
    # Only ordinary single-line dotenv assignments are supported. An open
    # quote elsewhere could make a later apparent target assignment ambiguous.
    for raw in contents.splitlines():
        line = raw.strip()
        target = _TARGET.match(line)
        if target is None:
            if not line.startswith(b"#") and b"=" in line:
                rhs = line.split(b"=", 1)[1].lstrip()
                if rhs[:1] in (b"'", b'"') and rhs.count(rhs[:1]) == 1:
                    raise ValueError("CREDENTIAL_FILE_AMBIGUOUS")
            continue
        name = target[1].decode("ascii")
        match = _VALUE.fullmatch(line[target.end():].lstrip())
        if name in values or match is None:
            raise ValueError("CREDENTIAL_DEFINITION_INVALID")
        values[name] = next(part for part in match.groups() if part is not None)
    return {name: values.get(name) for name in _NAMES}


def _presence(value):
    if not value:
        return "MISSING"
    text = value.lower()
    if text in {b"none", b"null", b"changeme", b"placeholder", b"test", b"your_api_key", b"example"} or (
        text.startswith((b"your_", b"replace_", b"placeholder", b"fixture-", b"example_"))
    ):
        return "PLACEHOLDER"
    return "PRESENT_NONEMPTY"


def inspect_credential_presence(path: Path):
    try:
        values = _file_values(path)
        return CredentialPresence(*(_presence(values[name]) for name in _NAMES))
    except (OSError, ValueError, RuntimeError):
        return CredentialPresence("UNREADABLE", "UNREADABLE")


def load_actual_credentials(path: Path):
    from adaptive_contract_transport import ActualProviderCredentials, _require_actual_activation

    _require_actual_activation()
    try:
        values = _file_values(path)
        if not all(_presence(values[name]) == "PRESENT_NONEMPTY" for name in _NAMES):
            raise ValueError
        return ActualProviderCredentials(*(values[name].decode("ascii") for name in _NAMES))
    except (OSError, ValueError, RuntimeError):
        raise ValueError("SCOPED_CREDENTIALS_UNAVAILABLE") from None
