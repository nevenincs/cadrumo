"""Cancellation-complete acquisition and approval requests to the retained runtime parent."""

from __future__ import annotations

import asyncio
import sys
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import TypeGuard
from uuid import UUID, uuid4

from pydantic import SecretBytes

from cadrumo.application.operations.models import OperationId
from cadrumo.application.user_profile.automation_enrollment import AutomationInventory
from cadrumo.core.async_cleanup import await_cancellation_complete, close_async_resources
from cadrumo.core.time.clock import wall_now
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import exchange_deadline
from cadrumo_client.contracts.profile_access import AccessRefusal
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_client.transport.frame_io import read_document, write_document, write_secret
from cadrumo_runtime.contracts.worker_authorization import (
    WORKER_START_EVALUATION_SECONDS,
    WorkerAuthorityCheck,
    WorkerAuthorityChecked,
    WorkerAuthorityRequest,
    WorkerAuthorizationAcknowledgement,
    WorkerAuthorizationReply,
    WorkerAuthorizationRequest,
    WorkerAutomationInventoryRequest,
    WorkerOperationsAdvanced,
)
from cadrumo_runtime.contracts.worker_enrollment import (
    WorkerApprovalPhaseResult,
    WorkerApprovalReady,
    WorkerApprovalRequest,
)

from ..application.operation_cue_timing import log_operation_cue_timing
from .worker_authorization_connections import WorkerAuthorizationConnections
from .worker_authorization_lease import WorkerAuthorizationLease
from .worker_authorization_refusals import raise_worker_access_refusal
from .worker_retirement_watcher import WorkerRetirementWatcher
from .worker_transport import WorkerChannel

_REPORT_SECONDS = 5.0
_START_EVALUATIONS_HELD = 256
"""START evaluations remembered at once; each is useless a quarter of a second after it was asked for."""


@dataclass(frozen=True, slots=True)
class _StartEvaluation:
    """When the worker asked for a START the runtime then admitted, and the runtime's retirement sequence then."""

    asked_at: float
    retirement_sequence: int
    expires_at: datetime


def _start_key(request: WorkerAuthorityRequest) -> tuple[UUID, UUID, str, str, str] | None:
    """Return what makes a START the same START: its connection, session, operation, access request and policy."""
    if not isinstance(request, WorkerAuthorizationRequest) or request.request.action is not AccessAction.START:
        return None
    return (
        request.connection_id,
        request.session_id,
        str(request.operation_id),
        request.request.model_dump_json(),
        request.policy.model_dump_json(),
    )


_APPROVAL_PHASE_SECONDS = 60.0


class WorkerAuthorizationClient:
    """Run each exchange on its own pooled verified connection, one exchange at a time on each."""

    def __init__(self, *, identity: ProfileWorkerIdentity, root: Path, parent_pid: int) -> None:
        """Bind one immutable worker to its verified runtime parent."""
        self.identity, self.root, self.parent_pid = identity, root, parent_pid
        self.connections = WorkerAuthorizationConnections(identity=identity, root=root, parent_pid=parent_pid)
        self.retirements = WorkerRetirementWatcher(connections=self.connections)
        self._start_evaluations: OrderedDict[tuple[UUID, UUID, str, str, str], _StartEvaluation] = OrderedDict()
        self._start_evaluations_lock = Lock()

    def close(self) -> None:
        """Close the pooled connections; an exchange still running closes its own when it ends."""
        self.retirements.close()
        self.connections.close()

    @asynccontextmanager
    async def guard(self, request: WorkerAuthorityRequest) -> AsyncGenerator[WorkerAuthorizationLease]:
        """Finish acquisition and release even when the operation task is cancelled."""
        lease = WorkerAuthorizationLease(connections=self.connections, request=request)
        try:
            await await_cancellation_complete(asyncio.to_thread(lease.acquire), task_name="worker-authority-acquire")
            yield lease
        finally:
            if isinstance(sys.exception(), asyncio.CancelledError):
                # The release still runs to its end; only the connection is not reused.
                lease.abandon()
            await close_async_resources(lease, task_name="worker-authority-release")

    async def check(self, request: WorkerAuthorityRequest, *, ahead: WorkerAuthorizationRequest | None = None) -> None:
        """Ask whether one stage is admitted now, for a caller that runs no body under the answer.

        The runtime holds no fence and issues no permit. A refusal raises its
        exact category, as a refused guard does. ``ahead`` is the same
        operation's START, which the runtime evaluates in the same look as a
        SUBMIT.
        """
        await await_cancellation_complete(
            asyncio.to_thread(self._check, request, ahead), task_name="worker-authority-check"
        )

    async def start_evaluated(self, request: WorkerAuthorityRequest) -> bool:
        """Return whether the runtime's own evaluation of this exact START still stands, without asking it again.

        It stands when the runtime admitted this START less than
        :data:`WORKER_START_EVALUATION_SECONDS` ago, the admitting lease has
        not ended, and the runtime has ended no session since. ``False`` means
        the runtime must be asked.

        Raises:
            RefusalError: The worker holds such an evaluation and the
                retirement watch is lost or stalled, so it cannot know
                whether the session was ended since.
        """
        key = _start_key(request)
        if key is None:
            return False
        with self._start_evaluations_lock:
            held = self._start_evaluations.get(key)
            if held is not None and (
                time.monotonic() - held.asked_at >= WORKER_START_EVALUATION_SECONDS or held.expires_at <= wall_now()
            ):
                del self._start_evaluations[key]
                held = None
        if held is None:
            return False
        stated = self.retirements.current()
        if stated is None:
            stated = await await_cancellation_complete(
                asyncio.to_thread(self.retirements.sequence), task_name="worker-retirement-watch"
            )
        # The age is taken again: the wait for a statement is time the evaluation aged through.
        return stated == held.retirement_sequence and time.monotonic() - held.asked_at < WORKER_START_EVALUATION_SECONDS

    def _start_admitted(self, request: WorkerAuthorityRequest, asked_at: float, reply: WorkerAuthorityChecked) -> None:
        """Remember that the runtime admitted this START, asked for at ``asked_at``."""
        key = _start_key(request)
        if key is None:
            return
        with self._start_evaluations_lock:
            self._start_evaluations[key] = _StartEvaluation(asked_at, reply.retirement_sequence, reply.expires_at)
            self._start_evaluations.move_to_end(key)
            while len(self._start_evaluations) > _START_EVALUATIONS_HELD:
                self._start_evaluations.popitem(last=False)

    async def inventory(self, request: WorkerAutomationInventoryRequest) -> AutomationInventory:
        """Read held human inventory and finish its native release before returning."""
        lease = WorkerAuthorizationLease(connections=self.connections, request=request)
        try:
            await await_cancellation_complete(asyncio.to_thread(lease.acquire), task_name="worker-inventory-acquire")
            return lease.inventory()
        finally:
            if isinstance(sys.exception(), asyncio.CancelledError):
                lease.abandon()
            await close_async_resources(lease, task_name="worker-inventory-release")

    async def approval_phase(self, request: WorkerApprovalRequest, password: SecretBytes | None = None) -> bool | None:
        """Complete an unguarded proof or recipient phase on a verified connection of its own."""
        return await await_cancellation_complete(
            asyncio.to_thread(self._approval_phase, request, password), task_name="worker-approval-phase"
        )

    def operations_advanced(
        self,
        operation_ids: tuple[OperationId, ...],
        *,
        records_changed: bool = False,
        settled: tuple[OperationId, ...] = (),
    ) -> None:
        """Report committed operations to the runtime parent; it acknowledges and grants nothing."""
        report = WorkerOperationsAdvanced(
            request_id=uuid4(), operation_ids=operation_ids, records_changed=records_changed, settled=settled
        )
        deadline = time.monotonic() + _REPORT_SECONDS
        channel = self.connections.checkout(deadline)
        clean = False
        try:
            write_document(channel, report, deadline=deadline)
            acknowledged = read_document(channel, WorkerAuthorizationAcknowledgement, deadline=deadline)
            if acknowledged.request_id != report.request_id:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            clean = True
            log_operation_cue_timing("worker_ack_received", operation_ids, settled=settled)
        finally:
            self.connections.checkin(channel, reusable=clean)

    def _check(self, request: WorkerAuthorityRequest, ahead: WorkerAuthorizationRequest | None = None) -> None:
        # The runtime may queue this admission behind a running COMMIT's fence.
        deadline = exchange_deadline()
        channel = self.connections.checkout(deadline)
        clean = False
        try:
            # Taken before the question leaves, so the evaluation is never held younger than it is.
            asked_at = time.monotonic()
            write_document(channel, WorkerAuthorityCheck(authority=request, ahead=ahead), deadline=deadline)
            reply = read_document(channel, WorkerAuthorizationReply, deadline=deadline).root
            if (
                not isinstance(reply, AccessRefusal | WorkerAuthorityChecked)
                or reply.request_id != request.request_id
                or reply.runtime_boot_id != self.identity.runtime_boot_id
            ):
                raise RefusalError(RefusalCode.INVALID_FRAME)
            if isinstance(reply, AccessRefusal):
                _acknowledge_refusal(channel, reply, request.request_id, request.connection_id, deadline)
                clean = True
                raise_worker_access_refusal(reply)
            clean = True
            # Admission is checked as the stage starts; a lease already ended admits nothing.
            if reply.expires_at <= wall_now():
                raise RefusalError(RefusalCode.TIMEOUT)
            self._start_admitted(request, asked_at, reply)
            if ahead is not None and reply.ahead_admitted:
                self._start_admitted(ahead, asked_at, reply)
        finally:
            self.connections.checkin(channel, reusable=clean)

    def _approval_phase(self, request: WorkerApprovalRequest, password: SecretBytes | None) -> bool | None:
        if (request.phase == "prepare") != (password is not None):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        deadline = time.monotonic() + _APPROVAL_PHASE_SECONDS
        channel = self.connections.checkout(deadline)
        clean = False
        try:
            write_document(channel, request, deadline=deadline)
            first = read_document(channel, WorkerAuthorizationReply, deadline=deadline).root
            if not _approval_first_valid(first, request.request_id, self.identity.runtime_boot_id):
                raise RefusalError(RefusalCode.INVALID_FRAME)
            reply = first
            if isinstance(first, WorkerApprovalReady):
                # Fresh proof is sent only after the exact worker has acknowledged preparation.
                if request.phase != "prepare" or password is None:
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                write_secret(channel, bytearray(password.get_secret_value()), deadline=deadline)
                reply = read_document(channel, WorkerAuthorizationReply, deadline=deadline).root
                if not isinstance(reply, AccessRefusal | WorkerApprovalPhaseResult) or not _approval_reply_addressed(
                    reply, request.request_id, self.identity.runtime_boot_id
                ):
                    raise RefusalError(RefusalCode.INVALID_FRAME)
            if isinstance(reply, AccessRefusal):
                _acknowledge_refusal(channel, reply, request.request_id, request.connection_id, deadline)
                # A refusal after the proof was sent closes the connection, as the runtime does.
                clean = reply is first
                raise_worker_access_refusal(reply)
            if not _approval_result_matches(reply, request.phase):
                raise RefusalError(RefusalCode.INVALID_FRAME)
            write_document(
                channel, WorkerAuthorizationAcknowledgement(request_id=request.request_id), deadline=deadline
            )
            clean = True
            return reply.needs_candidate
        finally:
            self.connections.checkin(channel, reusable=clean)


def _approval_first_valid(
    reply: object, request_id: UUID, boot: UUID
) -> TypeGuard[AccessRefusal | WorkerApprovalReady | WorkerApprovalPhaseResult]:
    """Require a phase reply of an allowed type addressed to this exchange."""
    return isinstance(reply, AccessRefusal | WorkerApprovalReady | WorkerApprovalPhaseResult) and (
        _approval_reply_addressed(reply, request_id, boot)
    )


def _approval_result_matches(
    reply: AccessRefusal | WorkerApprovalReady | WorkerApprovalPhaseResult, phase: str
) -> TypeGuard[WorkerApprovalPhaseResult]:
    """Check the phase-specific shape of the final approval reply."""
    return isinstance(reply, WorkerApprovalPhaseResult) and (
        (phase == "inspect_recipient") == (reply.needs_candidate is not None)
    )


def _approval_reply_addressed(
    reply: AccessRefusal | WorkerApprovalReady | WorkerApprovalPhaseResult, request_id: UUID, boot: UUID
) -> bool:
    """Require an approval reply to name its exact request and runtime."""
    return reply.request_id == request_id and reply.runtime_boot_id == boot


def _acknowledge_refusal(
    channel: WorkerChannel, reply: AccessRefusal, request_id: UUID, connection_id: UUID, deadline: float
) -> None:
    """Acknowledge only a refusal addressed to this exact request and connection."""
    if reply.request_id != request_id or reply.connection_id != connection_id:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    write_document(channel, WorkerAuthorizationAcknowledgement(request_id=reply.request_id), deadline=deadline)
