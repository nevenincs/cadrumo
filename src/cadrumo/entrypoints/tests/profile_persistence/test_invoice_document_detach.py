"""Removing a document from a catalogue invoice: the link goes, the document stays, and a refusal writes nothing."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from ....adapters.persistence.profile.catalogue_creation import (
    build_catalogue_creation_ports,
    build_catalogue_document_association,
)
from ....adapters.persistence.profile.catalogue_reads import InvoiceCatalogueReadAdapter
from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.storage.attachment import AttachmentStore
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.invoices.catalogue_creation import build_catalogue_invoice, create_catalogue_invoice
from ....application.invoices.catalogue_read_operation import (
    INVOICE_VIEW_OPERATION_DEFINITION_ID,
    InvoiceCatalogueReadExecutor,
    InvoiceListRequest,
    InvoiceViewRequest,
    InvoiceViewResult,
    InvoiceViewSuccess,
)
from ....application.invoices.catalogue_read_projection import InvoiceDocumentSnapshot
from ....application.invoices.catalogue_selection import InvoiceLookupRefusalReason, InvoiceLookupRefusedError
from ....application.invoices.document_attach_operation import (
    INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
    InvoiceDocumentAttachExecutionResult,
    InvoiceDocumentAttachExecutor,
    InvoiceDocumentAttachPorts,
    InvoiceDocumentAttachRequest,
)
from ....application.invoices.document_detach_operation import (
    INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,
    InvoiceDocumentDetachExecutionResult,
    InvoiceDocumentDetachExecutor,
    InvoiceDocumentDetachPorts,
    InvoiceDocumentDetachRefusalReason,
    InvoiceDocumentDetachRefusedError,
    InvoiceDocumentDetachRequest,
)
from ....application.invoices.inspection_read_ports import InvoiceInspectionReadPorts
from ....application.operations.models import OperationRequest
from ....application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import InvoiceKind
from ....tests.pdf_fixtures import text_pdf_bytes
from ...adapter_composition_work_ports import build_ledger_evidence_ports

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "d37ac400-0000-4000-8000-0000000000d3"
_PDF = text_pdf_bytes(("synthetic factura F2026-0042",))
_ABSENT_DIGEST = "e" * 64


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _seed_invoice(invoice_number: str, *, operation: PinnedAuthorityOperation) -> str:
    catalogue_ports = build_catalogue_creation_ports(bucket_id=_BUCKET, operation=operation)
    invoice = build_catalogue_invoice(
        bucket_id=_BUCKET,
        kind=InvoiceKind.RECEIVED,
        counterparty_name="Proveedor Ejemplo SL",
        counterparty_tax_id="B00015016",
        counterparty_country="ES",
        invoice_number=invoice_number,
        issued_at=date(_HORIZON, 2, 15),
        taxable_base=Decimal("200.00"),
        iva_rate=Decimal("21"),
        currency="EUR",
        rate_provider=catalogue_ports.rate_provider,
        operation=operation,
    )
    return create_catalogue_invoice(invoice=invoice, ports=catalogue_ports).invoice.invoice_id


def _attach(
    objects: SecureObjectRepository, tmp_path: Path, *, invoice_id: str, operation: PinnedAuthorityOperation
) -> str:
    (tmp_path / "factura.pdf").write_bytes(_PDF)
    operands = RecordingOperands("operand")
    ports = InvoiceDocumentAttachPorts(
        evidence=build_ledger_evidence_ports(bucket_id=_BUCKET),
        invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects),
        attachment_store=AttachmentStore(objects=objects),
        associate=build_catalogue_document_association(bucket_id=_BUCKET, operation=operation),
    )
    request = OperationRequest[InvoiceDocumentAttachRequest](
        definition_id=INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=InvoiceDocumentAttachRequest(
            profile_id=UUID(_BUCKET), invoice_id=invoice_id, source_path="factura.pdf", source_directory=str(tmp_path)
        ),
    )
    context = executor_context(
        INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=RecordingEvents(),
        operands=operands,
    )
    asyncio.run(InvoiceDocumentAttachExecutor(lambda **_bucket: ports).execute(request, context))
    (stored,) = operands.stored
    assert isinstance(stored, InvoiceDocumentAttachExecutionResult)
    return stored.result.attachment_id


def _detach(
    objects: SecureObjectRepository,
    *,
    invoice_id: str,
    attachment_id: str,
    operation: PinnedAuthorityOperation,
) -> tuple[RecordingEvents, RecordingOperands]:
    events, operands = RecordingEvents(), RecordingOperands("operand")
    ports = InvoiceDocumentDetachPorts(
        invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects),
        attachment_store=AttachmentStore(objects=objects),
        dissociate=build_catalogue_document_association(bucket_id=_BUCKET, operation=operation).dissociate,
    )
    request = OperationRequest[InvoiceDocumentDetachRequest](
        definition_id=INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=InvoiceDocumentDetachRequest(
            profile_id=UUID(_BUCKET), invoice_id=invoice_id, attachment_id=attachment_id
        ),
    )
    context = executor_context(
        INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=events,
        operands=operands,
    )
    asyncio.run(InvoiceDocumentDetachExecutor(lambda **_bucket: ports).execute(request, context))
    return events, operands


def _listed_documents(
    objects: SecureObjectRepository, invoice_id: str, operation: PinnedAuthorityOperation
) -> tuple[InvoiceDocumentSnapshot, ...]:
    def ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> InvoiceInspectionReadPorts:
        del operation
        return InvoiceInspectionReadPorts(
            bucket_id=bucket_id,
            invoices=InvoiceCatalogueReadAdapter(
                repository=InvoiceCatalogueRepository(bucket_id=bucket_id, objects=objects)
            ),
            documents=AttachmentStore(objects=objects),
        )

    operands = RecordingOperands("0" * 64)
    request = OperationRequest[InvoiceListRequest | InvoiceViewRequest](
        definition_id=INVOICE_VIEW_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=InvoiceViewRequest(profile_id=UUID(_BUCKET), invoice_id=invoice_id),
    )
    context = executor_context(
        INVOICE_VIEW_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=RecordingEvents(),
        operands=operands,
    )
    asyncio.run(InvoiceCatalogueReadExecutor(ports, INVOICE_VIEW_OPERATION_DEFINITION_ID).execute(request, context))
    (stored,) = operands.stored
    assert isinstance(stored, InvoiceViewResult)
    assert isinstance(stored.outcome, InvoiceViewSuccess)
    return stored.outcome.invoice.documents


def test_a_detached_document_leaves_the_invoice_and_stays_in_custody(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    invoice_id = _seed_invoice("F2026-0042", operation=operation)
    attachment_id = _attach(objects, tmp_path, invoice_id=invoice_id, operation=operation)
    assert [document.attachment_id for document in _listed_documents(objects, invoice_id, operation)] == [attachment_id]

    events, operands = _detach(objects, invoice_id=invoice_id, attachment_id=attachment_id, operation=operation)

    (stored,) = operands.stored
    assert isinstance(stored, InvoiceDocumentDetachExecutionResult)
    assert (stored.result.invoice_id, stored.result.attachment_id) == (invoice_id, attachment_id)
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert _listed_documents(objects, invoice_id, operation) == ()
    store = AttachmentStore(objects=objects)
    assert store.load_manifest(attachment_id).linked_invoice_ids == ()
    assert store.read_bytes(attachment_id) == _PDF


def test_a_document_detached_from_one_invoice_keeps_its_other_invoices(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    first = _seed_invoice("F2026-0042", operation=operation)
    second = _seed_invoice("F2026-0043", operation=operation)
    attachment_id = _attach(objects, tmp_path, invoice_id=first, operation=operation)
    assert _attach(objects, tmp_path, invoice_id=second, operation=operation) == attachment_id

    _detach(objects, invoice_id=first, attachment_id=attachment_id, operation=operation)

    assert AttachmentStore(objects=objects).load_manifest(attachment_id).linked_invoice_ids == (second,)
    assert _listed_documents(objects, first, operation) == ()
    assert [document.attachment_id for document in _listed_documents(objects, second, operation)] == [attachment_id]


def test_a_document_that_is_not_attached_to_the_invoice_is_refused_by_name_and_writes_nothing(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    attached_to = _seed_invoice("F2026-0042", operation=operation)
    other = _seed_invoice("F2026-0043", operation=operation)
    attachment_id = _attach(objects, tmp_path, invoice_id=attached_to, operation=operation)
    events = RecordingEvents()

    with pytest.raises(InvoiceDocumentDetachRefusedError) as refused:
        events, _ = _detach(objects, invoice_id=other, attachment_id=attachment_id, operation=operation)

    assert refused.value.reason is InvoiceDocumentDetachRefusalReason.NOT_ATTACHED
    assert (refused.value.invoice_id, refused.value.attachment_id) == (other, attachment_id)
    assert refused.value.translated_message == "application.invoices.document_detach.errors.document_not_attached"
    assert events.effects == []
    assert AttachmentStore(objects=objects).load_manifest(attachment_id).linked_invoice_ids == (attached_to,)


def test_detaching_twice_refuses_the_second_request(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    invoice_id = _seed_invoice("F2026-0042", operation=operation)
    attachment_id = _attach(objects, tmp_path, invoice_id=invoice_id, operation=operation)
    _detach(objects, invoice_id=invoice_id, attachment_id=attachment_id, operation=operation)

    with pytest.raises(InvoiceDocumentDetachRefusedError) as refused:
        _detach(objects, invoice_id=invoice_id, attachment_id=attachment_id, operation=operation)

    assert refused.value.reason is InvoiceDocumentDetachRefusalReason.NOT_ATTACHED


def test_a_document_the_profile_does_not_keep_is_refused_as_not_found(
    objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    invoice_id = _seed_invoice("F2026-0042", operation=operation)

    with pytest.raises(InvoiceDocumentDetachRefusedError) as refused:
        _detach(objects, invoice_id=invoice_id, attachment_id=_ABSENT_DIGEST, operation=operation)

    assert refused.value.reason is InvoiceDocumentDetachRefusalReason.DOCUMENT_NOT_FOUND
    assert refused.value.translated_message == "application.invoices.document_detach.errors.document_not_found"


def test_an_unknown_invoice_is_refused_and_the_document_keeps_its_link(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    invoice_id = _seed_invoice("F2026-0042", operation=operation)
    attachment_id = _attach(objects, tmp_path, invoice_id=invoice_id, operation=operation)

    with pytest.raises(InvoiceLookupRefusedError) as refused:
        _detach(objects, invoice_id="f" * 64, attachment_id=attachment_id, operation=operation)

    assert refused.value.reason is InvoiceLookupRefusalReason.NOT_FOUND
    assert AttachmentStore(objects=objects).load_manifest(attachment_id).linked_invoice_ids == (invoice_id,)
