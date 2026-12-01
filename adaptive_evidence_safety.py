"""Runtime-owned admission for the offline evidence-paper fixture profile."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from adaptive_adverse_store import CLUSTER, SCHEMA, SafetyStoreRejected
from adaptive_budget import AttemptDenied, EVIDENCE_PROFILE
from adaptive_mint_evidence import ClockEvidence, MintEvidenceRejected, PairedMintEvidence, collect_mint_fixture, mint_provenance
from adaptive_quote import CandidateQuoteRejected
from adaptive_quote_transport import PinnedMarket, TokenV2Evidence, fetch_pinned_market, fetch_token_v2_search
from config import SOL_MINT
from state import is_valid_pool_address

_COVERAGE_GAPS = (
    "sellability", "manipulation", "holder_concentration", "liquidity_control",
    "behavioral_risk", "actual_chain_state_age", "upstream_market_age",
)


class EvidenceSafetyRejected(ValueError):
    def __init__(self, status, reason):
        self.status = status
        self.reason = reason
        super().__init__(f"{status}:{reason}")


@dataclass(frozen=True)
class EntrySafetyEvidence:
    session_id: UUID
    owner: UUID
    ticket: UUID
    market_request_id: UUID
    token_request_id: UUID
    token: TokenV2Evidence
    token_started: ClockEvidence
    market: PinnedMarket
    market_started: ClockEvidence
    mint: PairedMintEvidence
    slot_floor: int
    historical: str
    profile: str = EVIDENCE_PROFILE
    schema: str = SCHEMA

    def as_record(self):
        return {
            "status": "VALID_BOUNDED",
            "reason": "MANDATORY_FIXTURE_EVIDENCE_VALID",
            "profile": self.profile, "schema": self.schema,
            "provenance": mint_provenance(self.profile), "cluster": CLUSTER,
            "session_id": str(self.session_id), "owner": str(self.owner),
            "collection_id": str(self.ticket),
            "mint": self.token.mint, "decimals": self.token.decimals,
            "token_request_id": str(self.token_request_id),
            "token_request_started_at": self.token_started.utc.isoformat(),
            "token_request_started_monotonic": self.token_started.monotonic,
            "token_is_sus": self.token.is_sus,
            "token_supplemental_status": "UNKNOWN" if self.token.is_sus is None else "VALID_BOUNDED",
            "historical_supplemental_status": self.historical,
            "market_request_id": str(self.market_request_id),
            "market_observed_at": self.market.observed_at.isoformat(),
            "market_request_started_monotonic": self.market_started.monotonic,
            "market_price_native": str(self.market.price_native),
            "market_liquidity_usd": str(self.market.liquidity_usd),
            "pool": self.market.pool, "dex": self.market.dex, "market_quote_mint": SOL_MINT,
            "account_request_id": str(self.mint.account_id), "block_time_request_id": str(self.mint.block_time_id),
            "account_request_started_at": self.mint.account_started.utc.isoformat(),
            "account_request_started_monotonic": self.mint.account_started.monotonic,
            "paired_at": self.mint.paired_at.utc.isoformat(),
            "paired_monotonic": self.mint.paired_at.monotonic,
            "clock_synchronization": (
                "injected_offline_fixture" if self.profile == EVIDENCE_PROFILE else "linux_adjtimex"
            ),
            "rpc_origin": self.mint.origin, "context_slot": self.mint.slot,
            "context_slot_floor_requested": self.slot_floor,
            "estimated_block_time": self.mint.block_time.isoformat(),
            "uncovered_risks": _COVERAGE_GAPS,
        }


def _historical_fixture(value, mint, now):
    """Decode an explicitly injected historical archive entry with exact path and echo."""
    if value is None:
        return "UNKNOWN", None
    if type(value) is not dict or (
        value.keys() != {"cluster", "path", "mint", "observed_at", "evidence_id", "risks", "rugged"}
        or value["cluster"] != CLUSTER or value["mint"] != mint
        or value["path"] != f"/v1/tokens/{mint}/report/summary"
        or type(value["rugged"]) is not bool or type(value["risks"]) is not list
        or len(value["risks"]) > 100 or not all(type(item) is dict for item in value["risks"])
    ):
        return "UNKNOWN", None
    try:
        observed = datetime.fromisoformat(value["observed_at"])
        ref = UUID(value["evidence_id"])
        if observed.utcoffset() is None or observed > now or not ref.int:
            return "UNKNOWN", None
    except (TypeError, ValueError, AttributeError):
        return "UNKNOWN", None
    levels = [item.get("level") for item in value["risks"]]
    if any(level not in ("info", "warn", "danger") for level in levels):
        return "UNKNOWN", None
    if value["rugged"]:
        reason = "HISTORICAL_RUGGED"
    elif "danger" in levels:
        reason = "HISTORICAL_DANGER"
    elif "warn" in levels:
        reason = "HISTORICAL_WARN"
    else:
        return "VALID_BOUNDED", None
    return "VALID_BOUNDED", (reason, observed, ref)


class EvidenceSafety:
    """Collection and checks share the runtime's session lock and identity."""

    def __init__(self, runtime, store, owner, sample_clock, min_liquidity, historical_source):
        self._runtime = runtime
        self._store = store
        self._owner = owner
        self._sample_clock = sample_clock
        self._min_liquidity = min_liquidity
        self._historical_source = historical_source
        self._last_clock = None
        self._clock_failed = False

    def clock(self):
        runtime = self._runtime
        with runtime._db._lock:
            if self._clock_failed:
                raise MintEvidenceRejected("CLOCK_EVIDENCE_INVALIDATED")
            try:
                current = self._sample_clock()
                current.validate()
                if self._last_clock is not None:
                    current.elapsed_from(self._last_clock)
            except Exception as exc:
                self._invalidate_clock()
                if isinstance(exc, MintEvidenceRejected):
                    raise
                raise MintEvidenceRejected("CLOCK_UNVERIFIED") from None
            self._last_clock = current
            return current

    def _invalidate_clock(self):
        with self._runtime._db._lock:
            self._clock_failed = True
            self._runtime._approvals.clear()
            self._runtime._pending_assessments.clear()

    def entry_clock(self):
        try:
            return self.clock()
        except MintEvidenceRejected as exc:
            raise self._deny(exc) from None

    @staticmethod
    def _deny(error):
        if isinstance(error, SafetyStoreRejected):
            status = "UNAVAILABLE"
        elif str(error) in (
            "TOKEN_V2_IS_SUS", "ACTIVE_MINT_OR_FREEZE_AUTHORITY",
            "HISTORICAL_RUGGED", "HISTORICAL_DANGER",
        ):
            status = "UNSAFE"
        elif isinstance(error, AttemptDenied) or "UNAVAILABLE" in str(error) or "RATE_LIMITED" in str(error) or str(error) == "FIXTURE_TIMEOUT":
            status = "UNAVAILABLE"
        else:
            status = "UNKNOWN"
        return EvidenceSafetyRejected(status, str(error))

    async def collect(self, *, mint, pool, dex):
        runtime, store = self._runtime, self._store
        if not (
            mint != SOL_MINT and is_valid_pool_address(mint) and is_valid_pool_address(pool, mint=mint)
            and isinstance(dex, str) and 1 <= len(dex) <= 32
        ):
            raise EvidenceSafetyRejected("UNKNOWN", "INVALID_EVIDENCE_IDENTITY")
        if store is None:
            raise EvidenceSafetyRejected("UNAVAILABLE", "SAFETY_STORE_UNAVAILABLE")
        ticket, token_id, market_id = uuid4(), uuid4(), uuid4()
        limits = runtime._candidate_budget
        errors = (AttemptDenied, CandidateQuoteRejected, MintEvidenceRejected)
        with runtime._db._lock:
            try:
                token_started = self.clock()
                if reason := store.veto(mint):
                    raise EvidenceSafetyRejected("UNSAFE", reason)
                floor = store.begin(ticket)
                runtime._discard_owned_entry(mint)
            except (SafetyStoreRejected, MintEvidenceRejected) as exc:
                raise self._deny(exc) from None
        accepted_slot = None
        try:
            token = await fetch_token_v2_search(
                runtime._candidate_transport, limits, runtime._clock, mint=mint, request_id=token_id,
            )
            if type(token) is not TokenV2Evidence or token.mint != mint or type(token.decimals) is not int:
                raise MintEvidenceRejected("TOKEN_METADATA_INVALID")
            if token.is_sus is True:
                self._record(ticket, mint, "TOKEN_V2_IS_SUS", token_started.utc, token_id)
                raise MintEvidenceRejected("TOKEN_V2_IS_SUS")
            token_received = self.clock()
            historical = "UNKNOWN"
            if self._historical_source is not None:
                try:
                    archived = self._historical_source(mint)
                except OSError:
                    historical = "UNAVAILABLE"
                else:
                    historical, finding = _historical_fixture(archived, mint, token_received.utc)
                    if finding is not None:
                        self._record(ticket, mint, *finding)
                        if finding[0] != "HISTORICAL_WARN":
                            raise MintEvidenceRejected(finding[0])
            def record_authority(observed, evidence_id):
                self._record(ticket, mint, "ACTIVE_MINT_OR_FREEZE_AUTHORITY", observed, evidence_id)

            paired = await collect_mint_fixture(
                runtime._candidate_transport, limits, self.clock, mint=mint, decimals=token.decimals,
                slot_floor=floor, _record_authority=record_authority,
            )
            if type(paired) is not PairedMintEvidence:
                raise MintEvidenceRejected("MINT_RECEIPT_TYPE_INVALID")
            paired.assert_current(mint=mint, decimals=token.decimals, clock=self.clock(), profile=limits.profile)
            accepted_slot = paired.slot
            market_started = self.clock()
            market = await fetch_pinned_market(
                runtime._candidate_transport, limits, lambda: self.clock().utc,
                pool=pool, mint=mint, dex=dex, request_id=market_id,
            )
            if type(market) is not PinnedMarket or (market.mint, market.pool, market.dex) != (mint, pool, dex):
                raise MintEvidenceRejected("PINNED_MARKET_IDENTITY_INVALID")
            if market.liquidity_usd <= 0 or market.liquidity_usd < self._min_liquidity:
                raise MintEvidenceRejected("MARKET_LIQUIDITY_UNAVAILABLE")
        except errors as exc:
            if isinstance(exc, MintEvidenceRejected) and str(exc) == "CLOCK_DISCONTINUITY":
                self._invalidate_clock()
            self._finish(ticket, accepted_slot)
            raise self._deny(exc) from None
        except SafetyStoreRejected as exc:
            # No clear on a failed adverse write. Reopen sees the committed pending ticket.
            raise self._deny(exc) from None
        return EntrySafetyEvidence(
            limits.session_id, self._owner, ticket, market_id, token_id, token,
            token_started, market, market_started, paired, floor, historical, profile=limits.profile,
        )

    def _record(self, ticket, mint, reason, observed, evidence_id):
        with self._runtime._db._lock:
            self._store.record(ticket, mint, reason, observed, evidence_id)

    def _finish(self, ticket, slot):
        with self._runtime._db._lock:
            try:
                self._store.finish(ticket, slot)
            except SafetyStoreRejected as exc:
                raise self._deny(exc) from None

    def finish(self, evidence):
        self._finish(evidence.ticket, evidence.mint.slot)

    def check_current(self, evidence):
        """Validate the exact owned observation before assessment, approval and settlement."""
        try:
            if type(evidence) is not EntrySafetyEvidence or (
                evidence.profile != self._runtime._candidate_budget.profile or evidence.schema != SCHEMA
                or evidence.session_id != self._runtime._candidate_budget.session_id or evidence.owner != self._owner
                or type(evidence.token) is not TokenV2Evidence or type(evidence.market) is not PinnedMarket
                or evidence.token.mint != evidence.market.mint
                or evidence.token.is_sus not in (None, False)
                or evidence.market.liquidity_usd < self._min_liquidity
                or not all(type(ref) is UUID and ref.int for ref in (
                    evidence.ticket, evidence.token_request_id, evidence.market_request_id,
                ))
                or type(evidence.mint) is not PairedMintEvidence
                or len({
                    evidence.ticket, evidence.token_request_id, evidence.market_request_id,
                    evidence.mint.account_id, evidence.mint.block_time_id,
                }) != 5
                or not 0 <= evidence.slot_floor <= evidence.mint.slot
            ):
                raise MintEvidenceRejected("UNTRUSTED_EVIDENCE_APPROVAL")
            if reason := self._store.veto(evidence.token.mint):
                raise EvidenceSafetyRejected("UNSAFE", reason)
            if evidence.mint.slot != self._store.ready_floor():
                raise MintEvidenceRejected("EVIDENCE_CONTEXT_SUPERSEDED")
            now = self.clock()
            if (
                now.elapsed_from(evidence.token_started) > 15
                or now.elapsed_from(evidence.market_started) > 15
                or not 0 <= (now.utc - evidence.market.observed_at).total_seconds() <= 15
            ):
                raise MintEvidenceRejected("EVIDENCE_APPROVAL_OR_MARK_STALE")
            evidence.mint.assert_current(
                mint=evidence.token.mint, decimals=evidence.token.decimals, clock=now, profile=evidence.profile,
            )
            return now
        except (SafetyStoreRejected, MintEvidenceRejected) as exc:
            if isinstance(exc, MintEvidenceRejected) and str(exc) == "CLOCK_DISCONTINUITY":
                self._invalidate_clock()
            raise self._deny(exc) from None

    def check(self, evidence, approval, approved_clock, *, quote=None):
        now = self.check_current(evidence)
        try:
            if (
                type(approved_clock) is not ClockEvidence
                or evidence.token.decimals != approval.decimals
                or (evidence.market.mint, evidence.market.pool, evidence.market.dex)
                != (approval.mint, approval.pool, approval.dex)
                or float(evidence.market.price_native) != approval.price_native
                or evidence.market.observed_at != approval.price_observed_at
                or approval.approved_at != approved_clock.utc
            ):
                raise MintEvidenceRejected("UNTRUSTED_EVIDENCE_APPROVAL")
            if now.elapsed_from(approved_clock) > 15 or not 0 <= (now.utc - approval.approved_at).total_seconds() <= 15:
                raise MintEvidenceRejected("EVIDENCE_APPROVAL_OR_MARK_STALE")
            if quote is not None:
                now.elapsed_from(ClockEvidence(quote.observed_at, quote.started_at, True))
            return now
        except MintEvidenceRejected as exc:
            if str(exc) == "CLOCK_DISCONTINUITY":
                self._invalidate_clock()
            raise self._deny(exc) from None
