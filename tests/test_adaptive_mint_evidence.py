import base64
from datetime import datetime, timedelta, timezone
import json
import struct

import duckdb
import httpx
import pytest

from adaptive_budget import AttemptDenied, CandidateBudget, EVIDENCE_PROFILE
from adaptive_mint_evidence import ClockEvidence, LEGACY_SPL, MintEvidenceRejected, collect_mint_fixture

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"


def budget(db, *, resume=False, profile=EVIDENCE_PROFILE):
    return CandidateBudget(lambda: 0, wall_clock=lambda: NOW, connection=db, profile=profile, resume=resume)


@pytest.mark.asyncio
@pytest.mark.parametrize(("variant", "rejection"), [
    ("valid", None),
    ("authority", "ACTIVE_MINT_OR_FREEZE_AUTHORITY"),
    ("unsupported", "UNSUPPORTED_TOKEN_PROGRAM_OR_ACCOUNT"),
    ("decimals", "MINT_DECIMALS_MISMATCH"),
    ("regression", "INVALID_CONTEXT_SLOT"),
    ("id", "RPC_ENVELOPE_INVALID"),
    ("old", "ESTIMATED_SLOT_TIME_INVALID"),
    ("future", "ESTIMATED_SLOT_TIME_INVALID"),
    ("null", "ESTIMATED_SLOT_TIME_INVALID"),
    ("duplicate", "DUPLICATE_KEY"),
    ("redirect", "RPC_HTTP_UNAVAILABLE"),
    ("limited", "PROVIDER_RATE_LIMITED"),
])
async def test_mint_pair_exact_transport_and_evidence(variant, rejection):
    calls = []
    clock = lambda: ClockEvidence(NOW, 0, True)

    async def handler(request):
        assert str(request.url) == "https://api.mainnet.solana.com/"
        assert request.method == "POST" and "authorization" not in request.headers
        payload = json.loads(request.content)
        calls.append(payload["id"])
        if payload["method"] == "getAccountInfo":
            assert payload["params"] == [MINT, {
                "encoding": "base64", "commitment": "finalized", "minContextSlot": 100,
            }]
            if variant == "redirect":
                return httpx.Response(307, headers={"location": "https://other.invalid"})
            if variant == "limited":
                return httpx.Response(429, headers={"retry-after": "30"})
            if variant == "duplicate":
                return httpx.Response(200, content=b'{"result":1,"result":2}')
            data = struct.pack("<I32xQBBI32x", int(variant == "authority"), 101, 6 if variant == "decimals" else 5, 1, 0)
            result = {"context": {"slot": 99 if variant == "regression" else 101}, "value": {
                "owner": MINT if variant == "unsupported" else LEGACY_SPL, "executable": False,
                "data": [base64.b64encode(data).decode(), "base64"], "space": 82,
            }}
        else:
            assert payload["method"] == "getBlockTime" and payload["params"] == [101]
            result = None if variant == "null" else int(NOW.timestamp()) + {"old": -46, "future": 1}.get(variant, -1)
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": "wrong" if variant == "id" else payload["id"], "result": result,
        })

    with duckdb.connect() as db:
        limits = budget(db)
        transport = httpx.MockTransport(handler)
        if rejection:
            with pytest.raises(MintEvidenceRejected, match=rejection):
                await collect_mint_fixture(transport, limits, clock, mint=MINT, decimals=5, slot_floor=100)
        else:
            receipt = await collect_mint_fixture(transport, limits, clock, mint=MINT, decimals=5, slot_floor=100)
            assert receipt.slot == 101 and receipt.provenance == "offline_real_contract_fixture"
            with pytest.raises(MintEvidenceRejected, match="IDENTITY_MISMATCH"):
                receipt.assert_current(mint=LEGACY_SPL, decimals=5, clock=clock())
            with pytest.raises(MintEvidenceRejected, match="ESTIMATED_SLOT_TIME_INVALID"):
                receipt.assert_current(mint=MINT, decimals=5, clock=ClockEvidence(NOW + timedelta(seconds=45), 45, True))
            with pytest.raises(MintEvidenceRejected, match="CLOCK_DISCONTINUITY"):
                receipt.assert_current(mint=MINT, decimals=5, clock=ClockEvidence(NOW, 2, True))
        assert len(calls) == (2 if variant in ("valid", "old", "future", "null") else 1)
        assert len(calls) == len(set(calls))
        assert db.execute("SELECT count(*) FROM adaptive_candidate_budget_events WHERE protection IS NOT NULL").fetchone() == (len(calls),)


def test_evidence_budget_profile_replay_and_reserved_capacity(tmp_path):
    path = str(tmp_path / "journal.duckdb")
    with duckdb.connect(path) as db:
        limits = budget(db)
        for provider in ("jupiter",)*4 + ("dexscreener",)*2 + ("gecko", "gemini", "rpc"):
            limits.charge(provider)
        with pytest.raises(AttemptDenied, match="ORDINARY_ROLLING_LIMIT"):
            limits.charge("rpc")
        limits.charge("jupiter", protection=True)
    with duckdb.connect(path) as db:
        resumed = budget(db, resume=True)
        with pytest.raises(AttemptDenied, match="ORDINARY_ROLLING_LIMIT"):
            resumed.charge("rpc")
        resumed.charge("dexscreener", protection=True)
        with pytest.raises(AttemptDenied, match="INVALID_CANDIDATE_JOURNAL_HEAD"):
            CandidateBudget(lambda: 0, wall_clock=lambda: NOW, connection=db, resume=True)


@pytest.mark.asyncio
async def test_real_transport_and_unverified_clock_never_dispatch():
    with duckdb.connect() as db:
        limits = budget(db)
        with pytest.raises(MintEvidenceRejected, match="OFFLINE_EVIDENCE_CAPABILITY_REQUIRED"):
            await collect_mint_fixture(None, limits, None, mint=MINT, decimals=5)
        with pytest.raises(MintEvidenceRejected, match="CLOCK_UNVERIFIED"):
            await collect_mint_fixture(httpx.MockTransport(lambda _: pytest.fail()), limits,
                                       lambda: ClockEvidence(NOW, 0, False), mint=MINT, decimals=5)
        assert db.execute("SELECT count(*) FROM adaptive_candidate_budget_events").fetchone() == (0,)
