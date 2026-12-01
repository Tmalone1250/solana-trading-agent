"""Fixed provider contracts with an explicit, hard-disabled HTTPS adapter."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from inspect import iscoroutinefunction
import json
import math
import re
import ssl
from uuid import UUID

import httpx

from adaptive_budget import ACTUAL_PROFILE, EVIDENCE_PROFILE, AttemptDenied
from adaptive_quote import MAX_ATOMIC, CandidateQuoteRejected
from state import is_valid_pool_address

RPC_ORIGIN = "https://api.mainnet.solana.com/"
_ENDPOINTS = {
    "gecko": ("gecko", "GET", "https://api.geckoterminal.com/api/v2/networks/solana/trending_pools"),
    "pinned_market": ("dexscreener", "GET", "https://api.dexscreener.com/latest/dex/pairs/solana/"),
    "token_search": ("jupiter", "GET", "https://api.jup.ag/tokens/v2/search"),
    "order": ("jupiter", "GET", "https://api.jup.ag/swap/v2/order"),
    "decision": ("gemini", "POST", "https://generativelanguage.googleapis.com/v1beta/decisions"),
    "rpc": ("rpc", "POST", RPC_ORIGIN),
}
_ACTUAL_SPACING = {"jupiter": 1.25, "dexscreener": 1, "gecko": 6, "gemini": 30, "rpc": 1}


class _ProviderPacer:
    """One in-flight request per provider, with protection first at the next slot."""

    def __init__(self, spacing, ready_at):
        self.spacing = spacing
        self.ready_at = ready_at
        self.active = None
        self.protected_waiters = 0

    @asynccontextmanager
    async def slot(self, loop, *, protection, allow_cooldown_wait):
        if protection:
            self.protected_waiters += 1
        try:
            # The caller supplies the absolute timeout for every wait.
            while True:
                if not protection and (self.protected_waiters or self.active is not None):
                    raise AttemptDenied("PROVIDER_PACING_DEFERRED")
                if self.active is not None:
                    await self.active.wait()
                    continue
                delay = self.ready_at - loop.time()
                if delay <= 0:
                    self.active = asyncio.Event()
                    break
                if not (protection or allow_cooldown_wait):
                    raise AttemptDenied("PROVIDER_PACING_DEFERRED")
                await asyncio.sleep(delay)
        finally:
            if protection:
                self.protected_waiters -= 1
        try:
            yield
        finally:
            self.active.set()
            self.active = None

    @asynccontextmanager
    async def dispatch(self, loop):
        try:
            yield
        finally:
            # Connection setup can suspend before sending. Start the cooldown
            # after the response closes (or this attempt fails or is cancelled).
            self.ready_at = loop.time() + self.spacing


class FixtureTransportRejected(CandidateQuoteRejected):
    """A sanitized request or response failure at the offline fixture boundary."""


@dataclass(frozen=True)
class FixtureKeys:
    jupiter: str = field(repr=False)
    gemini: str = field(repr=False)

    def __post_init__(self):
        if not all(
            type(key) is str and re.fullmatch(r"fixture-[A-Za-z0-9_-]{1,64}", key)
            for key in (self.jupiter, self.gemini)
        ) or self.jupiter == self.gemini:
            raise ValueError("DISTINCT_PROVIDER_FIXTURE_KEYS_REQUIRED")


def retry_seconds(header, now):
    if header and len(header) <= 128:
        if header.isascii() and header.isdecimal():
            return int(header)
        try:
            when = parsedate_to_datetime(header)
            if when.utcoffset() is not None:
                return max(0, (when - now).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return 60


def _unique_fields(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise FixtureTransportRejected("FIXTURE_DUPLICATE_KEY")
    return value


def _not_finite(_):
    raise FixtureTransportRejected("FIXTURE_NONSTANDARD_NUMBER")


def _finite_float(text):
    result = float(text)
    return result if math.isfinite(result) else _not_finite(text)


def _decode(body):
    try:
        return json.loads(
            body.decode("utf-8"), object_pairs_hook=_unique_fields,
            parse_constant=_not_finite, parse_float=_finite_float,
        )
    except UnicodeDecodeError:
        raise FixtureTransportRejected("FIXTURE_ENCODING_INVALID") from None
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, FixtureTransportRejected):
            raise
        raise FixtureTransportRejected("FIXTURE_JSON_SYNTAX") from None


def _valid_decision(body):
    from adaptive_runner import ENTRY

    if type(body) is not dict or body.keys() != {"model", "input", "questions"} or (
        body["model"] != "gemini-decision-1" or type(body["input"]) is not str
        or type(body["questions"]) is not dict or len(body["questions"]) != 1
    ):
        return False
    (key, question), = body["questions"].items()
    try:
        context = _decode(body["input"].encode("utf-8"))
    except UnicodeEncodeError:
        return False
    collection = context.get("collection_id") if type(context) is dict else None
    return (
        re.fullmatch(r"entry_[0-9a-f]{32}", key)
        and type(collection) is str and collection.replace("-", "") == key[6:]
        and type(context.get("version")) is int and context["version"] > 0
        and type(question) is dict and question.keys() == {"type", "instructions", "criteria"}
        and question["type"] == "choice" and type(question["instructions"]) is str
        and type(question["criteria"]) is dict and set(question["criteria"]) == set(ENTRY)
        and all(type(description) is str for description in question["criteria"].values())
    )


def _valid_rpc(body, request_id):
    if type(body) is not dict or body.keys() != {"jsonrpc", "method", "params", "id"} or (
        type(request_id) is not UUID or not request_id.int
        or body["jsonrpc"] != "2.0" or body["id"] != str(request_id)
        or type(body["params"]) is not list
    ):
        return False
    params = body["params"]
    if body["method"] == "getBlockTime":
        return len(params) == 1 and type(params[0]) is int and 0 < params[0] < 2**64
    if body["method"] != "getAccountInfo" or len(params) != 2 or not is_valid_pool_address(params[0]):
        return False
    options = params[1]
    return (
        type(options) is dict and options.keys() <= {"encoding", "commitment", "minContextSlot"}
        and options.get("encoding") == "base64" and options.get("commitment") == "finalized"
        and ("minContextSlot" not in options or type(options["minContextSlot"]) is int
             and 0 < options["minContextSlot"] < 2**64)
    )


def _valid_query(endpoint, params):
    if type(params) is not dict:
        return False
    if endpoint == "gecko":
        return params == {"include": "base_token"}
    if endpoint == "token_search":
        return params.keys() == {"query"} and is_valid_pool_address(params["query"])
    if endpoint == "order":
        if params.keys() != {"inputMint", "outputMint", "amount"}:
            return False
        source, sink, amount = (params[key] for key in ("inputMint", "outputMint", "amount"))
        return (
            is_valid_pool_address(source) and is_valid_pool_address(sink, mint=source)
            and type(amount) is str and re.fullmatch(r"[1-9][0-9]{0,18}", amount)
            and int(amount) <= MAX_ATOMIC
        )
    return not params


class ActualActivationDenied(ValueError):
    """Actual HTTPS requires a separate reviewed code change and operator authorization."""


@dataclass(frozen=True)
class ActualSessionGrant:
    """Identity a separately reviewed source change must supply for exactly one session."""

    owner: UUID
    session_id: UUID
    plan_digest: str
    profile_digest: str
    session_db: str
    startup: str
    start_before: datetime
    stop_at: datetime


def _require_actual_activation() -> ActualSessionGrant:
    from datetime import timedelta, timezone

    grant = ActualSessionGrant(
        owner=UUID("64f94b8a-8b67-4180-a767-4c4b5c5d45f8"),
        session_id=UUID("70aa0fed-bedb-4d58-9432-069df8da5a65"),
        plan_digest="29aeaf5fc27c062e31de4efd8e5d239089ea7fb0e3bbfc428413099eee707a57",
        profile_digest="0a2437130c775512305851bacf74b4120ee288865cc430bf00744f422c0b76dd",
        session_db=(
            "/home/tmalone1250/.chibi/sessions/70aa0fed-bedb-4d58-9432-069df8da5a65/"
            "session.actual-paper.adaptive.duckdb"
        ),
        startup="new",
        start_before=datetime(2026, 12, 1, 17, 54, tzinfo=timezone.utc),
        stop_at=datetime(2026, 12, 1, 18, 10, 15, tzinfo=timezone.utc),
    )
    opening = grant.start_before - timedelta(seconds=120)
    if not opening <= datetime.now(timezone.utc) < grant.stop_at:
        raise ActualActivationDenied("ACTUAL_PAPER_ACTIVATION_DISABLED")
    # Startup callers check start_before. In-flight protection retains stop_at.
    return grant


def _remaining_window(budget, clock, protection, grant):
    remaining = budget.require_dispatch(protection=protection)
    if grant is not None:
        grant_remaining = (grant.stop_at - clock()).total_seconds()
        if grant_remaining <= 0:
            raise ActualActivationDenied("ACTUAL_SESSION_GRANT_EXPIRED")
        remaining = min(remaining, grant_remaining)
    return remaining


@dataclass(frozen=True)
class ActualProviderCredentials:
    jupiter: str = field(repr=False)
    gemini: str = field(repr=False)

    def __post_init__(self):
        if self.jupiter == self.gemini or not all(
            type(key) is str and re.fullmatch(r"[A-Za-z0-9_-]{16,256}", key)
            and not key.lower().startswith("fixture-")
            for key in (self.jupiter, self.gemini)
        ):
            raise ValueError("DISTINCT_SCOPED_PROVIDER_CREDENTIALS_REQUIRED")


class _FixedContractTransport:
    """Keep all charging, endpoints and decoding on one common boundary."""

    def __init__(self, keys):
        self._keys = keys
        self._rpc_slots: dict[tuple[UUID, UUID], int] = {}

    async def request(
        self, budget, clock, endpoint, *, params, protection=False, pool=None,
        body=None, request_id=None, account_request_id=None,
    ):
        grant = None
        if type(self) is ActualContractTransport:
            grant = _require_actual_activation()
            if (
                type(grant) is not ActualSessionGrant or budget is not self._owned_budget
                or budget.session_id != grant.session_id or clock() >= grant.stop_at
            ):
                raise ActualActivationDenied("ACTUAL_SESSION_GRANT_MISMATCH")
            profile = ACTUAL_PROFILE
        elif type(self) is FixtureContractTransport:
            profile = EVIDENCE_PROFILE
        else:
            raise FixtureTransportRejected("FIXED_CONTRACT_CAPABILITY_REQUIRED")
        if type(endpoint) is not str or endpoint not in _ENDPOINTS or budget.profile != profile:
            raise FixtureTransportRejected("FIXTURE_ENDPOINT_OUT_OF_SCOPE")
        if not _valid_query(endpoint, params) or type(protection) is not bool or (
            protection and endpoint not in ("order", "pinned_market")
        ):
            raise FixtureTransportRejected("FIXTURE_REQUEST_OUT_OF_SCOPE")
        if (endpoint == "pinned_market" and not is_valid_pool_address(pool)) or (
            endpoint != "pinned_market" and pool is not None
        ):
            raise FixtureTransportRejected("FIXTURE_REQUEST_OUT_OF_SCOPE")
        provider, method, url = _ENDPOINTS[endpoint]
        if method == "POST":
            limit = 512 if endpoint == "rpc" else 8192
            if type(body) is not bytes or not 1 <= len(body) <= limit:
                raise FixtureTransportRejected("FIXTURE_REQUEST_OUT_OF_SCOPE")
            decoded = _decode(body)
            valid = _valid_rpc(decoded, request_id) if endpoint == "rpc" else _valid_decision(decoded)
            if not valid:
                raise FixtureTransportRejected("FIXTURE_REQUEST_OUT_OF_SCOPE")
        elif body is not None:
            raise FixtureTransportRejected("FIXTURE_REQUEST_OUT_OF_SCOPE")
        if request_id is not None and (
            type(request_id) is not UUID or not request_id.int
            or endpoint not in ("rpc", "pinned_market", "token_search")
        ):
            raise FixtureTransportRejected("FIXTURE_REQUEST_OUT_OF_SCOPE")
        if endpoint == "rpc" and decoded["method"] == "getBlockTime":
            if (
                type(account_request_id) is not UUID or account_request_id == request_id
                or self._rpc_slots.pop((budget.session_id, account_request_id), None) != decoded["params"][0]
            ):
                raise FixtureTransportRejected("FIXTURE_RPC_CONTEXT_MISMATCH")
        elif account_request_id is not None:
            raise FixtureTransportRejected("FIXTURE_REQUEST_OUT_OF_SCOPE")
        if pool is not None:
            url += pool
        headers = {"Accept-Encoding": "identity"}
        if provider == "jupiter":
            headers["x-api-key"] = self._keys.jupiter
        elif provider == "gemini":
            headers["x-goog-api-key"] = self._keys.gemini
        if method == "POST":
            headers["Content-Type"] = "application/json"
        if request_id is not None and endpoint != "rpc" and type(self) is FixtureContractTransport:
            headers["X-Chibi-Fixture-Request-ID"] = str(request_id)
        if grant is None:
            budget.charge(provider, protection=protection)
        response_limit = 2_000_000 if endpoint == "rpc" else 128 * 1024
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 3
        try:
            if grant is not None:
                deadline = min(deadline, loop.time() + _remaining_window(budget, clock, protection, grant))
            async with asyncio.timeout_at(deadline) as timeout:
                async with AsyncExitStack() as stack:
                    if grant is not None:
                        pacer = self._pacers[provider]
                        # These sequential requests complete an evidence pair or BUY quote.
                        await stack.enter_async_context(pacer.slot(
                            loop, protection=protection,
                            allow_cooldown_wait=account_request_id is not None or endpoint == "order",
                        ))
                    client = await stack.enter_async_context(self._client())
                    if grant is not None:
                        _remaining_window(budget, clock, protection, grant)
                        if loop.time() >= deadline:
                            raise FixtureTransportRejected("FIXTURE_TIMEOUT")
                        budget.charge(provider, protection=protection)
                    remaining = _remaining_window(budget, clock, protection, grant)
                    deadline = min(deadline, loop.time() + remaining)
                    if loop.time() >= deadline:
                        raise FixtureTransportRejected("FIXTURE_TIMEOUT")
                    timeout.reschedule(deadline)
                    if grant is not None:
                        await stack.enter_async_context(pacer.dispatch(loop))
                    async with client.stream(
                        method, url, params=params or None, headers=headers, content=body,
                    ) as response:
                        if response.status_code == 429:
                            wait = retry_seconds(response.headers.get("Retry-After"), clock())
                            budget.backoff(provider, wait)
                            raise FixtureTransportRejected("FIXTURE_RATE_LIMITED")
                        if 300 <= response.status_code < 400:
                            raise FixtureTransportRejected("FIXTURE_REDIRECT_DENIED")
                        if response.status_code != 200:
                            raise FixtureTransportRejected("FIXTURE_HTTP_UNAVAILABLE")
                        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                            raise FixtureTransportRejected("FIXTURE_CONTENT_ENCODING_UNSUPPORTED")
                        received = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(received) + len(chunk) > response_limit:
                                raise FixtureTransportRejected("FIXTURE_BODY_LIMIT")
                            received.extend(chunk)
                        result = _decode(received)
                        if loop.time() >= deadline:
                            raise FixtureTransportRejected("FIXTURE_TIMEOUT")
                        if grant is not None:
                            _remaining_window(budget, clock, protection, grant)
                        if endpoint == "rpc" and decoded["method"] == "getAccountInfo":
                            self._remember_context(result, budget.session_id, request_id)
                        return result
        except (TimeoutError, httpx.TimeoutException):
            raise FixtureTransportRejected("FIXTURE_TIMEOUT") from None
        except (ActualActivationDenied, FixtureTransportRejected, AttemptDenied):
            raise
        except Exception:
            raise FixtureTransportRejected("FIXTURE_TRANSPORT_UNAVAILABLE") from None

    def _remember_context(self, payload, session_id, request_id):
        if type(payload) is not dict or (
            payload.get("jsonrpc") != "2.0" or payload.get("id") != str(request_id) or "error" in payload
        ):
            return
        result = payload.get("result")
        context = result.get("context") if type(result) is dict else None
        slot = context.get("slot") if type(context) is dict else None
        if type(slot) is int and 0 < slot < 2**64:
            self._rpc_slots[session_id, request_id] = slot


class FixtureContractTransport(_FixedContractTransport):
    def __init__(self, handler, keys):
        if type(keys) is not FixtureKeys or not (
            iscoroutinefunction(handler) or iscoroutinefunction(getattr(handler, "__call__", None))
        ):
            raise TypeError("OFFLINE_PROVIDER_FIXTURE_REQUIRED")
        super().__init__(keys)
        self._mock = httpx.MockTransport(handler)

    def _client(self):
        return httpx.AsyncClient(transport=self._mock, trust_env=False, follow_redirects=False)


class ActualContractTransport(_FixedContractTransport):
    def __init__(self, credentials):
        _require_actual_activation()
        if type(credentials) is not ActualProviderCredentials:
            raise TypeError("SCOPED_PROVIDER_CREDENTIALS_REQUIRED")
        super().__init__(credentials)
        self._owned_budget = None

    def _bind_owned_budget(self, budget):
        grant = _require_actual_activation()
        if self._owned_budget is not None or budget.profile != ACTUAL_PROFILE or budget.session_id != grant.session_id:
            raise ActualActivationDenied("ACTUAL_SESSION_BUDGET_MISMATCH")
        # A replayed charge could have reached the network just before exit.
        # Give previously attempted providers a full cooldown on each bind.
        attempted = budget.attempted_providers()
        now = asyncio.get_running_loop().time()
        self._pacers = {
            provider: _ProviderPacer(spacing, now + spacing if provider in attempted else now)
            for provider, spacing in _ACTUAL_SPACING.items()
        }
        self._owned_budget = budget

    def _client(self):
        _require_actual_activation()
        # Load system roots explicitly. Exclude SSL_CERT_* and proxy environment overrides.
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
        transport = httpx.AsyncHTTPTransport(verify=tls, trust_env=False, retries=0)
        return httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False)


def is_fixed_contract(transport):
    return type(transport) in (FixtureContractTransport, ActualContractTransport)
