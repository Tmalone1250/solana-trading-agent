"""Fixed synthetic provider requests over an injected mock transport."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import math
import re
from urllib.parse import urlsplit

import httpx

from adaptive_contract_transport import FixtureContractTransport, retry_seconds as _retry_seconds
from adaptive_quote import MAX_ATOMIC, CandidateQuoteRejected
from config import SOL_MINT
from state import is_valid_pool_address


_MAX_RESPONSE_BYTES = 128 * 1024
_ENDPOINTS = {
    "order": ("jupiter", "https://jupiter.invalid/swap/v2/order", {"inputMint", "outputMint", "amount"}),
    "token_search": ("jupiter", "https://jupiter.invalid/tokens/v2/search", {"query"}),
    "token_trending": ("jupiter", "https://jupiter.invalid/tokens/v2/toptrending/5m", set()),
    "gecko": ("gecko", "https://gecko.invalid/api/v2/networks/solana/trending_pools", {"include"}),
    "rugcheck": ("rugcheck", "https://rugcheck.invalid/v1/tokens/", set()),
    "decision": ("gemini", "https://gemini.invalid/v1beta/decisions", set()),
    "pinned_market": ("dexscreener", "https://dexscreener.invalid/latest/dex/pairs/solana/", set()),
}


def _invalid_constant(_):
    raise CandidateQuoteRejected("INVALID_JSON_CONSTANT")


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise CandidateQuoteRejected("DUPLICATE_QUOTE_FIELD")
    return result


async def fetch_candidate_quote(handler, budget, clock, *, input_mint, output_mint, amount, protection=False):
    """Request a synthetic Jupiter order with the no-taker query contract."""
    if (
        not is_valid_pool_address(input_mint) or not is_valid_pool_address(output_mint, mint=input_mint)
        or type(amount) is not int or not 1 <= amount <= MAX_ATOMIC
    ):
        raise CandidateQuoteRejected("INVALID_CANDIDATE_REQUEST")
    return await _request(
        handler, budget, clock, endpoint="order", protection=protection,
        params={"inputMint": input_mint, "outputMint": output_mint, "amount": str(amount)},
    )


@dataclass(frozen=True)
class TokenV2Evidence:
    mint: str
    is_sus: bool | None
    decimals: int | None = None
    symbol: str | None = None


async def fetch_token_v2_search(handler, budget, clock, *, mint, request_id=None):
    if not is_valid_pool_address(mint):
        raise CandidateQuoteRejected("INVALID_TOKEN_REQUEST")
    payload = await _request(handler, budget, clock, endpoint="token_search", params={"query": mint}, request_id=request_id)
    try:
        rows = _token_rows(payload)
        if len(rows) == 1 and rows[0].mint == mint:
            return rows[0]
    except CandidateQuoteRejected:
        if request_id is None:
            raise
    reason = "TOKEN_V2_SCHEMA_OR_IDENTITY_INVALID" if request_id is not None else "TOKEN_V2_UNAVAILABLE"
    raise CandidateQuoteRejected(reason)


async def fetch_token_v2_trending(handler, budget, clock):
    payload = await _request(handler, budget, clock, endpoint="token_trending", params={})
    return _token_rows(payload)


def _token_rows(payload):
    if not isinstance(payload, list) or len(payload) > 100:
        raise CandidateQuoteRejected("TOKEN_V2_UNAVAILABLE")
    rows = {}
    for item in payload:
        mint = item.get("id") if isinstance(item, dict) else None
        if not is_valid_pool_address(mint) or mint in rows:
            raise CandidateQuoteRejected("TOKEN_V2_UNAVAILABLE")
        audit = item.get("audit", {})
        if not isinstance(audit, dict) or ("isSus" in audit and type(audit["isSus"]) is not bool):
            raise CandidateQuoteRejected("TOKEN_V2_UNAVAILABLE")
        decimals, symbol = item.get("decimals"), item.get("symbol")
        if decimals is not None and (type(decimals) is not int or not 0 <= decimals <= 18):
            raise CandidateQuoteRejected("TOKEN_V2_UNAVAILABLE")
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,24}", symbol):
            symbol = None
        rows[mint] = TokenV2Evidence(mint, audit.get("isSus"), decimals, symbol)
    return tuple(rows.values())


@dataclass(frozen=True)
class PinnedMarket:
    pool: str
    mint: str
    dex: str
    observed_at: datetime
    price_native: Decimal
    liquidity_usd: Decimal
    buys_5m: int | None = None
    sells_5m: int | None = None
    return_5m_pct: float | None = None
    return_1h_pct: float | None = None


async def fetch_pinned_market(handler, budget, clock, *, pool, mint, dex, protection=False, request_id=None):
    """Request only a pinned Solana pool and validate the exact base mint and DEX."""
    if (
        not is_valid_pool_address(mint) or not is_valid_pool_address(pool, mint=mint)
        or not isinstance(dex, str) or not 1 <= len(dex) <= 32
    ):
        raise CandidateQuoteRejected("INVALID_MARKET_REQUEST")
    observed_at = clock()
    if observed_at.utcoffset() is None:
        raise CandidateQuoteRejected("INVALID_MARKET_CLOCK")
    payload = await _request(
        handler, budget, clock, endpoint="pinned_market", protection=protection, pool=pool, params={},
        request_id=request_id,
    )
    invalid = "PINNED_MARKET_SCHEMA_OR_IDENTITY_INVALID" if request_id is not None else "PINNED_MARKET_UNAVAILABLE"
    pairs = payload.get("pairs") if isinstance(payload, dict) else None
    if not isinstance(pairs, list) or len(pairs) != 1 or not isinstance(pairs[0], dict):
        raise CandidateQuoteRejected(invalid)
    pair = pairs[0]
    base = pair.get("baseToken")
    quote = pair.get("quoteToken")
    liquidity = pair.get("liquidity")
    if (
        pair.get("chainId") != "solana" or pair.get("pairAddress") != pool
        or pair.get("dexId") != dex or not isinstance(base, dict) or base.get("address") != mint
        or not isinstance(quote, dict) or quote.get("address") != SOL_MINT
        or not isinstance(liquidity, dict)
    ):
        raise CandidateQuoteRejected(invalid)
    flow = _obj(_obj(pair.get("txns")).get("m5"))
    change = _obj(pair.get("priceChange"))
    def count(value):
        return value if type(value) is int and 0 <= value <= 10**9 else None

    def change_pct(value):
        return value if type(value) in (float, int) and -100 <= value <= 10**9 else None

    try:
        price = _market_decimal(pair.get("priceNative"), allow_zero=False)
        liquidity_usd = _market_decimal(liquidity.get("usd"), allow_zero=True)
    except CandidateQuoteRejected:
        raise CandidateQuoteRejected(invalid) from None

    return PinnedMarket(
        pool, mint, dex, observed_at, price, liquidity_usd,
        count(flow.get("buys")), count(flow.get("sells")),
        change_pct(change.get("m5")), change_pct(change.get("h1")),
    )


def candidate_observation(token, market, source):
    return {
        "mint": market.mint, "pool": market.pool, "dex": market.dex, "decimals": token.decimals,
        "metadata": {"symbol": token.symbol, "is_sus": token.is_sus},
        "price_native": float(market.price_native), "liquidity_usd": float(market.liquidity_usd),
        "buy_count": market.buys_5m, "sell_count": market.sells_5m,
        "return_5m_pct": market.return_5m_pct, "return_1h_pct": market.return_1h_pct,
        "candle_history": None, "social_narrative": None,
        "price_observed_at": market.observed_at.isoformat(), "observation_source": source,
    }


def _market_decimal(value, *, allow_zero):
    if type(value) in (str, int, float) and len(str(value)) <= 64:
        try:
            number = Decimal(str(value))
            if number.is_finite() and 0 <= number <= Decimal("1e18"):
                if float(number) > 0 or (allow_zero and number == 0):
                    return number
        except InvalidOperation:
            pass
    raise CandidateQuoteRejected("PINNED_MARKET_UNAVAILABLE")



def _obj(value):
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class DiscoveryPool:
    mint: str
    pool: str
    dex: str


async def fetch_gecko_discovery(handler, budget, clock, *, limit):
    if type(limit) is not int or not 1 <= limit <= 30:
        raise CandidateQuoteRejected("INVALID_DISCOVERY_LIMIT")
    payload = _obj(await _request(handler, budget, clock, endpoint="gecko", params={"include": "base_token"}))
    data, included = payload.get("data"), payload.get("included")
    if not isinstance(data, list) or not isinstance(included, list):
        raise CandidateQuoteRejected("GECKO_DISCOVERY_UNAVAILABLE")
    identities = {}
    for item in map(_obj, included):
        mint = _obj(item.get("attributes")).get("address")
        if item.get("type") == "token" and is_valid_pool_address(mint) and item.get("id") == f"solana_{mint}":
            if item["id"] in identities:
                raise CandidateQuoteRejected("GECKO_DISCOVERY_UNAVAILABLE")
            identities[item["id"]] = mint

    def relation(relationships, key):
        return _obj(_obj(relationships.get(key)).get("data")).get("id")

    pools = []
    for item in map(_obj, data[:limit]):
        pool = _obj(item.get("attributes")).get("address")
        relationships = _obj(item.get("relationships"))
        base = relation(relationships, "base_token")
        mint = identities.get(base) if isinstance(base, str) else None
        dex = relation(relationships, "dex")
        if (
            mint is not None and mint != SOL_MINT and is_valid_pool_address(pool, mint=mint)
            and (type(handler) is not FixtureContractTransport or item.get("type") == "pool")
            and item.get("id") == f"solana_{pool}"
            and relation(relationships, "quote_token") == f"solana_{SOL_MINT}"
            and isinstance(dex, str) and re.fullmatch(r"[a-z0-9_-]{1,32}", dex)
        ):
            pools.append(DiscoveryPool(mint, pool, dex))
    return tuple(pools)


async def fetch_rugcheck_safety(handler, budget, clock, *, mint):
    observed = clock()
    payload = _obj(await _request(handler, budget, clock, endpoint="rugcheck", params={}, mint=mint))
    # Echoed identity and severity keys are fixture assertions. They were not qualified by the probe.
    risks = payload.get("risks")
    if payload.get("mint") != mint or not isinstance(risks, list) or len(risks) > 100:
        raise CandidateQuoteRejected("RUGCHECK_UNAVAILABLE")
    severities = tuple(_obj(risk).get("level") for risk in risks)
    if any(value not in ("info", "warn", "danger", "critical") for value in severities):
        raise CandidateQuoteRejected("RUGCHECK_UNAVAILABLE")
    if payload.get("rugged") is True:
        severities += ("critical",)
    elif "rugged" in payload and payload["rugged"] is not False:
        raise CandidateQuoteRejected("RUGCHECK_UNAVAILABLE")
    return observed, severities


def shield_redirect_metadata(location):
    """Expose only safe absolute HTTPS redirect metadata for offline inspection."""
    if not isinstance(location, str) or len(location) > 2048 or any(
        ord(char) < 33 or ord(char) > 126 or char == chr(92) for char in location
    ):
        return None
    try:
        value = urlsplit(location)
        if value.scheme != "https" or value.username is not None or value.password is not None:
            return None
        host = value.hostname or ""
        if value.port not in (None, 443) or not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", host,
        ):
            return None
        # Retain only route-like paths. Exclude encoded and opaque identifier segments.
        if not re.fullmatch(r"/(?:[a-zA-Z][a-zA-Z0-9_-]{0,19}/)*[a-zA-Z][a-zA-Z0-9_-]{0,19}", value.path):
            return None
        return value.scheme, host, value.path
    except ValueError:
        return None


async def fetch_gemini_entry(handler, budget, clock, *, key, evidence):
    from adaptive_runner import ENTRY

    if not isinstance(key, str) or not re.fullmatch(r"entry_[a-f0-9]{32}", key):
        raise CandidateQuoteRejected("INVALID_DECISION_REQUEST")
    body = json.dumps({
        "model": "gemini-decision-1",
        "input": json.dumps(evidence, allow_nan=False),
        "questions": {key: {
            "type": "choice",
            "instructions": "Assess the supplied synthetic evidence. You cannot issue an order.",
            "criteria": dict(zip(ENTRY, (
                "Request deterministic entry checks.", "Monitor and reassess.",
                "Pass on this evidence.", "Required evidence is insufficient.",
            ), strict=True)),
        }},
    }, allow_nan=False).encode()
    payload = _obj(await _request(handler, budget, clock, endpoint="decision", params={}, body=body))
    answers = _obj(payload.get("answers"))
    answer = _obj(answers.get(key))
    probabilities = _obj(answer.get("probabilities"))
    confidence = answer.get("confidence")
    choice = answer.get("choice")

    def probability(value):
        return type(value) in (float, int) and 0 <= value <= 1

    if (
        set(answers) != {key} or set(answer) != {"type", "choice", "confidence", "probabilities"}
        or answer["type"] != "choice" or choice not in ENTRY or not probability(confidence)
        or set(probabilities) != set(ENTRY) or not all(map(probability, probabilities.values()))
        or not math.isclose(sum(probabilities.values()), 1.0, rel_tol=0, abs_tol=1e-6)
    ):
        raise CandidateQuoteRejected("GEMINI_DECISION_UNAVAILABLE")
    return choice


async def _request(handler, budget, clock, *, endpoint, params, protection=False, pool=None, mint=None, body=None, request_id=None):
    if type(handler) is FixtureContractTransport:
        if mint is not None:
            raise CandidateQuoteRejected("FIXTURE_ENDPOINT_OUT_OF_SCOPE")
        return await handler.request(
            budget, clock, endpoint, params=params, protection=protection, pool=pool,
            body=body, request_id=request_id,
        )
    if endpoint not in _ENDPOINTS:
        raise CandidateQuoteRejected("INVALID_PROVIDER_ENDPOINT")
    provider, url, keys = _ENDPOINTS[endpoint]
    if set(params) != keys or (protection and endpoint not in ("order", "pinned_market")):
        raise CandidateQuoteRejected("INVALID_PROVIDER_PARAMETERS")
    if endpoint == "pinned_market":
        if not is_valid_pool_address(pool):
            raise CandidateQuoteRejected("INVALID_MARKET_REQUEST")
        url += pool
    if endpoint == "rugcheck":
        if not is_valid_pool_address(mint):
            raise CandidateQuoteRejected("INVALID_SAFETY_REQUEST")
        url += mint + "/report/summary"
    method = "GET"
    if endpoint == "decision":
        if not isinstance(body, bytes) or not 1 <= len(body) <= 8192:
            raise CandidateQuoteRejected("INVALID_DECISION_REQUEST")
        method = "POST"
    elif body is not None:
        raise CandidateQuoteRejected("INVALID_PROVIDER_PARAMETERS")
    if type(handler) is not httpx.MockTransport:
        raise CandidateQuoteRejected("CANDIDATE_MOCK_TRANSPORT_REQUIRED")
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if request_id is not None:
        headers["X-Chibi-Fixture-Request-ID"] = str(request_id)
    budget.charge(provider, protection=protection)
    try:
        async with asyncio.timeout(3):
            async with httpx.AsyncClient(
                transport=handler, trust_env=False, follow_redirects=False,
            ) as client, client.stream(
                method, url, params=params or None, content=body,
                headers=headers or None,
            ) as response:
                if response.status_code == 429:
                    budget.backoff(provider, _retry_seconds(response.headers.get("Retry-After"), clock()))
                    raise CandidateQuoteRejected("CANDIDATE_RATE_LIMITED")
                if response.status_code != 200:
                    raise CandidateQuoteRejected("CANDIDATE_HTTP_UNAVAILABLE")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise CandidateQuoteRejected("CANDIDATE_RESPONSE_TOO_LARGE")
                    body.extend(chunk)
                return json.loads(body, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (TimeoutError, httpx.HTTPError, ValueError, RecursionError) as exc:
        if isinstance(exc, CandidateQuoteRejected):
            raise
        raise CandidateQuoteRejected("CANDIDATE_TRANSPORT_UNAVAILABLE") from None
