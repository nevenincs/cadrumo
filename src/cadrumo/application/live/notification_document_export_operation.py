"""Local export of one stored AEAT message's PDF to a file the caller names.

The bytes written are the ones the AEAT served, unchanged. The act never
contacts the AEAT, and a message whose PDF is not stored here is refused.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Self
from uuid import UUID

from pydantic import BaseModel, Field, PositiveInt, model_validator

from ...core.bucket_pointer import require_active_bucket_id
from ...core.hashing import sha256_hex
from ...core.identity.aeat_certificado import AeatCertificadoId
from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.attachments.protocols import AttachmentStoreProtocol
from ..ledger.read_access import resolve_ledger_request_commit_access
from ..modelo.export_sink import LocalFileExportReceipt, LocalFileExportSink
from ..modelo.local_file_export_publication import LOCAL_FILE_EXPORT_CAPABILITIES, publish_local_file_export
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.models import (
    CredentialFreeOperationRequest,
    OperationRequest,
    OperationTerminalReceipt,
    require_terminal_receipt_match,
)
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_payload
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from .errors import LiveApplicationError
from .live_operation_execution import require_exact_profile_worker, require_live_executor_identity
from .notification_document_read_operation import NotificationDocumentServiceFactory
from .notification_documents import NotificationDocumentService
from .notification_message_read_operation import AttachmentStoreFactory

NOTIFICATION_DOCUMENT_EXPORT_DEFINITION_ID = "live.notifications.document.export"


class NotificationDocumentExportRequest(CredentialFreeOperationRequest):
    """Name one message whose PDF is stored, and the file to write it to."""

    model_config = STRICT_FROZEN_CONFIG
    profile_id: UUID
    certificado_id: AeatCertificadoId
    output_path: str = Field(min_length=1, max_length=4096, pattern=r"\S")
    replace_existing: bool = False

    @model_validator(mode="after")
    def _absolute_path(self) -> Self:
        if not Path(self.output_path).is_absolute():
            raise ValueError("the output path must be absolute")
        return self


class NotificationDocumentExportResult(BaseModel):
    """The written file and the digest of its bytes."""

    model_config = STRICT_FROZEN_CONFIG
    profile_id: UUID
    certificado_id: AeatCertificadoId
    output_path: str = Field(min_length=1)
    byte_size: PositiveInt
    file_sha256: ContentDigest


class NotificationDocumentExportOperationReport(BaseModel):
    """Private, encrypted operand carrying the written file to its projection."""

    model_config = STRICT_FROZEN_CONFIG
    result: NotificationDocumentExportResult


def stored_message_pdf(
    bucket_id: str,
    certificado_id: str,
    *,
    documents: NotificationDocumentService,
    attachments: AttachmentStoreProtocol,
) -> bytes:
    """Return the stored PDF of one message, or refuse one whose bytes changed."""
    record = documents.show(bucket_id=bucket_id, certificado_id=certificado_id)
    data = attachments.read_bytes(record.attachment_id)
    if sha256_hex(data) != record.document_sha256:
        raise LiveApplicationError(translated_message="application.live.notifications.errors.export_document_altered")
    return data


class NotificationDocumentExportExecutor:
    """Check the stored bytes against their digest, then publish them as one file."""

    def __init__(
        self, service_factory: NotificationDocumentServiceFactory, attachment_store_factory: AttachmentStoreFactory
    ) -> None:
        """Bind the stores the export reads under its profile."""
        self._service_factory = service_factory
        self._attachment_store_factory = attachment_store_factory

    async def execute(self, request: OperationRequest[BaseModel], context: OperationExecutorContext) -> str:
        """Write the stored PDF of the named message."""
        payload = require_access_request_payload(
            request,
            definition_id=NOTIFICATION_DOCUMENT_EXPORT_DEFINITION_ID,
            payload_type=NotificationDocumentExportRequest,
        )
        bucket_id = require_exact_profile_worker(
            payload.profile_id, request.subject_ref, active_bucket_id=require_active_bucket_id()
        )
        require_live_executor_identity(request, context, definition_id=NOTIFICATION_DOCUMENT_EXPORT_DEFINITION_ID)
        await context.events.phase(NOTIFICATION_DOCUMENT_EXPORT_DEFINITION_ID)
        sink = LocalFileExportSink(path=Path(payload.output_path), replace_existing=payload.replace_existing)
        sink.require_writable()
        data = await asyncio.to_thread(
            stored_message_pdf,
            bucket_id,
            payload.certificado_id,
            documents=self._service_factory(),
            attachments=self._attachment_store_factory(bucket_id),
        )

        def published_result(receipt: LocalFileExportReceipt) -> NotificationDocumentExportOperationReport:
            result = NotificationDocumentExportResult(
                profile_id=payload.profile_id,
                certificado_id=payload.certificado_id,
                output_path=str(receipt.path),
                byte_size=receipt.byte_size,
                file_sha256=receipt.sha256,
            )
            return NotificationDocumentExportOperationReport(result=result)

        return await publish_local_file_export(
            request,
            context,
            profile_id=payload.profile_id,
            sink=sink,
            data=data,
            result=published_result,
            task_name="notification-document-export-publication",
        )


def build_notification_document_export_definition(
    service_factory: NotificationDocumentServiceFactory, attachment_store_factory: AttachmentStoreFactory
) -> OperationDefinition:
    """Declare the exact-profile export of one stored PDF."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=NOTIFICATION_DOCUMENT_EXPORT_DEFINITION_ID,
        request_type=NotificationDocumentExportRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=NotificationDocumentExportOperationReport,
        executor_type=NotificationDocumentExportExecutor,
        build=lambda: NotificationDocumentExportExecutor(service_factory, attachment_store_factory),
        capabilities=LOCAL_FILE_EXPORT_CAPABILITIES,
        # The request names a message and a file, so a refused path says why in words.
        public_error_detail=True,
    )


def resolve_notification_document_export_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require exact-profile access that may commit a local write."""
    return resolve_ledger_request_commit_access(
        request,
        context,
        definition_id=NOTIFICATION_DOCUMENT_EXPORT_DEFINITION_ID,
        request_type=NotificationDocumentExportRequest,
    )


def _project_export(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    report = NotificationDocumentExportOperationReport.model_validate(result, strict=True).result
    require_terminal_receipt_match(
        receipt,
        definition_id=NOTIFICATION_DOCUMENT_EXPORT_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(report.profile_id)),
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.UPDATED,
        message="exported notification document contradicts its terminal receipt",
    )
    return report


def build_notification_document_export_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the export's request and result to access that may commit."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=NotificationDocumentExportResult,
        result_projector=_project_export,
        access_resolver=resolve_notification_document_export_access,
    )


__all__ = [
    "NOTIFICATION_DOCUMENT_EXPORT_DEFINITION_ID",
    "NotificationDocumentExportExecutor",
    "NotificationDocumentExportRequest",
    "NotificationDocumentExportResult",
    "build_notification_document_export_definition",
    "build_notification_document_export_registration",
    "resolve_notification_document_export_access",
    "stored_message_pdf",
]
