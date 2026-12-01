"""Scoped credential input and presence-only inspection for actual paper."""

from dataclasses import dataclass
import getpass
import os
from pathlib import Path
import re
import stat
import sys
import termios
import warnings

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_NAMES = ("JUPITER_API_KEY", "GEMINI_API_KEY")
_LIMIT = 64 * 1024
_TARGET = re.compile(rb"^(?:export[ \t]+)?(JUPITER_API_KEY|GEMINI_API_KEY)\b")
_VALUE = re.compile(rb"""=[ \t]*(?:"([A-Za-z0-9_-]*)"|'([A-Za-z0-9_-]*)'|([A-Za-z0-9_-]*))(?:[ \t]+\#.*|[ \t]*)$""")


@dataclass(frozen=True)
class CredentialPresence:
    jupiter: str
    gemini: str


class _ProviderSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    JUPITER_API_KEY: SecretStr = SecretStr("")
    GEMINI_API_KEY: SecretStr = SecretStr("")


def load_dotenv_credentials(path: Path):
    from adaptive_contract_transport import ActualProviderCredentials, _require_actual_activation

    _require_actual_activation()
    try:
        settings = _ProviderSettings(_env_file=path)
        jupiter = settings.JUPITER_API_KEY.get_secret_value()
        gemini = settings.GEMINI_API_KEY.get_secret_value()
        if any(_presence(key.encode("ascii")) != "PRESENT_NONEMPTY" for key in (jupiter, gemini)):
            raise ValueError
        return ActualProviderCredentials(jupiter, gemini)
    except (OSError, ValueError, RuntimeError):
        raise ValueError("SCOPED_CREDENTIALS_UNAVAILABLE") from None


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


def prompt_actual_credentials():
    from adaptive_contract_transport import ActualProviderCredentials, _require_actual_activation

    _require_actual_activation()
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC)
        try:
            if not os.isatty(fd) or os.tcgetpgrp(fd) != os.getpgrp():
                raise ValueError
            termios.tcgetattr(fd)
            with warnings.catch_warnings():
                # getpass reopens /dev/tty. Prevent its stdin fallback even if
                # the terminal disappears after this check.
                warnings.simplefilter("error", getpass.GetPassWarning)
                previous_stdin = sys.stdin
                sys.stdin = None
                try:
                    credentials = ActualProviderCredentials(
                        getpass.getpass("Jupiter API key: "),
                        getpass.getpass("Gemini API key: "),
                    )
                finally:
                    sys.stdin = previous_stdin
        finally:
            os.close(fd)
        if any(_presence(key.encode("ascii")) != "PRESENT_NONEMPTY"
               for key in (credentials.jupiter, credentials.gemini)):
            raise ValueError
        return credentials
    except (OSError, termios.error, ValueError, RuntimeError, getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        raise ValueError("SCOPED_CREDENTIALS_UNAVAILABLE") from None
