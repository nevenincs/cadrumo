"""Serve one run: a submission, its start and its first observation in one exchange."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime
from typing import TYPE_CHECKING

from cadrumo.application.operations.frontend_requests import OperationObservationRequestV1
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.contracts import ByteChannel, RefusalCode, RefusalError
from cadrumo_client.contracts.operation_access import (
    OperationControl,
    OperationObserve,
    OperationObserved,
    OperationRan,
    OperationRun,
    OperationSubmit,
    OperationSubmitted,
)
from cadrumo_client.contracts.transport import ConnectionContext

from .operation_projection import prepare_operation_projection
from .profile_connection import ProfileConnection
from .profile_connection_operations import authorize_operation_release
from .profile_host import RuntimeProfileHost

if TYPE_CHECKING:
    from .profile_connections import RuntimeProfileConnections


class ProfileConnectionOperationRunMixin:
    """Join a submission, its start and its observation, each authorized as its own frame is."""

    def _operation_run_reply(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        channel: ByteChannel,
        request: OperationRun,
        *,
        release_guard: ExitStack,
    ) -> tuple[OperationRan, datetime | None]:
        """Submit, start, wait briefly for settlement and observe, holding the last fence through the reply.

        Each step's fence is released before the next worker exchange, whose
        authorization callbacks need the same profile guard. Once the submission
        is durable its receipt is always answered: a refused start or a withheld
        observation leaves the reply without them, and the receipt is released
        under a fresh check of the submission's own authority.
        """
        submission = OperationSubmit(
            request_id=request.request_id,
            profile_id=request.profile_id,
            session_id=request.session_id,
            definition_id=request.definition_id,
            subject_ref=request.subject_ref,
            payload_json=request.payload_json,
            idempotency_key=request.idempotency_key,
            omit_failure_detail=request.omit_failure_detail,
        )
        submitted, release, fresh_admission = prepare_operation_projection(host, connection, submission)
        if not isinstance(submitted, OperationSubmitted):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        receipt = submitted.receipt
        operation_id = receipt.operation_id

        def unstarted(
            refusal: AutomationCustodyError | RefusalError | ProfileAccessRefusedError | None,
        ) -> OperationRan:
            return OperationRan(
                request_id=request.request_id,
                runtime_boot_id=self.boot,
                connection_id=context.connection_id,
                receipt=receipt,
                started=False,
                start_refusal=None if refusal is None else refusal.reason,
            )

        with ExitStack() as submitted_guard:
            expires_at = authorize_operation_release(host, connection, release, submitted_guard, fresh_admission)
            if receipt.secret_requirement is not None:
                # The secret keeps its own frame; its start follows it.
                release_guard.enter_context(submitted_guard.pop_all())
                return unstarted(None), expires_at
        start = OperationControl(
            action="operation_start",
            request_id=request.request_id,
            profile_id=request.profile_id,
            session_id=request.session_id,
            operation_id=operation_id,
        )
        with self._settlement_waits.watching(connection.profile_id, operation_id) as settled:
            try:
                with ExitStack() as start_guard:
                    self._operation_reply(connection, host, context, channel, start, release_guard=start_guard)
            except (AutomationCustodyError, RefusalError, ProfileAccessRefusedError) as refused:
                # A never-started fresh admission is retired if its receipt is withheld now.
                expires_at = authorize_operation_release(host, connection, release, release_guard, fresh_admission)
                return unstarted(refused), expires_at
            if request.settle_wait_ms:
                settled.wait(request.settle_wait_ms / 1000)
        observe = OperationObserve(
            request_id=request.request_id,
            profile_id=request.profile_id,
            session_id=request.session_id,
            observation=OperationObservationRequestV1(
                operation_id=operation_id, after_cursor=0, page_limit=request.page_limit
            ),
        )
        observation = None
        try:
            observed, expires_at = self._observe_and_watch_operation(
                connection, host, context, channel, observe, release_guard=release_guard
            )
            if isinstance(observed, OperationObserved):
                observation = observed.observation
        except (AutomationCustodyError, RefusalError, ProfileAccessRefusedError):
            expires_at = authorize_operation_release(host, connection, release, release_guard, None)
        return (
            OperationRan(
                request_id=request.request_id,
                runtime_boot_id=self.boot,
                connection_id=context.connection_id,
                receipt=receipt,
                started=True,
                observation=observation,
            ),
            expires_at,
        )
