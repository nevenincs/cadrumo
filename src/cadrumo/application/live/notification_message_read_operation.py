"""Local read of one AEAT message: the AEAT's own fields, the acceptance given for it and its PDF's text.

The text is what the stored PDF carries, page by page and unchanged. Nothing
is concluded from it. A page without a text layer has empty text; its picture
is served by the stored-document page read. The read never contacts AEAT.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from cadrumo_client.contracts.projection_pages import PROJECTION_RESULT_MAX_BYTES

from ...core.bucket_pointer import require_active_bucket_id
from ...core.hashing import sha256_hex
from ...core.identity.aeat_certificado import AeatCertificadoId
from ...core.identity.bucket import BucketId
from ...core.operations import OperationEffect
from ...domain.attachments.protocols import AttachmentStoreProtocol
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ..ledger.read_access import resolve_ledger_request_read_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.result_size import refuse_oversized_result
from .errors import LiveApplicationError, LiveApplicationInputError
from .live_operation_execution import (
    publish_live_read_report,
    require_exact_profile_worker,
    require_live_executor_identity,
)
from .live_operation_registration import build_live_operation_definition, require_live_read_receipt
from .notification_messages_operation import NotificationMessagePublicV1, read_notification_messages
from .notification_openings import NotificationOpeningPorts, NotificationOpeningPortsFactory
from .notification_ports import NotificationsPorts
from .notifications_read_operation import NotificationsPortsFactory

NOTIFICATION_MESSAGE_READ_DEFINITION_ID = "live.notifications.message.read"
MESSAGE_PAGES_PER_READ = 25
"""How many pages of text one read serves; a longer document is read on from ``next_page``."""

_PHASES = ("notification-message-read.read", "notification-message-read.result")
_PUBLIC_CONFIG = ConfigDict(strict=True, frozen=True, extra="forbid", validate_default=True)


class NotificationMessageReadRequest(CredentialFreeOperationRequest):
    """Name one message of the profile, and the page of its PDF to start at."""

    model_config = _PUBLIC_CONFIG
    profile_id: UUID
    certificado_id: AeatCertificadoId
    first_page: PositiveInt = 1


class NotificationMessagePageV1(BaseModel):
    """The text of one page, as the PDF carries it."""

    model_config = _PUBLIC_CONFIG
    page: PositiveInt
    text: str


class NotificationMessageReadPublicResultV1(BaseModel):
    """One message with its text; ``page_count`` is ``None`` when its PDF is not stored here."""

    model_config = _PUBLIC_CONFIG
    bucket_id: BucketId
    captured_at: datetime
    message: NotificationMessagePublicV1
    page_count: PositiveInt | None
    pages: tuple[NotificationMessagePageV1, ...] = Field(max_length=MESSAGE_PAGES_PER_READ)
    next_page: PositiveInt | None


class NotificationMessageReadOperationReport(BaseModel):
    """Private, encrypted operand carrying the message to its projection."""

    model_config = _PUBLIC_CONFIG
    result: NotificationMessageReadPublicResultV1


class PdfPageTexts(Protocol):
    """Read the text of every page of a PDF held in memory."""

    def __call__(self, pdf_bytes: bytes, /) -> tuple[str, ...]:
        """Return one text per page, empty where a page carries none."""
        ...


class AttachmentStoreFactory(Protocol):
    """Open the active profile's stored documents."""

    def __call__(self, bucket_id: str, /) -> AttachmentStoreProtocol:
        """Return the document store of ``bucket_id``."""
        ...


def read_notification_message(
    bucket_id: str,
    *,
    certificado_id: str,
    first_page: int,
    ports: NotificationsPorts,
    opening_ports: NotificationOpeningPorts,
    attachments: AttachmentStoreProtocol,
    page_texts: PdfPageTexts,
    authority: PinnedAuthorityOperation,
) -> NotificationMessageReadPublicResultV1:
    """Return one listed message with the text of its stored PDF from ``first_page`` on."""
    listed = read_notification_messages(bucket_id, ports=ports, opening_ports=opening_ports, authority=authority)
    message = next((item for item in listed.messages if item.certificado_id == certificado_id), None)
    if message is None or listed.captured_at is None:
        raise LiveApplicationInputError(
            translated_message="application.live.notifications.errors.certificado_not_in_any_snapshot",
            context={"certificado_id": certificado_id},
        )
    texts: tuple[str, ...] = ()
    if message.document_attachment_id is not None:
        pdf = attachments.read_bytes(message.document_attachment_id)
        if sha256_hex(pdf) != message.document_attachment_id:
            raise LiveApplicationError(
                translated_message="application.live.notifications.errors.message_document_altered"
            )
        texts = page_texts(pdf)
        if first_page > len(texts):
            raise LiveApplicationInputError(
                translated_message="application.live.notifications.errors.message_page_missing",
                context={"page": first_page, "page_count": len(texts)},
            )
    served = texts[first_page - 1 : first_page - 1 + MESSAGE_PAGES_PER_READ]
    following = first_page + len(served)
    return NotificationMessageReadPublicResultV1(
        bucket_id=bucket_id,
        captured_at=listed.captured_at,
        message=message,
        page_count=len(texts) or None,
        pages=tuple(
            NotificationMessagePageV1(page=number, text=text) for number, text in enumerate(served, start=first_page)
        ),
        next_page=following if following <= len(texts) else None,
    )


class NotificationMessageReadExecutor:
    """Read one message and its stored PDF from local custody."""

    def __init__(
        self,
        ports_factory: NotificationsPortsFactory,
        opening_ports_factory: NotificationOpeningPortsFactory,
        attachment_store_factory: AttachmentStoreFactory,
        page_texts: PdfPageTexts,
    ) -> None:
        """Bind the stores the read opens under its profile."""
        self._ports_factory = ports_factory
        self._opening_ports_factory = opening_ports_factory
        self._attachment_store_factory = attachment_store_factory
        self._page_texts = page_texts

    async def execute(
        self, request: OperationRequest[NotificationMessageReadRequest], context: OperationExecutorContext
    ) -> str:
        """Publish the message without any effect."""
        payload = request.payload
        bucket_id = require_exact_profile_worker(
            payload.profile_id, request.subject_ref, active_bucket_id=require_active_bucket_id()
        )
        require_live_executor_identity(request, context, definition_id=NOTIFICATION_MESSAGE_READ_DEFINITION_ID)
        await context.events.phase(_PHASES[0])

        result = await asyncio.to_thread(
            read_notification_message,
            bucket_id,
            certificado_id=payload.certificado_id,
            first_page=payload.first_page,
            ports=self._ports_factory(),
            opening_ports=self._opening_ports_factory(),
            attachments=self._attachment_store_factory(bucket_id),
            page_texts=self._page_texts,
            authority=context.authority_operation,
        )
        refuse_oversized_result(result, PROJECTION_RESULT_MAX_BYTES)
        return await publish_live_read_report(
            context,
            NotificationMessageReadOperationReport(result=result),
            result_phase=_PHASES[1],
            effect=OperationEffect.NONE,
            task_name="notification-message-read-result",
        )


def build_notification_message_read_definition(
    ports_factory: NotificationsPortsFactory,
    opening_ports_factory: NotificationOpeningPortsFactory,
    attachment_store_factory: AttachmentStoreFactory,
    page_texts: PdfPageTexts,
) -> OperationDefinition:
    """Declare the exact-profile local read of one message."""
    return build_live_operation_definition(
        person_act=OperationPersonAct.NONE,
        signs_in_to_aeat=False,
        definition_id=NOTIFICATION_MESSAGE_READ_DEFINITION_ID,
        request_type=NotificationMessageReadRequest,
        result_type=NotificationMessageReadOperationReport,
        executor_type=NotificationMessageReadExecutor,
        build=lambda: NotificationMessageReadExecutor(
            ports_factory, opening_ports_factory, attachment_store_factory, page_texts
        ),
        phase_codes=_PHASES,
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def _project_message(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    report = NotificationMessageReadOperationReport.model_validate(result, strict=True).result
    require_live_read_receipt(
        receipt,
        definition_id=NOTIFICATION_MESSAGE_READ_DEFINITION_ID,
        bucket_id=str(UUID(report.bucket_id)),
        message="notification message result contradicts its terminal receipt",
    )
    return report


def resolve_notification_message_read_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require exact-profile whole-profile access to the message."""
    return resolve_ledger_request_read_access(
        request,
        context,
        definition_id=NOTIFICATION_MESSAGE_READ_DEFINITION_ID,
        request_type=NotificationMessageReadRequest,
    )


def build_notification_message_read_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the message read's request and result to whole-profile access."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=NotificationMessageReadPublicResultV1,
        result_projector=_project_message,
        access_resolver=resolve_notification_message_read_access,
    )


__all__ = [
    "MESSAGE_PAGES_PER_READ",
    "NOTIFICATION_MESSAGE_READ_DEFINITION_ID",
    "NotificationMessagePageV1",
    "NotificationMessageReadPublicResultV1",
    "NotificationMessageReadRequest",
    "build_notification_message_read_definition",
    "build_notification_message_read_registration",
    "read_notification_message",
]
