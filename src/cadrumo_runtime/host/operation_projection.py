"""Prepare canonical private replies for the runtime's final disclosure guard."""

from __future__ import annotations

from uuid import UUID

from cadrumo.application.operations.models import OperationId
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.operation_access import (
    OperationAcknowledged,
    OperationControl,
    OperationDocument,
    OperationManage,
    OperationManaged,
    OperationObserve,
    OperationObserved,
    OperationPage,
    OperationProjected,
    OperationReply,
    OperationResult,
    OperationResultDocument,
    OperationResultPage,
    OperationReview,
    OperationSubmit,
    OperationSubmitted,
    operation_management_action,
)
from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_runtime.contracts.worker_authorization import WorkerAuthorityRequest

from .profile_connection import ProfileConnection
from .profile_host import RuntimeProfileHost


def prepare_operation_projection(
    host: RuntimeProfileHost,
    connection: ProfileConnection,
    request: OperationSubmit
    | OperationControl
    | OperationObserve
    | OperationResult
    | OperationResultPage
    | OperationResultDocument
    | OperationReview
    | OperationManage,
    *,
    secret_reply: bytearray | None = None,
    document: bytearray | None = None,
) -> tuple[OperationReply, WorkerAuthorityRequest, OperationId | None]:
    """Use native worker policy without accepting client-supplied readiness or scopes.

    ``secret_reply`` takes the one-shot secret reply a settled result hands
    over; the reply names its size, and it is released only to the person's
    verified desktop application. ``document`` takes the bytes of a whole
    result, which its reply announces and the caller writes after it.
    """
    worker = host.owner.operation_worker()
    fresh_admission = None
    if isinstance(request, OperationSubmit):
        submitted = worker.submit_serialized(
            session_id=request.session_id,
            frontend=connection.frontend,
            definition_id=request.definition_id,
            subject_ref=request.subject_ref,
            payload_json=request.payload_json,
            idempotency_key=request.idempotency_key,
            omit_failure_detail=request.omit_failure_detail,
        )
        release, expected_action = submitted.release, AccessAction.SUBMIT
        reply = OperationSubmitted(
            request_id=request.request_id,
            runtime_boot_id=connection.context.runtime_boot_id,
            connection_id=connection.context.connection_id,
            receipt=submitted.receipt,
        )
        expected_operation = submitted.receipt.operation_id
        fresh_admission = expected_operation if submitted.newly_admitted else None
    elif isinstance(request, OperationObserve):
        observed = worker.observe(request.session_id, request.observation, frontend=connection.frontend)
        release, expected_action = observed.release, AccessAction.OBSERVE
        reply = OperationObserved(
            request_id=request.request_id,
            runtime_boot_id=connection.context.runtime_boot_id,
            connection_id=connection.context.connection_id,
            observation=observed.observation,
        )
        expected_operation = request.observation.operation_id
    elif isinstance(request, OperationResultPage):
        paged = worker.project_page(request.session_id, request.result, request.page, frontend=connection.frontend)
        release, expected_action = paged.release, AccessAction.RESULT
        expected_operation = request.result.operation_id
        reply = OperationPage(
            request_id=request.request_id,
            runtime_boot_id=connection.context.runtime_boot_id,
            connection_id=connection.context.connection_id,
            operation_id=expected_operation,
            page=paged.page,
        )
    elif isinstance(request, OperationResultDocument):
        if document is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        whole = worker.project_document(
            request.session_id, request.result, frontend=connection.frontend, received=document
        )
        release, expected_action = whole.release, AccessAction.RESULT
        expected_operation = request.result.operation_id
        if len(document) != whole.total_bytes:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        reply = OperationDocument(
            request_id=request.request_id,
            runtime_boot_id=connection.context.runtime_boot_id,
            connection_id=connection.context.connection_id,
            operation_id=expected_operation,
            total_bytes=whole.total_bytes,
            document_digest=whole.document_digest,
        )
    elif isinstance(request, OperationResult | OperationReview):
        if isinstance(request, OperationResult):
            received = bytearray()
            try:
                projected = worker.project(
                    request.session_id, request.result, frontend=connection.frontend, received=received
                )
                if received:
                    # Only the person's desktop window ever holds a secret reply.
                    if secret_reply is None or connection.peer_class is not PeerClass.DESKTOP_APPLICATION:
                        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
                    secret_reply.extend(received)
            finally:
                received[:] = bytes(len(received))
            expected_operation, expected_action = request.result.operation_id, AccessAction.RESULT
        else:
            projected = worker.project(request.session_id, request.review, frontend=connection.frontend)
            expected_operation, expected_action = request.review.reference.operation_id, AccessAction.REVIEW
        release = projected.release
        reply = OperationProjected(
            request_id=request.request_id,
            runtime_boot_id=connection.context.runtime_boot_id,
            connection_id=connection.context.connection_id,
            operation_id=expected_operation,
            projection_kind="result" if isinstance(request, OperationResult) else "review",
            document=projected.document,
            secret_byte_count=len(secret_reply) if secret_reply is not None and len(secret_reply) else None,
        )
    elif isinstance(request, OperationManage):
        managed = worker.manage(request.session_id, request.management, frontend=connection.frontend)
        release, expected_action = managed.release, operation_management_action(request.management)
        expected_operation = request.management.operation_id
        reply = OperationManaged(
            request_id=request.request_id,
            runtime_boot_id=connection.context.runtime_boot_id,
            connection_id=connection.context.connection_id,
            operation_id=expected_operation,
            document=managed.document,
        )
    else:
        if request.action == "operation_resume":
            acknowledged = worker.resume(request.session_id, request.operation_id, frontend=connection.frontend)
            expected_action = AccessAction.RESUME
        else:
            acknowledged = worker.start(request.session_id, request.operation_id, frontend=connection.frontend)
            expected_action = AccessAction.START
        release = acknowledged.release
        reply = OperationAcknowledged(
            request_id=request.request_id,
            runtime_boot_id=connection.context.runtime_boot_id,
            connection_id=connection.context.connection_id,
            operation_id=acknowledged.operation_id,
        )
        expected_operation = request.operation_id
    validate_operation_release(
        release,
        connection=connection,
        profile_id=request.profile_id,
        session_id=request.session_id,
        action=expected_action,
        operation_id=expected_operation,
    )
    return reply, release, fresh_admission


def validate_operation_release(
    release: WorkerAuthorityRequest,
    *,
    connection: ProfileConnection,
    profile_id: UUID,
    session_id: UUID,
    action: AccessAction,
    operation_id: OperationId,
) -> None:
    """Correlate a worker's release before its parent acquires the output guard."""
    if (
        release.connection_id != connection.context.connection_id
        or release.session_id != session_id
        or release.request.profile_id != profile_id
        or release.request.frontend != connection.frontend
        or release.request.destination_id != connection.client_id
        or release.request.action is not action
        or release.operation_id != operation_id
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
