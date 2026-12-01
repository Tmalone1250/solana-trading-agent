"""Fixed synthetic provider requests over an injected mock transport."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
import json

import httpx

from adaptive_quote import MAX_ATOMIC, CandidateQuoteRejected
from config import SOL_MINT
from state import is_valid_pool_address


_MAX_RESPONSE_BYTES = 128 * 1024
_ENDPOINTS = {
    "order": ("jupiter", "https://jupiter.invalid/swap/v2/order", {"inputMint", "outputMint", "amount"}),
    "token_search": ("jupiter", "https://jupiter.invalid/tokens/v2/search", {"query"}),
    "token_trending": ("jupiter", "https://jupiter.invalid/tokens/v2/toptrending/5m", set()),
    "pinned_market": ("dexscreener", "https://dexscreener.invalid/latest/dex/pairs/solana/", set()),
}


def _retry_seconds(header, now):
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
    return await _get(
        handler, budget, clock, endpoint="order", protection=protection,
        params={"inputMint": input_mint, "outputMint": output_mint, "amount": str(amount)},
    )


@dataclass(frozen=True)
class TokenV2Evidence:
    mint: str
    is_sus: bool | None


async def fetch_token_v2_search(handler, budget, clock, *, mint):
    if not is_valid_pool_address(mint):
        raise CandidateQuoteRejected("INVALID_TOKEN_REQUEST")
    payload = await _get(handler, budget, clock, endpoint="token_search", params={"query": mint})
    rows = _token_rows(payload)
    if len(rows) != 1 or rows[0].mint != mint:
        raise CandidateQuoteRejected("TOKEN_V2_UNAVAILABLE")
    return rows[0]


async def fetch_token_v2_trending(handler, budget, clock):
    payload = await _get(handler, budget, clock, endpoint="token_trending", params={})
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
        rows[mint] = TokenV2Evidence(mint, audit.get("isSus"))
    return tuple(rows.values())


@dataclass(frozen=True)
class PinnedMarket:
    pool: str
    mint: str
    dex: str
    observed_at: datetime
    price_native: Decimal
    liquidity_usd: Decimal


async def fetch_pinned_market(handler, budget, clock, *, pool, mint, dex, protection=False):
    """Request only a pinned Solana pool and validate the exact base mint and DEX."""
    if (
        not is_valid_pool_address(mint) or not is_valid_pool_address(pool, mint=mint)
        or not isinstance(dex, str) or not 1 <= len(dex) <= 32
    ):
        raise CandidateQuoteRejected("INVALID_MARKET_REQUEST")
    observed_at = clock()
    if observed_at.utcoffset() is None:
        raise CandidateQuoteRejected("INVALID_MARKET_CLOCK")
    payload = await _get(
        handler, budget, clock, endpoint="pinned_market", protection=protection, pool=pool, params={},
    )
    pairs = payload.get("pairs") if isinstance(payload, dict) else None
    if not isinstance(pairs, list) or len(pairs) != 1 or not isinstance(pairs[0], dict):
        raise CandidateQuoteRejected("PINNED_MARKET_UNAVAILABLE")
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
        raise CandidateQuoteRejected("PINNED_MARKET_UNAVAILABLE")
    return PinnedMarket(
        pool, mint, dex, observed_at, _market_decimal(pair.get("priceNative"), allow_zero=False),
        _market_decimal(liquidity.get("usd"), allow_zero=True),
    )


def _market_decimal(value, *, allow_zero):
    if type(value) in (str, int, float) and len(str(value)) <= 64:
        try:
            number = Decimal(str(value))
            if number.is_finite() and 0 <= number <= Decimal("1e18") and (allow_zero or number > 0):
                return number
        except InvalidOperation:
            pass
    raise CandidateQuoteRejected("PINNED_MARKET_UNAVAILABLE")


async def _get(handler, budget, clock, *, endpoint, params, protection=False, pool=None):
    if endpoint not in _ENDPOINTS:
        raise CandidateQuoteRejected("INVALID_PROVIDER_ENDPOINT")
    provider, url, keys = _ENDPOINTS[endpoint]
    if set(params) != keys or (protection and endpoint not in ("order", "pinned_market")):
        raise CandidateQuoteRejected("INVALID_PROVIDER_PARAMETERS")
    if endpoint == "pinned_market":
        if not is_valid_pool_address(pool):
            raise CandidateQuoteRejected("INVALID_MARKET_REQUEST")
        url += pool
    if type(handler) is not httpx.MockTransport:
        raise CandidateQuoteRejected("CANDIDATE_MOCK_TRANSPORT_REQUIRED")
    budget.charge(provider, protection=protection)
    try:
        async with asyncio.timeout(3):
            async with httpx.AsyncClient(
                transport=handler, trust_env=False, follow_redirects=False,
            ) as client, client.stream("GET", url, params=params or None) as response:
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
