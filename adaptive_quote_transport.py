"""Injected, network-free transport for offline Jupiter candidate receipts."""

import asyncio
from email.utils import parsedate_to_datetime
import json

import httpx

from adaptive_quote import MAX_ATOMIC, CandidateQuoteRejected
from state import is_valid_pool_address


_MAX_RESPONSE_BYTES = 128 * 1024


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


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise CandidateQuoteRejected("DUPLICATE_QUOTE_FIELD")
    return result


async def fetch_candidate_quote(handler, budget, clock, *, input_mint, output_mint, amount):
    """Only this synthetic GET is exposed. There is no default network transport."""
    if not isinstance(handler, httpx.MockTransport):
        raise CandidateQuoteRejected("CANDIDATE_MOCK_TRANSPORT_REQUIRED")
    if (
        not is_valid_pool_address(input_mint) or not is_valid_pool_address(output_mint, mint=input_mint)
        or type(amount) is not int or not 1 <= amount <= MAX_ATOMIC
    ):
        raise CandidateQuoteRejected("INVALID_CANDIDATE_REQUEST")
    budget.charge("jupiter")
    try:
        async with asyncio.timeout(3):
            async with httpx.AsyncClient(
                transport=handler, trust_env=False, follow_redirects=False,
            ) as client, client.stream(
                "GET", "https://jupiter.invalid/swap/v2/order",
                params={"inputMint": input_mint, "outputMint": output_mint, "amount": str(amount)},
            ) as response:
                if response.status_code == 429:
                    budget.backoff("jupiter", _retry_seconds(response.headers.get("Retry-After"), clock()))
                    raise CandidateQuoteRejected("CANDIDATE_RATE_LIMITED")
                if response.status_code != 200:
                    raise CandidateQuoteRejected("CANDIDATE_HTTP_UNAVAILABLE")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise CandidateQuoteRejected("CANDIDATE_RESPONSE_TOO_LARGE")
                    body.extend(chunk)
                return json.loads(body, object_pairs_hook=_unique_object)
    except (TimeoutError, httpx.HTTPError, ValueError) as exc:
        if isinstance(exc, CandidateQuoteRejected):
            raise
        raise CandidateQuoteRejected("CANDIDATE_TRANSPORT_UNAVAILABLE") from None
