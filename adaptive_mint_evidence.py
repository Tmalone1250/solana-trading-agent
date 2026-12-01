"""Offline-only paired Solana mint evidence for the distinct paper design."""

from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from math import isfinite
import struct
from uuid import UUID, uuid4

import httpx

from adaptive_budget import ACTUAL_PROFILE, EVIDENCE_BUDGETS, EVIDENCE_PROFILE
from adaptive_contract_transport import (
    RPC_ORIGIN as ORIGIN, FixtureTransportRejected, is_fixed_contract, retry_seconds as _retry_seconds,
)
from state import is_valid_pool_address

LEGACY_SPL = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
MAX_BYTES = 2_000_000


def mint_provenance(profile):
    return "actual_market_paper" if profile == ACTUAL_PROFILE else "offline_real_contract_fixture"


class MintEvidenceRejected(ValueError):
    """Sanitized evidence rejection."""


@dataclass(frozen=True)
class ClockEvidence:
    utc: datetime
    monotonic: float
    synchronized: bool

    def validate(self):
        if (
            self.synchronized is not True or type(self.utc) is not datetime
            or self.utc.utcoffset() != timedelta(0) or type(self.monotonic) not in (int, float)
            or not isfinite(self.monotonic)
        ):
            raise MintEvidenceRejected("CLOCK_UNVERIFIED")

    def elapsed_from(self, prior):
        self.validate()
        prior.validate()
        mono = self.monotonic - prior.monotonic
        utc = (self.utc - prior.utc).total_seconds()
        if mono < 0 or utc < 0 or abs(mono - utc) > 0.25:
            raise MintEvidenceRejected("CLOCK_DISCONTINUITY")
        return mono


@dataclass(frozen=True)
class PairedMintEvidence:
    mint: str
    decimals: int
    supply_atoms: int
    slot: int
    block_time: datetime
    account_id: UUID
    block_time_id: UUID
    account_started: ClockEvidence
    paired_at: ClockEvidence
    profile: str = EVIDENCE_PROFILE
    origin: str = ORIGIN
    cluster: str = "solana-mainnet"
    provenance: str = "offline_real_contract_fixture"

    def assert_current(self, *, mint, decimals, clock, profile=EVIDENCE_PROFILE):
        """Check the bound evidence again at each caller's decision boundary."""
        if (
            self.mint != mint or self.decimals != decimals or type(decimals) is not int
            or self.profile != profile or self.origin != ORIGIN
            or self.cluster != "solana-mainnet" or self.provenance != mint_provenance(profile)
            or type(self.account_id) is not UUID or type(self.block_time_id) is not UUID
            or self.account_id == self.block_time_id
            or type(self.slot) is not int or not 0 < self.slot < 2**64
            or type(self.supply_atoms) is not int or not 0 <= self.supply_atoms < 2**64
            or type(self.block_time) is not datetime or self.block_time.utcoffset() is None
            or type(self.account_started) is not ClockEvidence
            or type(self.paired_at) is not ClockEvidence or type(clock) is not ClockEvidence
        ):
            raise MintEvidenceRejected("MINT_EVIDENCE_IDENTITY_MISMATCH")
        self.paired_at.elapsed_from(self.account_started)
        clock.elapsed_from(self.paired_at)
        if clock.elapsed_from(self.account_started) > 60:
            raise MintEvidenceRejected("ACCOUNT_EVIDENCE_STALE")
        if not 0 <= (clock.utc - self.block_time).total_seconds() <= 45:
            raise MintEvidenceRejected("ESTIMATED_SLOT_TIME_INVALID")


def _unique(pairs):
    parsed = dict(pairs)
    if len(parsed) != len(pairs):
        raise MintEvidenceRejected("DUPLICATE_KEY")
    return parsed


def _invalid_constant(_):
    raise MintEvidenceRejected("NONSTANDARD_CONSTANT")


async def _rpc(transport, budget, method, params, request_id, *, account_request_id=None):
    if is_fixed_contract(transport):
        body = json.dumps({"jsonrpc": "2.0", "id": str(request_id), "method": method, "params": params}).encode()
        try:
            data = await transport.request(
                budget, budget._utc, "rpc", params={}, body=body, request_id=request_id,
                account_request_id=account_request_id,
            )
        except FixtureTransportRejected as exc:
            raise MintEvidenceRejected(str(exc)) from None
    else:
        data = await _legacy_mock_rpc(transport, budget, method, params, request_id)
    if (
        not isinstance(data, dict) or data.get("jsonrpc") != "2.0" or data.get("id") != str(request_id)
        or "error" in data or "result" not in data
    ):
        raise MintEvidenceRejected("RPC_ENVELOPE_INVALID")
    return data["result"]


async def _legacy_mock_rpc(transport, budget, method, params, request_id):
    if type(transport) is not httpx.MockTransport or budget.profile != EVIDENCE_PROFILE:
        raise MintEvidenceRejected("OFFLINE_EVIDENCE_CAPABILITY_REQUIRED")
    budget.charge("rpc")
    try:
        async with asyncio.timeout(3):
            async with httpx.AsyncClient(
                transport=transport, trust_env=False, follow_redirects=False,
            ) as client, client.stream("POST", ORIGIN, json={
                "jsonrpc": "2.0", "id": str(request_id), "method": method, "params": params,
            }) as response:
                if response.status_code == 429:
                    budget.backoff("rpc", _retry_seconds(response.headers.get("Retry-After"), budget._utc()))
                    raise MintEvidenceRejected("PROVIDER_RATE_LIMITED")
                if response.status_code != 200:
                    raise MintEvidenceRejected("RPC_HTTP_UNAVAILABLE")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_BYTES:
                        raise MintEvidenceRejected("BODY_LIMIT")
                    body.extend(chunk)
                data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_constant)
    except UnicodeDecodeError:
        raise MintEvidenceRejected("ENCODING_INVALID") from None
    except (json.JSONDecodeError, RecursionError):
        raise MintEvidenceRejected("JSON_SYNTAX") from None
    except (TimeoutError, httpx.HTTPError):
        raise MintEvidenceRejected("RPC_TRANSPORT_UNAVAILABLE") from None
    return data


def _mint_layout(result, floor, expected_decimals, *, observe_authorities):
    try:
        slot, value = result["context"]["slot"], result["value"]
        if type(slot) is not int or not max(1, floor) <= slot < 2**64:
            raise MintEvidenceRejected("INVALID_CONTEXT_SLOT")
        if value["owner"] != LEGACY_SPL or value["executable"] is not False:
            raise MintEvidenceRejected("UNSUPPORTED_TOKEN_PROGRAM_OR_ACCOUNT")
        encoding = value["data"]
        if not isinstance(encoding, list) or len(encoding) != 2 or encoding[1] != "base64" or type(encoding[0]) is not str:
            raise MintEvidenceRejected("INVALID_MINT_ENCODING")
        raw = base64.b64decode(encoding[0], validate=True)
        if (
            len(raw) != 82 or base64.b64encode(raw).decode() != encoding[0]
            or ("space" in value and (type(value["space"]) is not int or value["space"] != 82))
        ):
            raise MintEvidenceRejected("INVALID_MINT_LAYOUT")
        mint_auth, supply, decimals, initialized, freeze_auth = struct.unpack("<I32xQBBI32x", raw)
    except (KeyError, TypeError, binascii.Error, struct.error):
        raise MintEvidenceRejected("INVALID_MINT_LAYOUT") from None
    if mint_auth not in (0, 1) or freeze_auth not in (0, 1) or initialized != 1:
        raise MintEvidenceRejected("INVALID_MINT_LAYOUT")
    if (mint_auth or freeze_auth) and not observe_authorities:
        raise MintEvidenceRejected("ACTIVE_MINT_OR_FREEZE_AUTHORITY")
    if decimals != expected_decimals:
        raise MintEvidenceRejected("MINT_DECIMALS_MISMATCH")
    return slot, supply, bool(mint_auth), bool(freeze_auth)


async def collect_mint_fixture(transport, budget, clock, *, mint, decimals, slot_floor=0, _record_authority=None):
    """Evaluate only explicitly injected mock payloads. Real network is unreachable."""
    if (
        not (type(transport) is httpx.MockTransport and budget.profile == EVIDENCE_PROFILE)
        and not (is_fixed_contract(transport) and budget.profile in EVIDENCE_BUDGETS)
    ):
        raise MintEvidenceRejected("OFFLINE_EVIDENCE_CAPABILITY_REQUIRED")
    if (
        not is_valid_pool_address(mint) or type(decimals) is not int or not 0 <= decimals <= 255
        or type(slot_floor) is not int or not 0 <= slot_floor < 2**64
    ):
        raise MintEvidenceRejected("INVALID_MINT_REQUEST")
    account_id, block_id = uuid4(), uuid4()
    started = clock()
    started.validate()
    params = {"encoding": "base64", "commitment": "finalized"}
    if slot_floor:
        params["minContextSlot"] = slot_floor
    account = await _rpc(transport, budget, "getAccountInfo", [mint, params], account_id)
    slot, supply, mint_auth, freeze_auth = _mint_layout(
        account, slot_floor, decimals, observe_authorities=_record_authority is not None,
    )
    if mint_auth or freeze_auth:
        _record_authority(started.utc, account_id)
        raise MintEvidenceRejected("ACTIVE_MINT_OR_FREEZE_AUTHORITY")
    if clock().elapsed_from(started) > 60:
        raise MintEvidenceRejected("ACCOUNT_EVIDENCE_STALE")
    block_time = await _rpc(
        transport, budget, "getBlockTime", [slot], block_id, account_request_id=account_id,
    )
    if type(block_time) is not int:
        raise MintEvidenceRejected("ESTIMATED_SLOT_TIME_INVALID")
    try:
        block_time = datetime.fromtimestamp(block_time, timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise MintEvidenceRejected("ESTIMATED_SLOT_TIME_INVALID") from None
    paired = clock()
    evidence = PairedMintEvidence(
        mint, decimals, supply, slot, block_time, account_id, block_id, started, paired,
        profile=budget.profile, provenance=mint_provenance(budget.profile),
    )
    evidence.assert_current(mint=mint, decimals=decimals, clock=paired, profile=budget.profile)
    return evidence
