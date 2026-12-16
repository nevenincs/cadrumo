"""The evidence review queue served one page at a time over real secure storage.

Each pending extraction draft is its own encrypted object, so the queue reads
a bounded run of drafts, newest first, and learns what it needs about them by
keyed reads of that run alone: which are already confirmed, held by a ledger
movement or kept by an invoice, and what each reference names. Following the
cursors serves every waiting draft exactly once even while another is added
between pages; a cursor altered, or served by another profile, is refused; a
page costs the same statements whatever the store holds; and a narrowing that
matches nothing still ends, a bounded run per page.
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

from ...adapters.persistence.profile.confirmation_records import ConfirmationRecordRepository
from ...adapters.persistence.profile.extraction_drafts import ExtractionDraftRepository
from ...adapters.persistence.profile.purchase_invoice_evidence import LedgerEvidenceRepositoryAdapter
from ...adapters.persistence.profile.store_upgrade import ProfileStoreNeedsUpgradeError
from ...adapters.persistence.profile.tests.evidence_test_support import store_evidence
from ...adapters.persistence.profile.tests.legacy_documents import store_legacy_document
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...adapters.persistence.storage.secure_object_namespaces import (
    LEDGER_CONFIRMATION_RECORD_NAMESPACE,
    LEDGER_EXTRACTION_DRAFT_NAMESPACE,
)
from ...adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ...application.ledger.confirmation_record import ConfirmationRecordDocument
from ...application.ledger.evidence import MediaKind, PurchaseInvoiceEvidence
from ...application.ledger.evidence_followup_contracts import (
    LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID,
    EvidenceReferenceKind,
    LedgerEvidenceReviewListExecutionResult,
    LedgerEvidenceReviewListProjection,
    LedgerEvidenceReviewListRequest,
)
from ...application.ledger.evidence_followup_operation import LedgerEvidenceReviewListExecutor
from ...application.ledger.extraction_draft_store import ExtractionDraftDocument, StoredExtractionDraft
from ...application.ledger.invoice_draft_records import InvoiceDraft
from ...application.ledger.preconditions import LedgerPreconditionCondition
from ...application.ledger.tests.confirmation_record_support import populated_confirmation_record
from ...application.operations.models import OperationRequest
from ...application.operations.owner import OperationExecutorContext
from ...application.operations.page_contract import PAGE_LIMIT_MAX, PageCursorRefusedError, encode_page_cursor
from ...core.confirmation_gate import ReviewAdvisoryKind
from ...core.operations import OperationEffect, profile_operation_subject
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..evidence_followup_operation_composition import build_ledger_evidence_followup_operation_ports

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET = "53535353-5353-4353-8353-535353535353"
_PROFILE = UUID(_BUCKET)
_OTHER_PROFILE = UUID("54545454-5454-4454-8454-545454545454")
_AT = datetime(filing_year_envelope().horizon, 3, 1, 9, 0, tzinfo=UTC)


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


def _reference(number: int) -> str:
    return f"{number:016x}"


def _draft(number: int) -> StoredExtractionDraft:
    return StoredExtractionDraft(
        evidence_reference=_reference(number),
        draft=InvoiceDraft(),
        extractor="structured-invoice-fixture",
        drafted_at=_AT + timedelta(minutes=number),
    )


def _evidence(number: int) -> PurchaseInvoiceEvidence:
    digest = f"{number:064x}"
    return PurchaseInvoiceEvidence(
        evidence_id=_reference(number),
        bucket_id=_BUCKET,
        source_path=f"facturas/factura-{number}.pdf",
        source_sha256=digest,
        attachment_id=digest,
        media_kind=MediaKind.PDF,
        supplier="Proveedor Sintético SL",
        created_at=_AT + timedelta(minutes=number),
        updated_at=_AT + timedelta(minutes=number),
    )


def _drafts(profile: TestRuntimeProfile) -> ExtractionDraftRepository:
    return ExtractionDraftRepository(bucket_id=_BUCKET, settings=profile.settings)


def _seed(profile: TestRuntimeProfile, numbers: range) -> None:
    """Store the drafts as an earlier one-document store, then let admission turn it into rows."""
    store_legacy_document(
        profile.repository,
        LEDGER_EXTRACTION_DRAFT_NAMESPACE,
        ExtractionDraftDocument(bucket_id=_BUCKET, drafts=tuple(_draft(number) for number in numbers)),
        bucket_id=_BUCKET,
    )
    _drafts(profile).adopt_stored_layout()


def _confirm(profile: TestRuntimeProfile, number: int) -> None:
    ConfirmationRecordRepository(bucket_id=_BUCKET, settings=profile.settings).insert(
        populated_confirmation_record().model_copy(
            update={
                "confirmation_id": f"{number + 0x1000:016x}",
                "bucket_id": _BUCKET,
                "evidence_reference": _reference(number),
                "evidence_sha256": None,
            }
        )
    )


def _context(operation: PinnedAuthorityOperation) -> tuple[OperationExecutorContext, list[BaseModel]]:
    operands: list[BaseModel] = []

    class Events:
        async def phase(self, phase: str) -> None:
            assert phase == LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID

        async def effect(self, effect: OperationEffect) -> None:
            assert effect is OperationEffect.NONE

    class Operands:
        async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
            operands.append(operand)
            return "d" * 64

    context = SimpleNamespace(
        identity=SimpleNamespace(
            definition_id=LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(_BUCKET),
        ),
        events=Events(),
        operands=Operands(),
        authority_operation=operation,
    )
    return cast(OperationExecutorContext, context), operands


async def _page(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation, request: LedgerEvidenceReviewListRequest
) -> LedgerEvidenceReviewListProjection:
    context, operands = _context(operation)
    executor = LedgerEvidenceReviewListExecutor(
        build_ledger_evidence_followup_operation_ports(settings=profile.settings)
    )
    await executor.execute(
        OperationRequest[LedgerEvidenceReviewListRequest](
            definition_id=LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(_BUCKET),
            payload=request,
        ),
        context,
    )
    (operand,) = operands
    assert isinstance(operand, LedgerEvidenceReviewListExecutionResult)
    return operand.result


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
async def test_the_default_page_serves_fifty_drafts_newest_first_naming_each_document(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _seed(profile, range(1, 121))
    store_evidence(
        LedgerEvidenceRepositoryAdapter(objects=profile.repository),
        _BUCKET,
        *(_evidence(number) for number in range(2, 121, 2)),
    )

    page = await _page(profile, operation, LedgerEvidenceReviewListRequest(profile_id=_PROFILE))

    assert [row.evidence_reference for row in page.items] == [_reference(number) for number in range(120, 70, -1)]
    assert [(row.reference_kind, row.source_file_name) for row in page.items[:2]] == [
        (EvidenceReferenceKind.EVIDENCE, "factura-120.pdf"),
        (EvidenceReferenceKind.ATTACHMENT, None),
    ]
    assert page.next_cursor is not None
    # The bare profile states no fiscal-address postcode, so the page says every confirm needs it.
    assert page.confirm_precondition is not None
    assert page.confirm_precondition.condition is LedgerPreconditionCondition.FILER_POSTCODE_VALID


@pytest.mark.asyncio
async def test_following_the_cursors_serves_every_waiting_draft_once_while_one_is_added_between_pages(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _seed(profile, range(1, 121))
    _confirm(profile, 100)
    served: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = await _page(
            profile, operation, LedgerEvidenceReviewListRequest(profile_id=_PROFILE, limit=40, cursor=cursor)
        )
        served.extend(row.evidence_reference for row in page.items)
        pages += 1
        if pages == 1:
            # A draft written after the first page is newer than every page
            # still to come, so none of them serves it and nothing shifts.
            _drafts(profile).put(_draft(500))
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    assert served == [_reference(number) for number in range(120, 0, -1) if number != 100]
    assert len(set(served)) == len(served)
    fresh = await _page(profile, operation, LedgerEvidenceReviewListRequest(profile_id=_PROFILE, limit=1))
    assert [row.evidence_reference for row in fresh.items] == [_reference(500)]


@pytest.mark.asyncio
async def test_a_narrowing_that_matches_nothing_reads_a_bounded_run_per_page_and_ends(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _seed(profile, range(1, 601))
    request = LedgerEvidenceReviewListRequest(profile_id=_PROFILE, advisory=ReviewAdvisoryKind.PARTY_ATTRIBUTION)

    first = await _page(profile, operation, request)
    assert first.items == ()
    assert first.next_cursor is not None
    second = await _page(profile, operation, request.model_copy(update={"cursor": first.next_cursor}))

    assert (second.items, second.next_cursor) == ((), None)
    assert PAGE_LIMIT_MAX < 600


@pytest.mark.asyncio
async def test_an_empty_queue_serves_an_empty_last_page(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    page = await _page(profile, operation, LedgerEvidenceReviewListRequest(profile_id=_PROFILE))

    assert (page.items, page.next_cursor) == ((), None)


@pytest.mark.asyncio
async def test_an_altered_cursor_is_refused(profile: TestRuntimeProfile, operation: PinnedAuthorityOperation) -> None:
    _seed(profile, range(1, 4))
    first = await _page(profile, operation, LedgerEvidenceReviewListRequest(profile_id=_PROFILE, limit=1))
    assert first.next_cursor is not None
    key, digest = first.next_cursor.split(".")
    altered = f"{key}.{'0' if digest[0] != '0' else '1'}{digest[1:]}"

    with pytest.raises(PageCursorRefusedError):
        await _page(profile, operation, LedgerEvidenceReviewListRequest(profile_id=_PROFILE, cursor=altered))


@pytest.mark.asyncio
async def test_a_cursor_another_profile_or_list_served_is_refused(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _seed(profile, range(1, 4))
    foreign = (
        encode_page_cursor(
            (2,), operation=LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID, profile_id=_OTHER_PROFILE
        ),
        encode_page_cursor((2,), operation="ledger.evidence.list", profile_id=_PROFILE),
    )

    for cursor in foreign:
        with pytest.raises(PageCursorRefusedError):
            await _page(profile, operation, LedgerEvidenceReviewListRequest(profile_id=_PROFILE, cursor=cursor))


@pytest.mark.asyncio
async def test_a_page_costs_the_same_statements_whatever_the_store_holds(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    measured: list[tuple[int, int]] = []
    for name, drafts in (("few", 2), ("many", 20_000)):
        with _profile(tmp_path / name, operation=operation) as profile:
            _seed(profile, range(1, drafts + 1))
            with _statements() as seen:
                page = await _page(profile, operation, LedgerEvidenceReviewListRequest(profile_id=_PROFILE, limit=2))
            measured.append((len(page.items), len(seen)))

    (few_rows, few_statements), (many_rows, many_statements) = measured
    assert few_rows == many_rows == 2
    assert many_statements == few_statements


def test_a_draft_store_written_as_one_document_is_refused_until_adopted(profile: TestRuntimeProfile) -> None:
    drafts = tuple(_draft(number) for number in range(1, 4))
    store_legacy_document(
        profile.repository,
        LEDGER_EXTRACTION_DRAFT_NAMESPACE,
        ExtractionDraftDocument(bucket_id=_BUCKET, drafts=drafts),
        bucket_id=_BUCKET,
    )

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        _drafts(profile).page(before_row_id=None, limit=10)

    _drafts(profile).adopt_stored_layout()
    _drafts(profile).adopt_stored_layout()

    adopted = _drafts(profile)
    assert adopted.load_all() == drafts
    assert adopted.row_count() == 3
    assert adopted.get(_reference(2)) == drafts[1]
    assert dict(adopted.get_many((_reference(1), _reference(9)))) == {_reference(1): drafts[0]}
    corrected = drafts[1].model_copy(update={"extractor": "operator-correction"})
    adopted.put(corrected)
    assert adopted.get(_reference(2)) == corrected
    assert adopted.row_count() == 3


def test_a_confirmation_store_written_as_one_document_is_refused_until_adopted(profile: TestRuntimeProfile) -> None:
    record = populated_confirmation_record().model_copy(update={"bucket_id": _BUCKET})
    store_legacy_document(
        profile.repository,
        LEDGER_CONFIRMATION_RECORD_NAMESPACE,
        ConfirmationRecordDocument(bucket_id=_BUCKET, records=(record,)),
        bucket_id=_BUCKET,
    )
    repository = ConfirmationRecordRepository(bucket_id=_BUCKET, settings=profile.settings)

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        repository.get(record.confirmation_id)

    repository.adopt_stored_layout()

    adopted = ConfirmationRecordRepository(bucket_id=_BUCKET, settings=profile.settings)
    assert adopted.get(record.confirmation_id) == record
    assert adopted.for_invoice(record.invoice_id) == (record,)
    assert adopted.confirmed_references((record.evidence_reference, "unconfirmed")) == frozenset(
        {record.evidence_reference}
    )
    assert adopted.insert(record.model_copy(update={"confirmed_by": "another-attempt"})) == record
    assert adopted.for_invoice(record.invoice_id) == (record,)


@pytest.mark.asyncio
async def test_one_document_is_looked_up_by_key_and_leaves_the_queue_when_confirmed(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation
) -> None:
    _seed(profile, range(1, 6))

    def one(number: int) -> LedgerEvidenceReviewListRequest:
        return LedgerEvidenceReviewListRequest(profile_id=_PROFILE, evidence_reference=_reference(number))

    waiting = await _page(profile, operation, one(3))
    assert [row.evidence_reference for row in waiting.items] == [_reference(3)]
    assert waiting.next_cursor is None
    assert waiting.filters == (f"evidence_reference={_reference(3)}",)
    assert (await _page(profile, operation, one(9))).items == ()

    _confirm(profile, 3)

    assert (await _page(profile, operation, one(3))).items == ()
    assert [row.evidence_reference for row in (await _page(profile, operation, one(4))).items] == [_reference(4)]
