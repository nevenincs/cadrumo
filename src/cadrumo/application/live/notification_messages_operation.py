"""Local list of the AEAT messages of one profile, each with its stored PDF.

The newest register reading says which messages there are; document custody
says which of their PDFs are held. Neither read contacts AEAT. A held PDF is
opened through the stored-document page read with ``document_attachment_id``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, NonNegativeInt, PositiveInt, model_validator

from ...core.bucket_pointer import require_active_bucket_id
from ...core.external_constants import OutputLanguage
from ...core.identity.aeat_certificado import AeatCertificadoId
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.notificacion_estado_servicio import earliest_notified_day
from ...core.operations import OperationEffect
from ...core.time.clock import today_madrid
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.deadlines.fact_context import DeadlineFactResolutionContext
from ..ledger.read_access import resolve_ledger_request_read_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from .live_operation_execution import (
    publish_live_read_report,
    require_exact_profile_worker,
    require_live_executor_identity,
)
from .live_operation_registration import build_live_operation_definition, require_live_read_receipt
from .notification_openings import (
    ACCESS_NOTICE_VERSION,
    NotificationNotice,
    NotificationOpeningOutcome,
    NotificationOpeningPorts,
    NotificationOpeningPortsFactory,
    NotificationOpeningRecord,
    opening_notice,
)
from .notification_ports import (
    NotificationHeldDocumentProtocol,
    NotificationsPorts,
    RemoteNotification,
    notified_by_access,
)
from .notifications import NotificationsService
from .notifications_read_operation import NotificationsPortsFactory

NOTIFICATION_MESSAGES_DEFINITION_ID = "live.notifications.messages"
_PHASES = ("notification-messages.read", "notification-messages.result")
_PUBLIC_CONFIG = ConfigDict(strict=True, frozen=True, extra="forbid", validate_default=True)


class NotificationPdfState(StrEnum):
    """Whether the PDF of a message can be opened here, and if not, why."""

    #: The PDF is stored and opens without contacting AEAT.
    HELD = "held"
    #: AEAT reports the message as read and its PDF is not stored yet; the next sync downloads it.
    NOT_DOWNLOADED = "not_downloaded"
    #: AEAT does not report the message as read. Opening it is the person's own
    #: act, because that is what notifies them, so no sync downloads its PDF.
    NOT_READ_AT_AEAT = "not_read_at_aeat"


class NotificationMessagesRequest(CredentialFreeOperationRequest):
    """List the AEAT messages this profile holds."""

    model_config = _PUBLIC_CONFIG
    profile_id: UUID


class NotificationMessageOpeningPublicV1(BaseModel):
    """What the person last accepted for one message, in the words they were shown, and what came of it."""

    model_config = _PUBLIC_CONFIG
    accepted_at: datetime
    notice_version: str
    language: OutputLanguage
    notice_text: str
    outcome: NotificationOpeningOutcome


class NotificationMessagePublicV1(BaseModel):
    """One AEAT message as the register last listed it, with what is held of it.

    ``notified_not_before`` is stated only for a notification still waiting to
    be opened: the first day on which it can count as notified without having
    been opened. The register gives the issue date and not the day the message
    was made available, which starts that term, so the real day may be later
    and is never earlier. ``days_left_at_least`` counts from the day of the
    read to that day and is zero once it has come.
    """

    model_config = _PUBLIC_CONFIG
    certificado_id: AeatCertificadoId
    tipo: str
    subject: str
    recipient_nif: str
    recipient_name: str
    issued_on: date
    notified_on: date | None
    delivery: str | None
    read_at_aeat: bool | None
    notified_not_before: date | None
    days_left_at_least: NonNegativeInt | None
    pdf_state: NotificationPdfState
    document_attachment_id: ContentDigest | None
    document_byte_size: PositiveInt | None
    #: The message's own page at the AEAT.
    source_url: str
    #: The notice under which the person may open the message from the desktop; ``None`` when they may not.
    open_notice: NotificationNotice | None
    #: ``None`` when the person never accepted opening it from Cadrumo.
    opening: NotificationMessageOpeningPublicV1 | None

    @model_validator(mode="after")
    def _a_held_pdf_names_its_bytes(self) -> NotificationMessagePublicV1:
        held = self.pdf_state is NotificationPdfState.HELD
        if held is (self.document_attachment_id is None) or held is (self.document_byte_size is None):
            raise ValueError("a message names a stored document exactly when its PDF is held")
        if (self.notified_not_before is None) is not (self.days_left_at_least is None):
            raise ValueError("a message states its days left exactly with the day they count to")
        return self


class NotificationMessagesPublicResultV1(BaseModel):
    """Every message of the newest register reading, newest first.

    ``captured_at`` is ``None`` when the register was never read, which is
    different from a register that lists no message.
    """

    model_config = _PUBLIC_CONFIG
    bucket_id: BucketId
    captured_at: datetime | None
    #: How many messages AEAT said it lists. More than ``messages`` holds means
    #: some could not be read; ``None`` means it is not known.
    listed_at_aeat: NonNegativeInt | None
    messages: tuple[NotificationMessagePublicV1, ...]
    #: The version of the legal notice an acceptance must name.
    access_notice_version: str


class NotificationMessagesOperationReport(BaseModel):
    """Private, encrypted operand carrying the message list to its projection."""

    model_config = _PUBLIC_CONFIG
    result: NotificationMessagesPublicResultV1


def notification_messages(
    rows: Iterable[RemoteNotification],
    documents: Iterable[NotificationHeldDocumentProtocol],
    openings: Iterable[NotificationOpeningRecord],
    *,
    listed_at: datetime,
    opening_available: bool,
    today: date,
    tacit_rejection_natural_days: int,
) -> tuple[NotificationMessagePublicV1, ...]:
    """Join the register's rows with the documents held and the acceptances given, newest message first."""
    accepted = {record.certificado_id: record for record in openings}
    held = {document.certificado_id: document for document in documents}
    unique = {row.certificado_id: row for row in rows}
    return tuple(
        _message(
            row,
            held.get(row.certificado_id),
            accepted.get(row.certificado_id),
            listed_at=listed_at,
            opening_available=opening_available,
            today=today,
            tacit_rejection_natural_days=tacit_rejection_natural_days,
        )
        for row in sorted(unique.values(), key=lambda row: (row.fecha_emision, row.certificado_id), reverse=True)
    )


def _message(
    row: RemoteNotification,
    document: NotificationHeldDocumentProtocol | None,
    record: NotificationOpeningRecord | None,
    *,
    listed_at: datetime,
    opening_available: bool,
    today: date,
    tacit_rejection_natural_days: int,
) -> NotificationMessagePublicV1:
    if document is not None:
        pdf_state = NotificationPdfState.HELD
    elif row.leida is True:
        pdf_state = NotificationPdfState.NOT_DOWNLOADED
    else:
        pdf_state = NotificationPdfState.NOT_READ_AT_AEAT
    opened = record is not None and record.last.outcome is NotificationOpeningOutcome.OPENED
    not_before = earliest_notified_day(
        fecha_emision=row.fecha_emision,
        fecha_notificacion=row.fecha_notificacion,
        leida=row.leida,
        waits_for_access=notified_by_access(row.tipo) and not opened,
        tacit_rejection_natural_days=tacit_rejection_natural_days,
    )
    return NotificationMessagePublicV1(
        certificado_id=row.certificado_id,
        tipo=row.tipo,
        subject=row.concepto,
        recipient_nif=row.destinatario_nif,
        recipient_name=row.destinatario_nombre,
        issued_on=row.fecha_emision,
        notified_on=row.fecha_notificacion,
        delivery=row.modo_notificacion,
        read_at_aeat=row.leida,
        notified_not_before=not_before,
        days_left_at_least=None if not_before is None else max((not_before - today).days, 0),
        pdf_state=pdf_state,
        document_attachment_id=None if document is None else document.attachment_id,
        document_byte_size=None if document is None else document.byte_size,
        source_url=row.source_url,
        open_notice=opening_notice(row, listed_at=listed_at, held=document is not None, record=record)
        if opening_available
        else None,
        opening=None
        if record is None
        else NotificationMessageOpeningPublicV1.model_validate(record.last.model_dump(mode="python"), strict=True),
    )


def read_notification_messages(
    bucket_id: str,
    *,
    ports: NotificationsPorts,
    opening_ports: NotificationOpeningPorts,
    authority: PinnedAuthorityOperation,
) -> NotificationMessagesPublicResultV1:
    """Join the newest register reading with what this profile stores of each message."""
    today = today_madrid()
    newest = NotificationsService(ports=ports).page_snapshots(bucket_id=bucket_id, before_row_id=None, limit=1)
    if not newest:
        return NotificationMessagesPublicResultV1(
            bucket_id=bucket_id,
            captured_at=None,
            listed_at_aeat=None,
            messages=(),
            access_notice_version=ACCESS_NOTICE_VERSION,
        )
    snapshot = newest[0][1]
    return NotificationMessagesPublicResultV1(
        bucket_id=bucket_id,
        captured_at=snapshot.captured_at,
        listed_at_aeat=snapshot.listed_total,
        messages=notification_messages(
            snapshot.rows,
            ports.documents.list_documents(bucket_id=bucket_id),
            opening_ports.repository_factory(bucket_id).list_snapshots(),
            listed_at=snapshot.captured_at,
            opening_available=opening_ports.pages.available,
            today=today,
            tacit_rejection_natural_days=DeadlineFactResolutionContext(
                authority=authority, filing_period=today, submission_date=today
            ).integer("dehu-tacit-rejection-natural-days"),
        ),
        access_notice_version=ACCESS_NOTICE_VERSION,
    )


class NotificationMessagesExecutor:
    """Read the newest register reading and the held documents from local custody."""

    def __init__(
        self, ports_factory: NotificationsPortsFactory, opening_ports_factory: NotificationOpeningPortsFactory
    ) -> None:
        """Bind the notification ports the read opens under its profile."""
        self._ports_factory = ports_factory
        self._opening_ports_factory = opening_ports_factory

    async def execute(
        self, request: OperationRequest[NotificationMessagesRequest], context: OperationExecutorContext
    ) -> str:
        """Join the two local readings and publish them without any effect."""
        payload = request.payload
        bucket_id = require_exact_profile_worker(
            payload.profile_id, request.subject_ref, active_bucket_id=require_active_bucket_id()
        )
        require_live_executor_identity(request, context, definition_id=NOTIFICATION_MESSAGES_DEFINITION_ID)
        await context.events.phase(_PHASES[0])
        report = NotificationMessagesOperationReport(
            result=await asyncio.to_thread(
                read_notification_messages,
                bucket_id,
                ports=self._ports_factory(),
                opening_ports=self._opening_ports_factory(),
                authority=context.authority_operation,
            )
        )
        return await publish_live_read_report(
            context,
            report,
            result_phase=_PHASES[1],
            effect=OperationEffect.NONE,
            task_name="notification-messages-result",
        )


def build_notification_messages_definition(
    ports_factory: NotificationsPortsFactory, opening_ports_factory: NotificationOpeningPortsFactory
) -> OperationDefinition:
    """Declare the exact-profile local list of AEAT messages."""
    return build_live_operation_definition(
        person_act=OperationPersonAct.NONE,
        signs_in_to_aeat=False,
        definition_id=NOTIFICATION_MESSAGES_DEFINITION_ID,
        request_type=NotificationMessagesRequest,
        result_type=NotificationMessagesOperationReport,
        executor_type=NotificationMessagesExecutor,
        build=lambda: NotificationMessagesExecutor(ports_factory, opening_ports_factory),
        phase_codes=_PHASES,
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def _project_messages(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    report = NotificationMessagesOperationReport.model_validate(result, strict=True).result
    require_live_read_receipt(
        receipt,
        definition_id=NOTIFICATION_MESSAGES_DEFINITION_ID,
        bucket_id=str(UUID(report.bucket_id)),
        message="notification messages result contradicts its terminal receipt",
    )
    return report


def resolve_notification_messages_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require exact-profile whole-profile access to the messages."""
    return resolve_ledger_request_read_access(
        request, context, definition_id=NOTIFICATION_MESSAGES_DEFINITION_ID, request_type=NotificationMessagesRequest
    )


def build_notification_messages_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the message list request and result to whole-profile access."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=NotificationMessagesPublicResultV1,
        result_projector=_project_messages,
        access_resolver=resolve_notification_messages_access,
    )


__all__ = [
    "NOTIFICATION_MESSAGES_DEFINITION_ID",
    "NotificationMessageOpeningPublicV1",
    "NotificationMessagePublicV1",
    "NotificationMessagesPublicResultV1",
    "NotificationMessagesRequest",
    "NotificationPdfState",
    "build_notification_messages_definition",
    "build_notification_messages_registration",
    "notification_messages",
    "read_notification_messages",
]
