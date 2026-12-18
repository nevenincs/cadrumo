"""Registered-executor conformance scenario for removing a document from a catalogue invoice."""

from __future__ import annotations

import hashlib

from ...application.invoices.document_detach_operation import (
    INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,
    InvoiceDocumentDetachProjection,
    InvoiceDocumentDetachRequest,
)
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.time.clock import now
from ...domain.attachments.enums import AttachmentKind, AttachmentSource
from ...domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from ...tests.pdf_fixtures import text_pdf_bytes
from ..adapter_composition_ports import build_attachment_store
from .conformance_family_contract import (
    ConformanceFamily,
    ConformanceFamilyContext,
    ConformanceOutcome,
    ConformancePreparation,
    RegisteredExecutorConformanceCase,
)
from .registered_executor_seeding_support import seed_conformance_invoice

_DOCUMENT = text_pdf_bytes(("synthetic conformance factura to detach",))


def _prepare_detach(context: ConformanceFamilyContext) -> ConformancePreparation:
    bucket_id = str(context.profile_id)
    invoice = seed_conformance_invoice(context.profile_id, operation=context.operation)
    attachments = build_attachment_store(bucket_id)
    kept = add_attachment(
        attachments,
        content=AttachmentBytesContent(data=_DOCUMENT),
        request=AttachmentIngestionRequest(
            kind=AttachmentKind.INVOICE_PDF,
            source=AttachmentSource.INLINE,
            source_reference=f"invoice-document-detach-conformance:{bucket_id}",
            mime_type="application/pdf",
            captured_at=now(),
            bucket_id=bucket_id,
            link_invoice_ids=(invoice.invoice_id,),
        ),
    )
    assert kept.attachment_id == hashlib.sha256(_DOCUMENT).hexdigest()

    def verify(outcome: ConformanceOutcome) -> None:
        projection = outcome.resolve_result(InvoiceDocumentDetachProjection)
        assert projection.profile_id == context.profile_id
        assert projection.invoice_id == invoice.invoice_id
        assert projection.attachment_id == kept.attachment_id
        store = build_attachment_store(bucket_id)
        # The link is gone and the document's bytes and manifest stay in custody.
        assert store.load_manifest(kept.attachment_id).linked_invoice_ids == ()
        assert store.read_bytes(kept.attachment_id) == _DOCUMENT

    return ConformancePreparation(
        subject_ref=profile_operation_subject(bucket_id),
        request=InvoiceDocumentDetachRequest(
            profile_id=context.profile_id, invoice_id=invoice.invoice_id, attachment_id=kept.attachment_id
        ),
        verify=verify,
    )


def _prepare(context: ConformanceFamilyContext) -> ConformancePreparation:
    if context.definition.definition_id != INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID:
        raise AssertionError(f"no invoice document detach conformance scenario for {context.definition.definition_id}")
    return _prepare_detach(context)


INVOICE_DOCUMENT_DETACH_CONFORMANCE_FAMILY = ConformanceFamily(
    cases=(
        RegisteredExecutorConformanceCase(
            INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,
            OperationTerminalCondition.SUCCEEDED,
            OperationEffect.UPDATED,
            (INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,),
        ),
    ),
    prepare=_prepare,
)
