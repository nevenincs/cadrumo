"""The evidence list served one page at a time over real secure storage.

A profile's evidence records are stored one encrypted object each, so the
list reads only the page it serves: at most 50 records by default, newest
first, with a cursor naming where the next page starts. Following the
cursors serves every record exactly once even while another record is added
between pages; a cursor altered, or served by another profile, is refused;
and a page costs the same statements whatever the store holds.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy import Engine, event

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.purchase_invoice_evidence import (
    LedgerEvidenceAttachmentIngestor,
    LedgerEvidenceRepositoryAdapter,
)
from cadrumo.adapters.persistence.profile.store_upgrade import ProfileStoreNeedsUpgradeError
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.secure_object_namespaces import LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger.evidence import MediaKind, PurchaseInvoiceEvidence, PurchaseInvoiceEvidenceDocument
from cadrumo.application.ledger.evidence_ports import LedgerEvidencePorts
from cadrumo.application.ledger.evidence_read_operation import (
    LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID,
    LedgerEvidenceListExecutionResult,
    LedgerEvidenceListExecutor,
    LedgerEvidenceListProjection,
    LedgerEvidenceListRequest,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.page_contract import PageCursorRefusedError, encode_page_cursor
from cadrumo.core.document_shape import DocumentShape
from cadrumo.core.operations import OperationEffect, profile_operation_subject
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from .evidence_test_support import store_evidence
from .legacy_documents import store_legacy_document

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "51515151-5151-4151-8151-515151515151"
_PROFILE = UUID(_BUCKET)
_OTHER_PROFILE = UUID("52525252-5252-4252-8252-525252525252")
_AT = datetime(filing_year_envelope().horizon, 2, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=_BUCKET) as profile:
        yield profile.repository


def _record(number: int) -> PurchaseInvoiceEvidence:
    digest = f"{number:064x}"
    return PurchaseInvoiceEvidence(
        evidence_id=f"{number:016x}",
        bucket_id=_BUCKET,
        source_path=f"factura-{number}.pdf",
        source_sha256=digest,
        attachment_id=digest,
        media_kind=MediaKind.PDF,
        supplier="Proveedor Sintético SL",
        created_at=_AT + timedelta(minutes=number),
        updated_at=_AT + timedelta(minutes=number),
    )


def _store(objects: SecureObjectRepository, numbers: range) -> None:
    repository = LedgerEvidenceRepositoryAdapter(objects=objects)
    records = [_record(number) for number in numbers]
    for start in range(0, len(records), 500):
        store_evidence(repository, _BUCKET, *records[start : start + 500])


def _ports(objects: SecureObjectRepository):
    def ports(*, bucket_id: str) -> LedgerEvidencePorts:
        assert bucket_id == _BUCKET

        def probe(data: bytes | bytearray) -> DocumentShape:
            raise AssertionError(f"the list opened {len(data)} evidence bytes")

        return LedgerEvidencePorts(
            evidence_repository=LedgerEvidenceRepositoryAdapter(objects=objects),
            attachment_ingestor=LedgerEvidenceAttachmentIngestor(store=AttachmentStore(objects=objects)),
            bucket_event_repository=BucketEventHistoryRepository(objects=objects),
            document_shape_probe=probe,
        )

    return ports


def _context() -> tuple[OperationExecutorContext, list[BaseModel]]:
    operands: list[BaseModel] = []

    class Cancellation:
        @asynccontextmanager
        async def irreversible_section(self):
            yield

    class Events:
        async def phase(self, phase: str) -> None:
            assert phase == LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID

        async def effect(self, effect: OperationEffect) -> None:
            assert effect is OperationEffect.NONE

    class Operands:
        async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
            operands.append(operand)
            return "d" * 64

    context = SimpleNamespace(
        identity=SimpleNamespace(
            definition_id=LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID, subject_ref=profile_operation_subject(_BUCKET)
        ),
        cancellation=Cancellation(),
        events=Events(),
        operands=Operands(),
    )
    return cast(OperationExecutorContext, context), operands


async def _page(objects: SecureObjectRepository, request: LedgerEvidenceListRequest) -> LedgerEvidenceListProjection:
    context, operands = _context()
    await LedgerEvidenceListExecutor(_ports(objects)).execute(
        OperationRequest[LedgerEvidenceListRequest](
            definition_id=LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(_BUCKET),
            payload=request,
        ),
        context,
    )
    (operand,) = operands
    assert isinstance(operand, LedgerEvidenceListExecutionResult)
    return operand.result


@contextmanager
def _statements(engine: Engine) -> Generator[list[str]]:
    seen: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.mark.asyncio
async def test_the_default_page_serves_fifty_records_newest_first_and_the_total(
    objects: SecureObjectRepository,
) -> None:
    _store(objects, range(1, 121))

    page = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE))

    assert [row.evidence_id for row in page.items] == [f"{number:016x}" for number in range(120, 70, -1)]
    assert page.total == 120
    assert page.next_cursor is not None


@pytest.mark.asyncio
async def test_following_the_cursors_serves_every_record_once_while_one_is_added_between_pages(
    objects: SecureObjectRepository,
) -> None:
    _store(objects, range(1, 121))
    served: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, limit=40, cursor=cursor))
        served.extend(row.evidence_id for row in page.items)
        pages += 1
        if pages == 1:
            # A record added after the first page is newer than every page
            # still to come, so it is not served by them and nothing shifts.
            store_evidence(LedgerEvidenceRepositoryAdapter(objects=objects), _BUCKET, _record(500))
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    assert pages == 3
    assert served == [f"{number:016x}" for number in range(120, 0, -1)]
    fresh = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, limit=1))
    assert [row.evidence_id for row in fresh.items] == [f"{500:016x}"]
    assert fresh.total == 121


@pytest.mark.asyncio
async def test_an_empty_store_serves_an_empty_last_page(objects: SecureObjectRepository) -> None:
    page = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE))

    assert (page.items, page.next_cursor, page.total) == ((), None, 0)


@pytest.mark.asyncio
async def test_an_altered_cursor_is_refused(objects: SecureObjectRepository) -> None:
    _store(objects, range(1, 4))
    first = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, limit=1))
    assert first.next_cursor is not None
    key, digest = first.next_cursor.split(".")
    altered = f"{key}.{'0' if digest[0] != '0' else '1'}{digest[1:]}"

    with pytest.raises(PageCursorRefusedError):
        await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, cursor=altered))


@pytest.mark.asyncio
async def test_a_cursor_another_profile_or_list_served_is_refused(objects: SecureObjectRepository) -> None:
    _store(objects, range(1, 4))
    foreign = (
        encode_page_cursor((2,), operation=LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID, profile_id=_OTHER_PROFILE),
        encode_page_cursor((2,), operation="live.notifications.list", profile_id=_PROFILE),
    )

    for cursor in foreign:
        with pytest.raises(PageCursorRefusedError):
            await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, cursor=cursor))


@pytest.mark.asyncio
async def test_a_page_costs_the_same_statements_whatever_the_store_holds(objects: SecureObjectRepository) -> None:
    _store(objects, range(1, 3))
    with _statements(objects.engine) as few:
        small = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, limit=2))
    _store(objects, range(3, 20_001))
    with _statements(objects.engine) as many:
        large = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, limit=2))

    assert len(small.items) == len(large.items) == 2
    assert large.total == 20_000
    assert len(many) == len(few)


@pytest.mark.asyncio
async def test_a_narrowing_to_attachments_serves_their_records_by_key_newest_first(
    objects: SecureObjectRepository,
) -> None:
    _store(objects, range(1, 4))
    wanted = (_record(1).attachment_id, _record(3).attachment_id, f"{99_999:064x}")
    with _statements(objects.engine) as few:
        small = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, attachment_ids=wanted))
    _store(objects, range(4, 20_001))
    with _statements(objects.engine) as many:
        large = await _page(objects, LedgerEvidenceListRequest(profile_id=_PROFILE, attachment_ids=wanted))

    assert [item.evidence_id for item in small.items] == [_record(3).evidence_id, _record(1).evidence_id]
    assert large.items == small.items
    assert small.next_cursor is None and large.next_cursor is None
    assert large.total == 20_000
    assert len(many) == len(few)


def test_a_narrowing_to_attachments_takes_no_cursor_and_no_repeat() -> None:
    digest = _record(1).attachment_id
    with pytest.raises(ValidationError):
        LedgerEvidenceListRequest(profile_id=_PROFILE, attachment_ids=(digest,), cursor="a.b")
    with pytest.raises(ValidationError):
        LedgerEvidenceListRequest(profile_id=_PROFILE, attachment_ids=(digest, digest))
    with pytest.raises(ValidationError):
        LedgerEvidenceListRequest(profile_id=_PROFILE, attachment_ids=())


def test_a_store_written_as_one_document_is_refused_until_adopted_and_then_pages(
    objects: SecureObjectRepository,
) -> None:
    records = tuple(_record(number) for number in range(1, 4))
    store_legacy_document(
        objects,
        LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE,
        PurchaseInvoiceEvidenceDocument(bucket_id=_BUCKET, records=records),
        bucket_id=_BUCKET,
    )
    repository = LedgerEvidenceRepositoryAdapter(objects=objects)

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        repository.page(bucket_id=_BUCKET, before_row_id=None, limit=10)

    repository.adopt_stored_layout(bucket_id=_BUCKET)
    repository.adopt_stored_layout(bucket_id=_BUCKET)

    adopted = LedgerEvidenceRepositoryAdapter(objects=objects)
    assert adopted.load(bucket_id=_BUCKET) == records
    assert adopted.row_count(bucket_id=_BUCKET) == 3
    assert adopted.get(bucket_id=_BUCKET, evidence_id=records[1].evidence_id) == records[1]
    assert adopted.holding_source(bucket_id=_BUCKET, source_sha256=records[2].source_sha256) == (records[2],)
