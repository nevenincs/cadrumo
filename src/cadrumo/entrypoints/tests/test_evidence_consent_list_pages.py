"""The consent history served one page of one half at a time over real secure storage.

Each consent-ledger entry and each extraction draft is its own encrypted
object, so a page of off-host dispatches, or of the readings an off-host read
made, reads a bounded run of rows newest stored first and names each document
by keyed reads of that run alone. Another profile's dispatch and an entry that
transmitted nothing are skipped; an on-host reading is left alone while one
whose reader cannot be established is surfaced; following the cursors serves
every row once while another is added between pages; a cursor altered, served
by another profile or served for the other half is refused; and a page costs
the same statements whatever the stores hold.
"""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel
from sqlalchemy import Engine, event

from ...adapters.persistence.llm.consent_ledger import EvidenceConsentLedger
from ...adapters.persistence.profile.extraction_drafts import ExtractionDraftRepository
from ...adapters.persistence.profile.purchase_invoice_evidence import LedgerEvidenceRepositoryAdapter
from ...adapters.persistence.profile.tests.evidence_test_support import store_evidence
from ...adapters.persistence.profile.tests.legacy_documents import store_legacy_document
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...adapters.persistence.storage.secure_object_namespaces import (
    LEDGER_EXTRACTION_DRAFT_NAMESPACE,
    LLM_EVIDENCE_CONSENT_LEDGER_NAMESPACE,
)
from ...adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ...application.ledger.consent_history_part import ConsentHistoryPart
from ...application.ledger.evidence import MediaKind, PurchaseInvoiceEvidence
from ...application.ledger.evidence_followup_contracts import (
    LEDGER_EVIDENCE_CONSENT_LIST_OPERATION_DEFINITION_ID,
    CloudDerivedArtefactProjection,
    ConsentedDispatchProjection,
    EvidenceReferenceKind,
    LedgerEvidenceConsentListExecutionResult,
    LedgerEvidenceConsentListProjection,
    LedgerEvidenceConsentListRequest,
)
from ...application.ledger.evidence_followup_operation import LedgerEvidenceConsentListExecutor
from ...application.ledger.extraction_draft_store import ExtractionDraftDocument, StoredExtractionDraft
from ...application.ledger.invoice_draft_records import InvoiceDraft
from ...application.operations.models import OperationRequest
from ...application.operations.owner import OperationExecutorContext
from ...application.operations.page_contract import PageCursorRefusedError, encode_page_cursor
from ...core.hashing import canonical_json_bytes
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.provenance_stamp import LOCAL_TRANSPORT_LABEL
from ...core.secure_object_write import SecureObjectWrite
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.evidence_consent.record import (
    EvidenceConsentLedgerEntry,
    EvidenceConsentRecordKind,
    evidence_consent_ledger_entry_object_key,
)
from ..evidence_followup_operation_composition import build_ledger_evidence_followup_operation_ports

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET = "57575757-5757-4757-8757-575757575757"
_PROFILE = UUID(_BUCKET)
_OTHER_BUCKET = "58585858-5858-4858-8858-585858585858"
_AT = datetime(filing_year_envelope().horizon, 4, 1, 9, 0, tzinfo=UTC)
_CLOUD_STAMP = "llm:openai-text-extract:gpt-4.1:rates-fixture"
_LOCAL_STAMP = "llm:local-text-extract:qwen2.5:3b:rates-fixture"
_DISPATCHES = ConsentHistoryPart.DISPATCHES
_ARTEFACTS = ConsentHistoryPart.ARTEFACTS


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


@contextmanager
def _profile(tmp_path: Path, *, operation: PinnedAuthorityOperation) -> Generator[TestRuntimeProfile]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        TransactionCatalogueRepository(bucket_id=_BUCKET).adopt_stored_layout(operation=operation)
        yield profile


@pytest.fixture
def profile(tmp_path: Path, operation: PinnedAuthorityOperation) -> Generator[TestRuntimeProfile]:
    with _profile(tmp_path / "profile", operation=operation) as resolved:
        yield resolved


def _digest(number: int) -> str:
    return f"{number:064x}"


def _reference(number: int) -> str:
    return f"{number:016x}"


def _entry(
    number: int,
    *,
    bucket_id: str = _BUCKET,
    kind: EvidenceConsentRecordKind = EvidenceConsentRecordKind.DISPATCH,
) -> EvidenceConsentLedgerEntry:
    return EvidenceConsentLedgerEntry(
        entry_id=f"{number:032x}",
        profile_bucket_id=bucket_id,
        evidence_content_address=_digest(number),
        provider="openai",
        model="gpt-4.1",
        surface="app.ledger.evidence.extract",
        recorded_at=_AT + timedelta(minutes=number),
        record_kind=kind,
        revoked_grant_id=_digest(number) if kind is EvidenceConsentRecordKind.REVOCATION else None,
    )


def _store_entries(profile: TestRuntimeProfile, entries: list[EvidenceConsentLedgerEntry]) -> None:
    """Store ledger entries as the ledger writes them, one object each, in batches."""
    definition = LLM_EVIDENCE_CONSENT_LEDGER_NAMESPACE
    for start in range(0, len(entries), 500):
        profile.repository.apply_batch(
            tuple(
                SecureObjectWrite(
                    namespace=definition.namespace,
                    object_key=evidence_consent_ledger_entry_object_key(entry),
                    classification=definition.sensitivity,
                    schema_version=definition.schema_version,
                    written_at=entry.recorded_at,
                    payload=canonical_json_bytes({"entry": entry.model_dump(mode="json")}),
                )
                for entry in entries[start : start + 500]
            )
        )


def _dispatches(profile: TestRuntimeProfile, numbers: range) -> None:
    _store_entries(profile, [_entry(number) for number in numbers])


def _draft(
    number: int, *, extractor: str = _CLOUD_STAMP, transports: tuple[str, ...] = ("openai",)
) -> StoredExtractionDraft:
    return StoredExtractionDraft(
        evidence_reference=_reference(number),
        draft=InvoiceDraft(),
        extractor=extractor,
        drafted_at=_AT + timedelta(minutes=number),
        read_transports=transports,
    )


def _drafts(profile: TestRuntimeProfile) -> ExtractionDraftRepository:
    return ExtractionDraftRepository(bucket_id=_BUCKET, settings=profile.settings)


def _seed_drafts(profile: TestRuntimeProfile, drafts: tuple[StoredExtractionDraft, ...]) -> None:
    """Store the drafts as an earlier one-document store, then let admission turn it into rows."""
    store_legacy_document(
        profile.repository,
        LEDGER_EXTRACTION_DRAFT_NAMESPACE,
        ExtractionDraftDocument(bucket_id=_BUCKET, drafts=drafts),
        bucket_id=_BUCKET,
    )
    _drafts(profile).adopt_stored_layout()


def _evidence(number: int) -> PurchaseInvoiceEvidence:
    return PurchaseInvoiceEvidence(
        evidence_id=_reference(number),
        bucket_id=_BUCKET,
        source_path=f"facturas/enviada-{number}.pdf",
        source_sha256=_digest(number),
        attachment_id=_digest(number),
        media_kind=MediaKind.PDF,
        supplier="Proveedor Sintético SL",
        created_at=_AT + timedelta(minutes=number),
        updated_at=_AT + timedelta(minutes=number),
    )


def _context(operation: PinnedAuthorityOperation) -> tuple[OperationExecutorContext, list[BaseModel]]:
    operands: list[BaseModel] = []

    class Events:
        async def phase(self, phase: str) -> None:
            assert phase == LEDGER_EVIDENCE_CONSENT_LIST_OPERATION_DEFINITION_ID

        async def effect(self, effect: OperationEffect) -> None:
            assert effect is OperationEffect.NONE

    class Operands:
        async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
            operands.append(operand)
            return "c" * 64

    context = SimpleNamespace(
        identity=SimpleNamespace(
            definition_id=LEDGER_EVIDENCE_CONSENT_LIST_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(_BUCKET),
        ),
        events=Events(),
        operands=Operands(),
        authority_operation=operation,
    )
    return cast(OperationExecutorContext, context), operands


async def _page(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation, request: LedgerEvidenceConsentListRequest
) -> LedgerEvidenceConsentListProjection:
    context, operands = _context(operation)
    executor = LedgerEvidenceConsentListExecutor(
        build_ledger_evidence_followup_operation_ports(settings=profile.settings)
    )
    await executor.execute(
        OperationRequest[LedgerEvidenceConsentListRequest](
            definition_id=LEDGER_EVIDENCE_CONSENT_LIST_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(_BUCKET),
            payload=request,
        ),
        context,
    )
    (operand,) = operands
    assert isinstance(operand, LedgerEvidenceConsentListExecutionResult)
    return operand.result


def _request(part: ConsentHistoryPart, **changes: object) -> LedgerEvidenceConsentListRequest:
    return LedgerEvidenceConsentListRequest.model_validate({"profile_id": _PROFILE, "part": part, **changes})


def _dispatch_rows(page: LedgerEvidenceConsentListProjection) -> list[ConsentedDispatchProjection]:
    rows = [row for row in page.items if isinstance(row, ConsentedDispatchProjection)]
    assert len(rows) == len(page.items)
    return rows


def _artefact_rows(page: LedgerEvidenceConsentListProjection) -> list[CloudDerivedArtefactProjection]:
    rows = [row for row in page.items if isinstance(row, CloudDerivedArtefactProjection)]
    assert len(rows) == len(page.items)
    return rows


@contextmanager
def _statements() -> Generator[list[str]]:
    seen: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", record)


@pytest.mark.asyncio
async def test_the_default_page_serves_fifty_dispatches_newest_first_naming_each_document(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _dispatches(profile, range(1, 121))
    store_evidence(LedgerEvidenceRepositoryAdapter(objects=profile.repository), _BUCKET, _evidence(120))

    page = await _page(profile, operation, _request(_DISPATCHES))

    rows = _dispatch_rows(page)
    assert [row.evidence_content_address for row in rows] == [_digest(number) for number in range(120, 70, -1)]
    assert [(row.reference_kind, row.source_file_name) for row in rows[:2]] == [
        (EvidenceReferenceKind.ATTACHMENT, "enviada-120.pdf"),
        (EvidenceReferenceKind.ATTACHMENT, None),
    ]
    assert (rows[0].provider, rows[0].model, rows[0].surface) == ("openai", "gpt-4.1", "app.ledger.evidence.extract")
    assert page.next_cursor is not None
    assert page.transmitted_bytes_are_unrecallable is True


@pytest.mark.asyncio
async def test_only_this_profiles_dispatches_are_served_and_entries_that_sent_nothing_are_skipped(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _store_entries(
        profile,
        [
            _entry(1),
            _entry(2, bucket_id=_OTHER_BUCKET),
            _entry(3, kind=EvidenceConsentRecordKind.REVOCATION),
            _entry(4),
        ],
    )

    page = await _page(profile, operation, _request(_DISPATCHES))

    assert [row.evidence_content_address for row in _dispatch_rows(page)] == [_digest(4), _digest(1)]
    assert page.next_cursor is None


@pytest.mark.asyncio
async def test_a_history_of_only_another_profiles_dispatches_is_an_empty_page_that_still_states_the_caveat(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _store_entries(profile, [_entry(1, bucket_id=_OTHER_BUCKET)])

    page = await _page(profile, operation, _request(_DISPATCHES))

    assert (page.items, page.next_cursor) == ((), None)
    assert page.transmitted_bytes_are_unrecallable is True


@pytest.mark.asyncio
async def test_the_artefacts_are_the_readings_an_off_host_read_made_or_whose_reader_is_unknown(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _seed_drafts(
        profile,
        (
            _draft(1),
            _draft(2, extractor=_LOCAL_STAMP, transports=(LOCAL_TRANSPORT_LABEL,)),
            _draft(3, transports=()),
            _draft(4, transports=(LOCAL_TRANSPORT_LABEL, "openai")),
        ),
    )
    store_evidence(LedgerEvidenceRepositoryAdapter(objects=profile.repository), _BUCKET, _evidence(1))

    page = await _page(profile, operation, _request(_ARTEFACTS))

    rows = _artefact_rows(page)
    assert [(row.evidence_reference, row.transport) for row in rows] == [
        (_reference(4), "openai"),
        (_reference(3), None),
        (_reference(1), "openai"),
    ]
    assert rows[2].provenance_stamp == _CLOUD_STAMP
    assert (rows[2].reference_kind, rows[2].source_file_name) == (EvidenceReferenceKind.EVIDENCE, "enviada-1.pdf")
    assert (rows[0].reference_kind, rows[0].source_file_name) == (EvidenceReferenceKind.ATTACHMENT, None)
    assert page.next_cursor is None


@pytest.mark.asyncio
async def test_following_the_cursors_serves_every_dispatch_once_while_one_is_recorded_between_pages(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _dispatches(profile, range(1, 101))
    served: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = await _page(profile, operation, _request(_DISPATCHES, limit=30, cursor=cursor))
        served.extend(row.evidence_content_address for row in _dispatch_rows(page))
        pages += 1
        if pages == 1:
            # The production append: stored after every row still to come, so no later page serves it.
            EvidenceConsentLedger().append(
                evidence_content_address=_digest(500),
                provider="openai",
                model="gpt-4.1",
                surface="app.ledger.evidence.extract",
            )
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    assert served == [_digest(number) for number in range(100, 0, -1)]
    fresh = await _page(profile, operation, _request(_DISPATCHES, limit=1))
    assert [row.evidence_content_address for row in _dispatch_rows(fresh)] == [_digest(500)]


@pytest.mark.asyncio
async def test_an_altered_cursor_and_one_served_for_the_other_half_or_profile_are_refused(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _dispatches(profile, range(1, 4))
    _seed_drafts(profile, tuple(_draft(number) for number in range(1, 4)))
    first = await _page(profile, operation, _request(_DISPATCHES, limit=1))
    assert first.next_cursor is not None
    key, digest = first.next_cursor.split(".")
    refused = (
        (_DISPATCHES, f"{key}.{'0' if digest[0] != '0' else '1'}{digest[1:]}"),
        (_ARTEFACTS, first.next_cursor),
        (
            _DISPATCHES,
            encode_page_cursor(
                (2,),
                operation=f"{LEDGER_EVIDENCE_CONSENT_LIST_OPERATION_DEFINITION_ID}#dispatches",
                profile_id=UUID(_OTHER_BUCKET),
            ),
        ),
    )

    for part, cursor in refused:
        with pytest.raises(PageCursorRefusedError):
            await _page(profile, operation, _request(part, cursor=cursor))


@pytest.mark.asyncio
@pytest.mark.parametrize("part", [_DISPATCHES, _ARTEFACTS])
async def test_a_page_costs_the_same_statements_whatever_the_history_holds(
    tmp_path: Path, operation: PinnedAuthorityOperation, part: ConsentHistoryPart
) -> None:
    measured: list[tuple[int, int]] = []
    for name, rows in (("few", 2), ("many", 20_000)):
        with _profile(tmp_path / name, operation=operation) as profile:
            if part is _DISPATCHES:
                _dispatches(profile, range(1, rows + 1))
            else:
                _seed_drafts(profile, tuple(_draft(number) for number in range(1, rows + 1)))
            with _statements() as seen:
                page = await _page(profile, operation, _request(part, limit=2))
            measured.append((len(page.items), len(seen)))

    (few_rows, few_statements), (many_rows, many_statements) = measured
    assert few_rows == many_rows == 2
    assert many_statements == few_statements
