"""Adding the same document again through the registered evidence-add executor.

The executor runs over the real encrypted evidence, attachment and event repositories;
only the supervisor's context (phases, effects, the operand store) is stood in for, and
it records what the executor hands it.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.inbound.einvoice.shape import probe_document_shape
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.purchase_invoice_evidence import (
    LedgerEvidenceAttachmentIngestor,
    LedgerEvidenceRepositoryAdapter,
)
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.evidence_add_operation import (
    LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
    LedgerEvidenceAddExecutionResult,
    LedgerEvidenceAddExecutor,
    LedgerEvidenceAddRequest,
    build_ledger_evidence_add_definition,
)
from cadrumo.application.ledger.evidence_errors import PurchaseInvoiceEvidenceInputError
from cadrumo.application.ledger.evidence_ports import LedgerEvidencePorts
from cadrumo.application.operations.error_detail import build_operation_error_detail
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.core.operations import OperationEffect, profile_operation_subject

from .evidence_test_support import BUCKET_ID, pdf_file, secure_objects
from .evidence_test_support import runtime_profile as runtime_profile
from .evidence_test_support import seeded_filer_profile as seeded_filer_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
__all__ = ["pdf_file", "runtime_profile", "secure_objects", "seeded_filer_profile"]

_PROFILE = UUID(BUCKET_ID)


class _Cancellation:
    @asynccontextmanager
    async def irreversible_section(self):
        yield


class _Events:
    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []

    async def phase(self, _phase: str) -> None:
        return None

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)


class _Operands:
    def __init__(self) -> None:
        self.results: list[LedgerEvidenceAddExecutionResult] = []

    async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
        assert isinstance(operand, LedgerEvidenceAddExecutionResult)
        self.results.append(operand)
        return "d" * 64


async def _add(
    monkeypatch: pytest.MonkeyPatch,
    objects: SecureObjectRepository,
    pdf: Path,
    **facts: str,
) -> LedgerEvidenceAddExecutionResult:
    monkeypatch.setattr("cadrumo.application.ledger.evidence_add_operation.require_active_bucket_id", lambda: BUCKET_ID)
    monkeypatch.setattr("cadrumo.application.ledger.evidence_port_identity.require_active_bucket_id", lambda: BUCKET_ID)

    def ports_factory(*, bucket_id: str) -> LedgerEvidencePorts:
        assert bucket_id == BUCKET_ID
        return LedgerEvidencePorts(
            evidence_repository=LedgerEvidenceRepositoryAdapter(objects=objects),
            attachment_ingestor=LedgerEvidenceAttachmentIngestor(store=AttachmentStore(objects=objects)),
            bucket_event_repository=BucketEventHistoryRepository(objects=objects),
            document_shape_probe=probe_document_shape,
        )

    operands = _Operands()
    context = SimpleNamespace(
        identity=SimpleNamespace(
            definition_id=LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(BUCKET_ID),
        ),
        cancellation=_Cancellation(),
        events=_Events(),
        operands=operands,
    )
    request = OperationRequest[LedgerEvidenceAddRequest](
        definition_id=LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(BUCKET_ID),
        payload=LedgerEvidenceAddRequest(
            profile_id=_PROFILE, source_path=pdf.name, source_directory=str(pdf.parent), **facts
        ),
    )
    await LedgerEvidenceAddExecutor(ports_factory).execute(request, cast(OperationExecutorContext, context))
    return operands.results[-1]


@pytest.mark.asyncio
async def test_the_same_document_stated_as_the_same_invoice_returns_the_evidence_already_held(
    monkeypatch: pytest.MonkeyPatch, secure_objects: SecureObjectRepository, pdf_file: Path
) -> None:
    first = await _add(monkeypatch, secure_objects, pdf_file, invoice_number="FAC-2026-001", taxable_base="2695.50")
    again = await _add(monkeypatch, secure_objects, pdf_file, invoice_number="fac-2026-001", taxable_base="2695.5")

    assert again.result.record.evidence_id == first.result.record.evidence_id
    assert first.result.bucket_event_ids != ()
    assert again.result.bucket_event_ids == ()
    held = LedgerEvidenceRepositoryAdapter(objects=secure_objects).load(bucket_id=BUCKET_ID)
    assert [row.evidence_id for row in held] == [first.result.record.evidence_id]


@pytest.mark.asyncio
async def test_the_same_document_stating_another_fact_for_the_invoice_is_refused_and_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, secure_objects: SecureObjectRepository, pdf_file: Path
) -> None:
    first = await _add(monkeypatch, secure_objects, pdf_file, invoice_number="FAC-2026-001", taxable_base="100")

    with pytest.raises(PurchaseInvoiceEvidenceInputError) as refused:
        await _add(monkeypatch, secure_objects, pdf_file, invoice_number="FAC-2026-001", taxable_base="200")

    held = LedgerEvidenceRepositoryAdapter(objects=secure_objects).load(bucket_id=BUCKET_ID)
    assert [row.evidence_id for row in held] == [first.result.record.evidence_id]
    detail = build_operation_error_detail(refused.value)
    assert detail is not None
    assert {entry.key: entry.value for entry in detail.context} == {"evidence_id": first.result.record.evidence_id}


def _no_ports(*, bucket_id: str) -> LedgerEvidencePorts:
    raise AssertionError(bucket_id)


def test_the_evidence_add_definition_serves_its_refusal_detail() -> None:
    assert build_ledger_evidence_add_definition(_no_ports).public_error_detail
    assert build_ledger_evidence_add_definition(_no_ports, streamed=True).public_error_detail


@pytest.mark.asyncio
async def test_the_same_document_added_with_no_invoice_number_is_kept_as_a_second_piece_of_evidence(
    monkeypatch: pytest.MonkeyPatch, secure_objects: SecureObjectRepository, pdf_file: Path
) -> None:
    """The add is additive until an invoice number says the two adds state one invoice."""
    first = await _add(monkeypatch, secure_objects, pdf_file, taxable_base="100")
    second = await _add(monkeypatch, secure_objects, pdf_file, taxable_base="100")

    assert second.result.record.evidence_id != first.result.record.evidence_id
