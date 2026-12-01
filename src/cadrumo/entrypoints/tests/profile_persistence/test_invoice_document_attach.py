"""Attaching a document to a catalogue invoice: custody, the invoice link, and a refusal that writes nothing."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from ....adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.storage.attachment import AttachmentStore
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.invoices.catalogue_creation import build_catalogue_invoice, create_catalogue_invoice
from ....application.invoices.catalogue_selection import InvoiceLookupRefusedError
from ....application.invoices.document_attach_operation import (
    INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
    InvoiceDocumentAttachExecutionResult,
    InvoiceDocumentAttachExecutor,
    InvoiceDocumentAttachPorts,
    InvoiceDocumentAttachRequest,
)
from ....application.ledger.evidence import PurchaseInvoiceEvidence, PurchaseInvoiceEvidenceService
from ....application.ledger.evidence_errors import PurchaseInvoiceEvidenceNotFoundError
from ....application.operations.models import OperationRequest
from ....application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.iva.schema import InvoiceKind
from ....tests.pdf_fixtures import text_pdf_bytes
from ...adapter_composition_work_ports import build_ledger_evidence_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "a77ac400-0000-4000-8000-0000000000a7"
_PDF = text_pdf_bytes(("synthetic factura F2026-0042",))


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _seed_invoice(objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation) -> str:
    catalogue_ports = build_catalogue_creation_ports(bucket_id=_BUCKET)
    invoice = build_catalogue_invoice(
        bucket_id=_BUCKET,
        kind=InvoiceKind.RECEIVED,
        counterparty_name="Proveedor Ejemplo SL",
        counterparty_tax_id="B00015016",
        counterparty_country="ES",
        invoice_number="F2026-0042",
        issued_at=date(2026, 2, 15),
        taxable_base=Decimal("200.00"),
        iva_rate=Decimal("21"),
        currency="EUR",
        rate_provider=catalogue_ports.rate_provider,
        operation=operation,
    )
    return create_catalogue_invoice(invoice=invoice, ports=catalogue_ports).invoice.invoice_id


def _attach(
    objects: SecureObjectRepository,
    tmp_path: Path,
    *,
    invoice_id: str,
    operation: PinnedAuthorityOperation,
    evidence_id: str | None = None,
) -> tuple[RecordingEvents, RecordingOperands]:
    (tmp_path / "factura.pdf").write_bytes(_PDF)
    events = RecordingEvents()
    operands = RecordingOperands("operand")
    ports = InvoiceDocumentAttachPorts(
        evidence=build_ledger_evidence_ports(bucket_id=_BUCKET),
        invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects),
        attachment_store=AttachmentStore(objects=objects),
    )
    request = OperationRequest[InvoiceDocumentAttachRequest](
        definition_id=INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=InvoiceDocumentAttachRequest(
            profile_id=UUID(_BUCKET),
            invoice_id=invoice_id,
            source_path=None if evidence_id is not None else "factura.pdf",
            source_directory=None if evidence_id is not None else str(tmp_path),
            evidence_id=evidence_id,
        ),
    )
    context = executor_context(
        INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=events,
        operands=operands,
    )
    executor = InvoiceDocumentAttachExecutor(lambda **_bucket: ports)
    asyncio.run(executor.execute(request, context))
    return events, operands


def _result(operands: RecordingOperands) -> InvoiceDocumentAttachExecutionResult:
    (stored,) = operands.stored
    assert isinstance(stored, InvoiceDocumentAttachExecutionResult)
    return stored


def test_an_attached_document_is_kept_and_belongs_to_its_invoice(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    invoice_id = _seed_invoice(objects, operation=operation)

    events, operands = _attach(objects, tmp_path, invoice_id=invoice_id, operation=operation)

    result = _result(operands).result
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert (result.invoice_id, result.already_linked) == (invoice_id, False)
    manifest = AttachmentStore(objects=objects).load_manifest(result.attachment_id)
    assert manifest.linked_invoice_ids == (invoice_id,)


def test_attaching_the_same_document_again_changes_nothing(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    invoice_id = _seed_invoice(objects, operation=operation)
    _, first = _attach(objects, tmp_path, invoice_id=invoice_id, operation=operation)

    _, second = _attach(objects, tmp_path, invoice_id=invoice_id, operation=operation)

    assert _result(second).result.attachment_id == _result(first).result.attachment_id
    assert _result(second).result.already_linked is True
    manifests = tuple(AttachmentStore(objects=objects).iter_manifests())
    assert [manifest.linked_invoice_ids for manifest in manifests] == [(invoice_id,)]


def test_an_unknown_invoice_is_refused_before_any_document_is_kept(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    _seed_invoice(objects, operation=operation)

    with pytest.raises(InvoiceLookupRefusedError):
        _attach(objects, tmp_path, invoice_id="f" * 64, operation=operation)

    assert tuple(AttachmentStore(objects=objects).iter_manifests()) == ()


def _kept_evidence(tmp_path: Path) -> PurchaseInvoiceEvidence:
    """Keep the document as purchase-invoice evidence, as reading it for review does."""
    (tmp_path / "kept.pdf").write_bytes(_PDF)
    service = PurchaseInvoiceEvidenceService(ports=build_ledger_evidence_ports(bucket_id=_BUCKET))
    return service.add(bucket_id=_BUCKET, source_path=tmp_path / "kept.pdf").record


def test_a_document_kept_as_evidence_is_attached_to_its_invoice_without_reading_a_file_again(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    invoice_id = _seed_invoice(objects, operation=operation)
    kept = _kept_evidence(tmp_path)
    (tmp_path / "kept.pdf").unlink()

    _, operands = _attach(objects, tmp_path, invoice_id=invoice_id, operation=operation, evidence_id=kept.evidence_id)

    result = _result(operands).result
    assert (result.attachment_id, result.already_linked) == (kept.attachment_id, False)
    manifests = tuple(AttachmentStore(objects=objects).iter_manifests())
    assert [(manifest.attachment_id, manifest.linked_invoice_ids) for manifest in manifests] == [
        (kept.attachment_id, (invoice_id,))
    ]


def test_an_unknown_evidence_record_is_refused_and_links_nothing(
    objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    invoice_id = _seed_invoice(objects, operation=operation)
    kept = _kept_evidence(tmp_path)

    with pytest.raises(PurchaseInvoiceEvidenceNotFoundError):
        _attach(objects, tmp_path, invoice_id=invoice_id, operation=operation, evidence_id="0" * 16)

    assert AttachmentStore(objects=objects).load_manifest(kept.attachment_id).linked_invoice_ids == ()


def test_a_request_names_its_document_by_a_file_or_by_kept_evidence_and_not_both() -> None:
    with pytest.raises(ValidationError):
        InvoiceDocumentAttachRequest(
            profile_id=UUID(_BUCKET),
            invoice_id="f" * 64,
            source_path="factura.pdf",
            source_directory="folder",
            evidence_id="0" * 16,
        )
    with pytest.raises(ValidationError):
        InvoiceDocumentAttachRequest(profile_id=UUID(_BUCKET), invoice_id="f" * 64)
