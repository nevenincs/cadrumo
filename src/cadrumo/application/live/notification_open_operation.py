"""Registered opening of one unread AEAT message by the signed-in person.

Opening the message notifies the person, so only a person on the verified
desktop can ask for it, for one message, after accepting the current legal
notice. The acceptance is stored before the AEAT control is pressed, the
control is pressed once, and the PDF it serves is stored. When it cannot be
known whether the message was opened, the outcome says so and the attempt is
not repeated.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from ...core.bucket_pointer import require_active_bucket_id
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.identity.aeat_certificado import AeatCertificadoId
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.logging import get_logger
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.time.clock import now
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_PROCESS_UPDATE_CAPABILITIES
from ..operations.models import (
    CredentialFreeOperationRequest,
    OperationRequest,
    OperationTerminalReceipt,
    require_succeeded_receipt_references,
    require_terminal_receipt_match_any_effect,
)
from ..operations.operation_definition import OperationDefinition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..user_profile.desktop_act_access import desktop_person_profile_resolver
from .errors import LiveApplicationInputError
from .filed_history_operation import FiledHistoryBrowserResourcesFactory, FiledHistoryProviderPreflight
from .live_operation_execution import (
    own_provider_browser,
    publish_live_capture_report,
    require_exact_profile_worker,
    require_live_executor_identity,
)
from .live_operation_registration import build_live_operation_definition
from .notification_document_capture_operation import NotificationDocumentCaptureCompositionFactory
from .notification_document_read_operation import NotificationDocumentServiceFactory
from .notification_documents import NotificationDocumentRecord
from .notification_openings import (
    ACCESS_NOTICE_VERSION,
    NotificationAccessPage,
    NotificationNotice,
    NotificationOpening,
    NotificationOpeningOutcome,
    NotificationOpeningPorts,
    NotificationOpeningPortsFactory,
    NotificationOpeningRecord,
    access_notice_text,
    opening_notice,
    stored_opening,
)
from .notification_ports import NotificationDocumentProtocol, NotificationsPorts, RemoteNotification
from .notifications import NotificationsService
from .session import LiveSessionWriteReceipt, active_verified_session

log = get_logger(__name__)

NOTIFICATION_OPEN_DEFINITION_ID = "live.notifications.open-message"
_PHASES = (
    "notification-open.preflight",
    "notification-open.acquire",
    "notification-open.persist",
    "notification-open.result",
)
_PUBLIC_CONFIG = ConfigDict(strict=True, frozen=True, extra="forbid", validate_default=True)
_RECEIPT_CONTRADICTION = "opened message contradicts its terminal receipt"


class NotificationOpenRequest(CredentialFreeOperationRequest):
    """The person's acceptance of the notice for one message of their own profile."""

    model_config = _PUBLIC_CONFIG
    profile_id: UUID
    certificado_id: AeatCertificadoId
    #: The notice the person was shown; another one now standing for the message refuses the act.
    notice: NotificationNotice
    notice_version: str = Field(min_length=1, max_length=16)
    language: OutputLanguage
    accepted: Literal[True]


class NotificationOpenPublicResultV1(BaseModel):
    """What came of the act, and the stored PDF when the message was opened."""

    model_config = _PUBLIC_CONFIG
    bucket_id: BucketId
    certificado_id: AeatCertificadoId
    outcome: NotificationOpeningOutcome
    accepted_at: datetime
    document_attachment_id: ContentDigest | None
    document_byte_size: PositiveInt | None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _an_opened_message_names_its_pdf(self) -> NotificationOpenPublicResultV1:
        opened = self.outcome is NotificationOpeningOutcome.OPENED
        if opened is (self.document_attachment_id is None) or opened is (self.document_byte_size is None):
            raise ValueError("a message names a stored document exactly when it was opened")
        return self


class NotificationOpenOperationReport(BaseModel):
    """Private, encrypted operand carrying the outcome to its projection."""

    model_config = _PUBLIC_CONFIG
    result: NotificationOpenPublicResultV1


class _Attempt:
    """One acceptance, written before the message is opened and corrected by what came of it."""

    def __init__(
        self, ports: NotificationOpeningPorts, opening: NotificationOpening, *, bucket_id: str, certificado_id: str
    ) -> None:
        self._repository = ports.repository_factory(bucket_id)
        self._earlier = stored_opening(self._repository, certificado_id)
        self._opening = opening
        self._bucket_id = bucket_id
        self._certificado_id = certificado_id

    def record(self, outcome: NotificationOpeningOutcome) -> None:
        """Store the acceptance with ``outcome`` after the ones given before it."""
        earlier = () if self._earlier is None else self._earlier.openings
        self._repository.save(
            NotificationOpeningRecord(
                certificado_id=self._certificado_id,
                bucket_id=self._bucket_id,
                openings=(*earlier, self._opening.model_copy(update={"outcome": outcome})),
            )
        )


def _openable_row(
    payload: NotificationOpenRequest,
    *,
    bucket_id: str,
    ports: NotificationsPorts,
    opening_ports: NotificationOpeningPorts,
) -> RemoteNotification:
    """Return the message of the newest register reading, or refuse to open it."""
    if payload.notice_version != ACCESS_NOTICE_VERSION:
        raise LiveApplicationInputError(translated_message="application.live.notifications.errors.notice_outdated")
    newest = NotificationsService(ports=ports).page_snapshots(bucket_id=bucket_id, before_row_id=None, limit=1)
    rows = {row.certificado_id: row for row in newest[0][1].rows} if newest else {}
    row = rows.get(payload.certificado_id)
    if row is None:
        raise LiveApplicationInputError(
            translated_message="application.live.notifications.errors.certificado_not_in_any_snapshot",
            context={"certificado_id": payload.certificado_id},
        )
    held = any(
        document.certificado_id == row.certificado_id
        for document in ports.documents.list_documents(bucket_id=bucket_id)
    )
    record = stored_opening(opening_ports.repository_factory(bucket_id), row.certificado_id)
    notice = opening_notice(row, listed_at=newest[0][1].captured_at, held=held, record=record)
    if not opening_ports.pages.available or notice is not payload.notice:
        raise LiveApplicationInputError(
            translated_message="application.live.notifications.errors.message_not_openable",
            context={"certificado_id": payload.certificado_id},
        )
    return row


async def _press_once(
    page: NotificationAccessPage | None,
    attempt: _Attempt,
    *,
    store: Callable[[NotificationDocumentProtocol], NotificationDocumentRecord],
) -> tuple[NotificationOpeningOutcome, NotificationDocumentRecord | None]:
    """Store the acceptance, press the control once and store the PDF it serves."""
    if page is None:
        attempt.record(NotificationOpeningOutcome.PAGE_NOT_RECOGNISED)
        return NotificationOpeningOutcome.PAGE_NOT_RECOGNISED, None
    # Written first: whatever interrupts what follows, the message is not opened a second time.
    attempt.record(NotificationOpeningOutcome.UNKNOWN)
    try:
        document = await page.press()
        if document is None:
            attempt.record(NotificationOpeningOutcome.PAGE_NOT_RECOGNISED)
            return NotificationOpeningOutcome.PAGE_NOT_RECOGNISED, None
        stored = store(document)
        attempt.record(NotificationOpeningOutcome.OPENED)
    except Exception as exc:
        # The acceptance already reads as unknown, which is what is known.
        log.warning("opening of an AEAT message has an unknown outcome exc_type=%s", type(exc).__name__)
        return NotificationOpeningOutcome.UNKNOWN, None
    return NotificationOpeningOutcome.OPENED, stored


class NotificationOpenExecutor:
    """Open one message the person accepted to be notified of."""

    def __init__(
        self,
        composition_factory: NotificationDocumentCaptureCompositionFactory,
        document_service_factory: NotificationDocumentServiceFactory,
        opening_ports_factory: NotificationOpeningPortsFactory,
        browser_resources_factory: FiledHistoryBrowserResourcesFactory,
        provider_preflight: FiledHistoryProviderPreflight,
    ) -> None:
        """Bind the ports of the act; nothing is opened yet."""
        self._composition_factory = composition_factory
        self._document_service_factory = document_service_factory
        self._opening_ports_factory = opening_ports_factory
        self._browser_resources_factory = browser_resources_factory
        self._provider_preflight = provider_preflight

    async def execute(
        self, request: OperationRequest[NotificationOpenRequest], context: OperationExecutorContext
    ) -> str:
        """Check the message, sign in, and open it once."""
        payload = request.payload
        accepted_at = now()
        bucket_id = require_exact_profile_worker(
            payload.profile_id, request.subject_ref, active_bucket_id=require_active_bucket_id()
        )
        require_live_executor_identity(request, context, definition_id=NOTIFICATION_OPEN_DEFINITION_ID)
        await context.events.phase(_PHASES[0])
        composition = self._composition_factory(operation=context.authority_operation)
        opening_ports = self._opening_ports_factory()
        row = _openable_row(
            payload, bucket_id=bucket_id, ports=composition.notifications_ports, opening_ports=opening_ports
        )
        self._provider_preflight(payload.profile_id, context.authority_operation)
        attempt = _Attempt(
            opening_ports,
            NotificationOpening(
                accepted_at=accepted_at,
                notice_version=payload.notice_version,
                language=payload.language,
                notice_text=access_notice_text(payload.notice, row, payload.language),
                outcome=NotificationOpeningOutcome.UNKNOWN,
            ),
            bucket_id=bucket_id,
            certificado_id=row.certificado_id,
        )
        service = self._document_service_factory()
        browser_resources = await own_provider_browser(
            context, self._browser_resources_factory, acquire_phase=_PHASES[1]
        )

        @asynccontextmanager
        async def write_guard() -> AsyncGenerator[None]:
            await context.events.phase(_PHASES[2])
            await context.events.effect(OperationEffect.UNKNOWN)
            async with context.cancellation.irreversible_section():
                yield

        with browser_resources.activate():
            session, settings = await active_verified_session(
                certificate_secret_backend_factory=composition.certificate_secret_backend_factory,
                browser_session_factory=composition.browser_session_factory,
                operator_scope_ports=composition.operator_scope_ports,
                authority_operation=context.authority_operation,
                effect_guard=write_guard,
                on_session_write=LiveSessionWriteReceipt(context.events.effect),
                operation="live-notification-open",
            )
            async with opening_ports.pages.open_page(session, row, settings=settings) as page, write_guard():
                outcome, stored = await _press_once(
                    page,
                    attempt,
                    store=lambda document: (
                        service.persist_served_document(bucket_id=bucket_id, row=row, document=document).record
                    ),
                )
        return await publish_live_capture_report(
            context,
            NotificationOpenOperationReport(
                result=NotificationOpenPublicResultV1(
                    bucket_id=bucket_id,
                    certificado_id=row.certificado_id,
                    outcome=outcome,
                    accepted_at=accepted_at,
                    document_attachment_id=None if stored is None else stored.attachment_id,
                    document_byte_size=None if stored is None else stored.byte_size,
                )
            ),
            result_phase=_PHASES[3],
            effect=_effect_of(outcome),
        )


def _effect_of(outcome: NotificationOpeningOutcome) -> OperationEffect:
    """Every outcome stores the acceptance; an unknown one stays unknown."""
    return OperationEffect.UNKNOWN if outcome is NotificationOpeningOutcome.UNKNOWN else OperationEffect.UPDATED


def build_notification_open_definition(
    composition_factory: NotificationDocumentCaptureCompositionFactory,
    document_service_factory: NotificationDocumentServiceFactory,
    opening_ports_factory: NotificationOpeningPortsFactory,
    browser_resources_factory: FiledHistoryBrowserResourcesFactory,
    provider_preflight: FiledHistoryProviderPreflight,
) -> OperationDefinition:
    """Declare the act of the person on the desktop; no agent, command or batch can ask for it."""
    return build_live_operation_definition(
        person_act=OperationPersonAct.DESKTOP_PERSONS,
        signs_in_to_aeat=True,
        definition_id=NOTIFICATION_OPEN_DEFINITION_ID,
        request_type=NotificationOpenRequest,
        result_type=NotificationOpenOperationReport,
        executor_type=NotificationOpenExecutor,
        build=lambda: NotificationOpenExecutor(
            composition_factory,
            document_service_factory,
            opening_ports_factory,
            browser_resources_factory,
            provider_preflight,
        ),
        phase_codes=_PHASES,
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_PROCESS_UPDATE_CAPABILITIES,
    )


def _project_open(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    report = NotificationOpenOperationReport.model_validate(result, strict=True).result
    require_terminal_receipt_match_any_effect(
        receipt,
        definition_id=NOTIFICATION_OPEN_DEFINITION_ID,
        subject_ref=profile_operation_subject(report.bucket_id),
        condition=OperationTerminalCondition.SUCCEEDED,
        effects=frozenset({_effect_of(report.outcome)}),
        message=_RECEIPT_CONTRADICTION,
    )
    require_succeeded_receipt_references(receipt, message=_RECEIPT_CONTRADICTION)
    return report


#: Only a person on the verified desktop, for the profile they are signed in to.
resolve_notification_open_access = desktop_person_profile_resolver(
    NOTIFICATION_OPEN_DEFINITION_ID, NotificationOpenRequest
)


def build_notification_open_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind the act's public contracts to its desktop-only access."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=NotificationOpenPublicResultV1,
        result_projector=_project_open,
        access_resolver=resolve_notification_open_access,
    )


__all__ = [
    "NOTIFICATION_OPEN_DEFINITION_ID",
    "NotificationOpenExecutor",
    "NotificationOpenOperationReport",
    "NotificationOpenPublicResultV1",
    "NotificationOpenRequest",
    "build_notification_open_definition",
    "build_notification_open_registration",
    "resolve_notification_open_access",
]
