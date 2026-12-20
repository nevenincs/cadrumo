"""Profile worker request framing and operation-channel dispatch."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import AsyncGenerator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from typing import Final, TypeGuard
from uuid import UUID

from pydantic import BaseModel, ValidationError

from cadrumo.application.operations.errors import OperationContractStaleError
from cadrumo.application.operations.frontend_requests import (
    OperationResponseControlRequestV1,
    OperationResultProjectionRequestV1,
)
from cadrumo.application.operations.models import OperationId
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.async_cleanup import await_cancellation_complete
from cadrumo.core.diagnostic_log import DiagnosticValue, diagnostic_event
from cadrumo.core.errors.hierarchy import CadrumoError
from cadrumo.core.logging import get_logger
from cadrumo.core.request_faults import registered_error_fault
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import DEFAULT_TIMEOUT_POLICY
from cadrumo_client.contracts.operation_access import operation_management_action
from cadrumo_client.contracts.projection_pages import PROJECTION_PAGE_BYTES
from cadrumo_client.contracts.submission_payload import FinancialOperandInputDescriptor
from cadrumo_client.transport.frame_io import read_document, write_document, write_document_bytes, write_secret
from cadrumo_client.transport.native_wake import NativeWake
from cadrumo_client.transport.protected_frames import read_operation_input
from cadrumo_client.transport.transport_cleanup import close_transport_after_failure
from cadrumo_runtime.contracts.profile_worker import (
    ProfileWorkerAdmissionAbandoned,
    ProfileWorkerContractRequest,
    ProfileWorkerLeaseTransferRequest,
    ProfileWorkerManageRequest,
    ProfileWorkerObservation,
    ProfileWorkerObserveRequest,
    ProfileWorkerOperationContract,
    ProfileWorkerOperationReceipt,
    ProfileWorkerOperationRequest,
    ProfileWorkerProjectDocumentRequest,
    ProfileWorkerProjection,
    ProfileWorkerProjectionDocument,
    ProfileWorkerProjectionPage,
    ProfileWorkerProjectPageRequest,
    ProfileWorkerProjectRequest,
    ProfileWorkerRefusal,
    ProfileWorkerRequest,
    ProfileWorkerResumeRequest,
    ProfileWorkerSecretRequest,
    ProfileWorkerSubmission,
    ProfileWorkerSubmissionAbortRequest,
    ProfileWorkerSubmissionBeginRequest,
    ProfileWorkerSubmissionChunkRequest,
    ProfileWorkerSubmissionFinishRequest,
    ProfileWorkerSubmitRequest,
    ProfileWorkerUploadAccepted,
)

from ..adapters.worker_lease_transfer import read_worker_lease
from ..adapters.worker_transport import WorkerChannel
from .operation_host import ProfileWorkerOperationHost
from .operation_input_admission import refusing_unexpected_faults_before_admission
from .worker_request_activity import worker_request_served
from .worker_submission_staging import StagedSubmission, WorkerSubmissionStaging

_LOGGER = get_logger(__name__)

OPERATION_REQUEST_SLOW_SECONDS: Final = 2.0
"""An operation-channel request that takes this long and does not complete is logged as a warning."""


def _operation_request_fields(request: object) -> dict[str, DiagnosticValue]:
    """Project only a request's class name and, where its contract carries one, its validated definition id.

    The class name is closed because only classes the worker contract defines
    are named. Nothing from the request's payload, session or operation is read.
    """
    defined_here = type(request).__module__ == ProfileWorkerRequest.__module__
    fields: dict[str, DiagnosticValue] = {
        "request_type": type(request).__name__ if defined_here else "UnknownWorkerRequest"
    }
    if isinstance(
        request, ProfileWorkerSubmitRequest | ProfileWorkerSubmissionBeginRequest | ProfileWorkerContractRequest
    ):
        fields["definition_id"] = request.definition_id
    return fields


def _record_operation_started(fields: dict[str, DiagnosticValue]) -> None:
    """Mark which request is active, so a handler that never answers still leaves its name."""
    diagnostic_event(_LOGGER, "profile_worker_operation_request_started", fields={**fields, "outcome": "started"})


def _record_operation_elapsed(fields: dict[str, DiagnosticValue], *, started: float, outcome: str) -> None:
    """Log how long one request took, at DEBUG.

    Timing alone is not a fault: a request that completed is DEBUG however long
    it took. Only one that did not complete and ran past the slow bound is a
    WARNING, with its outcome and the error that ended it.
    """
    elapsed = max(0.0, time.monotonic() - started)
    fault = outcome != "completed" and elapsed >= OPERATION_REQUEST_SLOW_SECONDS
    diagnostic_event(
        _LOGGER,
        "profile_worker_operation_request_elapsed",
        fields={
            **fields,
            "elapsed_seconds": round(elapsed, 3),
            "budget_seconds": OPERATION_REQUEST_SLOW_SECONDS,
            "outcome": outcome,
        },
        level=logging.WARNING if fault else logging.DEBUG,
        primary_error=sys.exception(),
    )


async def receive(
    channel: WorkerChannel, failed: asyncio.Event, input_executor: ThreadPoolExecutor, *, control: bool = False
) -> ProfileWorkerRequest:
    """Read one bounded worker request, consuming lease transfers only on control."""

    def read() -> ProfileWorkerRequest:
        deadline = DEFAULT_TIMEOUT_POLICY.deadline().instant
        request = read_document(channel, ProfileWorkerRequest, deadline=deadline)
        if isinstance(request.root, ProfileWorkerLeaseTransferRequest):
            if not control:
                error = RefusalError(RefusalCode.INVALID_FRAME)
                close_transport_after_failure(channel, error)
                raise error
            return read_worker_lease(channel, request.root, deadline=deadline)
        return request

    while not failed.is_set():
        if await input_ready(channel, failed, input_executor):
            return await await_cancellation_complete(asyncio.to_thread(read), task_name="profile-worker-read")
    raise RefusalError(RefusalCode.UNAVAILABLE)


async def input_ready(channel: WorkerChannel, failed: asyncio.Event, input_executor: ThreadPoolExecutor) -> bool:
    """Block one thread on the channel until input, the worker's failure, or cancellation.

    The service owns its input executor separately from application work. Each
    wait has returned before the channel is read or released; later requests
    reuse the same threads instead of starting one for every exchange.
    """
    wake = NativeWake()
    outcome = asyncio.wrap_future(input_executor.submit(channel.wait_readable, wake))
    stopping = asyncio.ensure_future(failed.wait())
    try:
        await asyncio.wait((outcome, stopping), return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError as cancelled:
        stopping.cancel()
        wake.set()
        await await_cancellation_complete(outcome, task_name="profile-worker-input", cancellation=cancelled)
        raise
    stopping.cancel()
    wake.set()
    return await outcome


def _unencodable_document(fault: BaseException) -> bool:
    """Tell whether a reply refused only because its document has no canonical JSON encoding.

    The frame is encoded whole before any byte is written, so this refusal
    leaves the channel exactly where the request left it and another reply can
    still answer the request. Every other transport refusal says the channel
    itself can no longer be trusted.
    """
    return (
        isinstance(fault, RefusalError)
        and fault.reason is RefusalCode.INVALID_FRAME
        and fault.check == "document_not_canonical_json"
    )


def _write_operation_refusal(
    channel: WorkerChannel,
    operations: ProfileWorkerOperationHost,
    request_id: UUID,
    refusal: AutomationCustodyError | ProfileAccessRefusedError | ValidationError,
) -> None:
    """Write only the established correlated refusal and registered fault fields."""
    if isinstance(refusal, ProfileAccessRefusedError):
        # A typed access refusal is an expected outcome the caller receives correlated; a stack trace adds nothing.
        _LOGGER.warning("worker operation access refused code=%s", refusal.reason)
    write_document(
        channel,
        ProfileWorkerRefusal(
            identity=operations.custody.identity,
            request_id=request_id,
            reason=AutomationCustodyCode.INVALID if isinstance(refusal, ValidationError) else refusal.reason,
            request_faults=refusal.request_faults if isinstance(refusal, AutomationCustodyError) else (),
            holder_operation_id=refusal.holder_operation_id if isinstance(refusal, ProfileAccessRefusedError) else None,
            holder_started_at=refusal.holder_started_at if isinstance(refusal, ProfileAccessRefusedError) else None,
            holder_releases_by=refusal.holder_releases_by if isinstance(refusal, ProfileAccessRefusedError) else None,
        ),
        deadline=time.monotonic() + 5,
    )


async def operate(
    channel: WorkerChannel,
    operations: ProfileWorkerOperationHost,
    failed: asyncio.Event,
    uploads: WorkerSubmissionStaging,
    changed: asyncio.Event,
    input_executor: ThreadPoolExecutor,
    ready: asyncio.Event | None = None,
) -> None:
    """Dispatch operation-channel requests and serialize refusals on that channel.

    ``changed`` wakes custody expiry after acts that may change staged uploads.
    """
    if ready is not None:
        ready.set()
    try:
        while True:
            request = (await receive(channel, failed, input_executor)).root
            expiry_needed = True
            fields = _operation_request_fields(request)
            _record_operation_started(fields)
            started = time.monotonic()
            outcome = "raised"
            try:
                with worker_request_served():
                    await dispatch_request(channel, operations, request, uploads)
                expiry_needed = _needs_upload_expiry(request, uploads)
                outcome = "completed"
            except (AutomationCustodyError, ProfileAccessRefusedError, ValidationError) as refusal:
                outcome = "refused"
                if failed.is_set():
                    raise
                _write_operation_refusal(channel, operations, request.request_id, refusal)
            except OperationContractStaleError:
                # The shipped manifest and the composed group disagree for this
                # operation only. Answer it as unavailable, with no retry
                # signal, and keep serving the profile's other operations.
                outcome = "refused"
                if failed.is_set():
                    raise
                _LOGGER.error("worker operation contract is stale; operation refused as unavailable")
                _write_operation_refusal(
                    channel,
                    operations,
                    request.request_id,
                    ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE),
                )
            finally:
                if expiry_needed:
                    changed.set()
                _record_operation_elapsed(fields, started=started, outcome=outcome)
                del request
    except Exception:
        failed.set()
        raise


def _needs_upload_expiry(request: object, uploads: WorkerSubmissionStaging) -> bool:
    """Skip expiry only after custody-validated reads with no staged uploads left.

    A staged upload still needs the pass if that validation retired any of
    its sessions. Other requests always wake the expiry owner.
    """
    return not (
        (is_read(request) or isinstance(request, ProfileWorkerContractRequest))
        and uploads.seconds_until_expiry() is None
    )


async def dispatch_request(
    channel: WorkerChannel,
    operations: ProfileWorkerOperationHost,
    request: object,
    uploads: WorkerSubmissionStaging,
) -> None:
    """Route a worker request to the submission staging or the operation host."""
    if isinstance(
        request,
        ProfileWorkerSubmitRequest
        | ProfileWorkerSubmissionBeginRequest
        | ProfileWorkerSubmissionChunkRequest
        | ProfileWorkerSubmissionFinishRequest
        | ProfileWorkerSubmissionAbortRequest,
    ):
        await _handle_submission(channel, operations, request, uploads)
        return
    if isinstance(request, ProfileWorkerSecretRequest):
        await _handle_secret(channel, operations, request)
        return
    if isinstance(request, ProfileWorkerOperationRequest | ProfileWorkerResumeRequest):
        await _handle_operation(channel, operations, request)
        return
    if is_read(request):
        await _serve_read(channel, operations, request)
        return
    if isinstance(request, ProfileWorkerManageRequest):
        async with _management_reply(operations, request) as reply:
            write_document(channel, reply, deadline=time.monotonic() + 5)
        return
    if isinstance(request, ProfileWorkerContractRequest):
        await describe_contract(channel, operations, request)
        return
    raise RefusalError(RefusalCode.INVALID_FRAME)


async def describe_contract(
    channel: WorkerChannel, operations: ProfileWorkerOperationHost, request: ProfileWorkerContractRequest
) -> None:
    """Answer one contract on the operation channel, composing the registry if this is its first use.

    The composition and schema projection run off the service loop, and the
    handler retains its ownership if shutdown cancels it while the thread
    still uses the host.
    """
    with refusing_unexpected_faults_before_admission(request.definition_id):
        description = await await_cancellation_complete(
            asyncio.to_thread(operations.describe, request.session_id, request.definition_id),
            task_name="profile-worker-description",
        )
    write_document(
        channel,
        ProfileWorkerOperationContract(
            identity=operations.custody.identity,
            request_id=request.request_id,
            contract=description.contract,
            request_json_schema=description.request_json_schema,
        ),
        deadline=time.monotonic() + 5,
    )


async def _handle_submission(
    channel: WorkerChannel,
    operations: ProfileWorkerOperationHost,
    request: (
        ProfileWorkerSubmitRequest
        | ProfileWorkerSubmissionBeginRequest
        | ProfileWorkerSubmissionChunkRequest
        | ProfileWorkerSubmissionFinishRequest
        | ProfileWorkerSubmissionAbortRequest
    ),
    uploads: WorkerSubmissionStaging,
) -> None:
    if isinstance(request, ProfileWorkerSubmitRequest):
        await _submit_payload_reply(
            channel,
            operations,
            request_id=request.request_id,
            payload=StagedSubmission(
                session_id=request.session_id,
                frontend=request.frontend,
                definition_id=request.definition_id,
                subject_ref=request.subject_ref,
                payload_json=request.payload_json,
                idempotency_key=request.idempotency_key,
                omit_failure_detail=request.omit_failure_detail,
            ),
        )
        return
    if isinstance(request, ProfileWorkerSubmissionBeginRequest):
        with refusing_unexpected_faults_before_admission(request.definition_id):
            contract = await await_cancellation_complete(
                asyncio.to_thread(operations.contract, request.session_id, request.definition_id),
                task_name="profile-worker-upload-contract",
            )
        if isinstance(request.descriptor, FinancialOperandInputDescriptor) != (
            contract.transient_financial_operand is not None
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        if isinstance(request.descriptor, FinancialOperandInputDescriptor) and request.idempotency_key is not None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        uploads.begin(request)
        _write_upload_accepted(channel, operations, request.request_id, request.upload_id)
        return
    if isinstance(request, ProfileWorkerSubmissionChunkRequest):
        await operations.custody.require_off_loop(request.session_id)
        uploads.append(request)
        _write_upload_accepted(channel, operations, request.request_id, request.upload_id)
        return
    if isinstance(request, ProfileWorkerSubmissionFinishRequest):
        staged = uploads.finish(request)
        try:
            await _submit_payload_reply(channel, operations, request_id=request.request_id, payload=staged)
        finally:
            del staged
        return
    uploads.abort(request)
    _write_upload_accepted(channel, operations, request.request_id, request.upload_id)


def _write_upload_accepted(
    channel: WorkerChannel, operations: ProfileWorkerOperationHost, request_id: UUID, upload_id: UUID
) -> None:
    write_document(
        channel,
        ProfileWorkerUploadAccepted(
            identity=operations.custody.identity,
            request_id=request_id,
            upload_id=upload_id,
        ),
        deadline=time.monotonic() + 5,
    )


async def _submit_payload_reply(
    channel: WorkerChannel,
    operations: ProfileWorkerOperationHost,
    *,
    request_id: UUID,
    payload: StagedSubmission,
) -> None:
    """Admit both small and staged payloads through the one canonical owner."""
    if payload.financial_input:
        submitted = await operations.submit_financial_input(
            session_id=payload.session_id,
            frontend=payload.frontend,
            definition_id=payload.definition_id,
            subject_ref=payload.subject_ref,
            input_json=payload.payload_json,
        )
    else:
        submitted = await operations.submit_payload(
            session_id=payload.session_id,
            frontend=payload.frontend,
            definition_id=payload.definition_id,
            subject_ref=payload.subject_ref,
            payload_json=payload.payload_json,
            idempotency_key=payload.idempotency_key,
            omit_failure_detail=payload.omit_failure_detail,
        )
    async with operations.release_submission(
        payload.session_id, submitted.receipt.operation_id, payload.frontend
    ) as release:
        write_document(
            channel,
            ProfileWorkerSubmission(
                identity=operations.custody.identity,
                request_id=request_id,
                receipt=submitted.receipt,
                release=release,
                newly_admitted=submitted.response_capability is not None,
            ),
            deadline=time.monotonic() + 5,
        )


async def _handle_secret(
    channel: WorkerChannel, operations: ProfileWorkerOperationHost, request: ProfileWorkerSecretRequest
) -> None:
    # The parent has already performed preflight. Consume the promised bounded
    # frame before rechecking authority so refusal cannot desynchronize the stream.
    with ExitStack() as secrets:
        secret = (
            secrets.enter_context(read_operation_input(channel, request.requirement, deadline=time.monotonic() + 5))
            if request.action == "operation_secret"
            else None
        )
        async with operations.operation_secret(
            request.session_id, request.requirement, frontend=request.frontend, secret=secret
        ) as release:
            write_document(
                channel,
                ProfileWorkerOperationReceipt(
                    identity=operations.custody.identity,
                    request_id=request.request_id,
                    operation_id=request.requirement.identity.operation_id,
                    release=release,
                ),
                deadline=time.monotonic() + 5,
            )


async def _handle_operation(
    channel: WorkerChannel,
    operations: ProfileWorkerOperationHost,
    request: ProfileWorkerOperationRequest | ProfileWorkerResumeRequest,
) -> None:
    if isinstance(request, ProfileWorkerOperationRequest) and request.action == "operation_abandon":
        settled = await await_cancellation_complete(
            operations.abandon_submission(request.operation_id, request.session_id),
            task_name="profile-operation-abandon",
        )
        write_document(
            channel,
            ProfileWorkerAdmissionAbandoned(
                identity=operations.custody.identity,
                request_id=request.request_id,
                operation_id=request.operation_id,
                settled=settled,
            ),
            deadline=time.monotonic() + 5,
        )
        return
    if isinstance(request, ProfileWorkerResumeRequest):
        operation_id = await operations.resume(request.operation_id, request.session_id, frontend=request.frontend)
        action = AccessAction.RESUME
    else:
        operation_id = await operations.start(request.operation_id, request.session_id)
        action = AccessAction.START
    async with operations.release(
        request.session_id, operation_id, request.frontend, action, authorized_on_output=True
    ) as release:
        write_document(
            channel,
            ProfileWorkerOperationReceipt(
                identity=operations.custody.identity,
                request_id=request.request_id,
                operation_id=operation_id,
                release=release,
            ),
            deadline=time.monotonic() + 5,
        )


type _ReadRequest = (
    ProfileWorkerObserveRequest
    | ProfileWorkerProjectRequest
    | ProfileWorkerProjectPageRequest
    | ProfileWorkerProjectDocumentRequest
    | ProfileWorkerManageRequest
)


def is_read(request: object) -> TypeGuard[_ReadRequest]:
    """Tell whether a request only reads: an observation, a projection, a result page or document, or a review."""
    if isinstance(request, ProfileWorkerManageRequest):
        # Applying and rejecting a review extend this request type; only the type itself inspects.
        return type(request.management) is OperationResponseControlRequestV1
    return isinstance(
        request,
        ProfileWorkerObserveRequest
        | ProfileWorkerProjectRequest
        | ProfileWorkerProjectPageRequest
        | ProfileWorkerProjectDocumentRequest,
    )


def read_refusal(fault: Exception) -> AutomationCustodyError | ProfileAccessRefusedError | None:
    """Return the refusal that answers what stopped a read, or ``None`` for what must still end the channel.

    A registered error is answered with its own code and the message the
    command line prints for it. An unregistered lookup, value, type or import fault is
    answered with the generic refusal of a read and no text, because its
    message is wording nobody chose and may hold anything; its type is logged.
    A typed refusal already answers, and a transport refusal says the channel
    this worker asks the runtime for authority on can no longer be trusted, so
    neither is replaced.
    """
    if isinstance(fault, AutomationCustodyError | ProfileAccessRefusedError | ValidationError | RefusalError):
        return None
    if isinstance(fault, CadrumoError):
        return AutomationCustodyError(AutomationCustodyCode.INVALID, request_faults=(registered_error_fault(fault),))
    if isinstance(fault, ValueError | LookupError | TypeError | ImportError):
        _LOGGER.error("worker read stopped by an unexpected fault exception_type=%s", type(fault).__name__)
        return ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    return None


async def _serve_read(channel: WorkerChannel, operations: ProfileWorkerOperationHost, request: _ReadRequest) -> None:
    """Answer one read, turning whatever stops it before its reply into a refusal.

    A read changes nothing, so whatever stops it leaves no outcome to
    misreport and a refusal is always a true answer: the worker that every
    session of the profile shares serves on. An act that starts, resumes,
    answers or stops an operation can fail after it took effect, where a
    refusal would deny an effect that exists, so those are not answered here.
    Once the reply is being written the fault belongs to the channel and is
    not answered a second time, except a reply whose document has no
    canonical encoding: none of it was written, so the read is refused as
    unavailable and the channel serves on.
    """
    prepared = False
    try:
        async with _read_reply(operations, request) as (reply, secret, document):
            prepared = True
            deadline = time.monotonic() + 5
            try:
                write_document(channel, reply, deadline=deadline)
                if document is not None:
                    # The header announced these bytes; nothing is awaited between it and them.
                    write_document_bytes(channel, document, deadline=deadline)
            except RefusalError as refused:
                if not _unencodable_document(refused):
                    raise
                diagnostic_event(
                    _LOGGER,
                    "profile_worker_read_reply_unencodable",
                    fields={**_operation_request_fields(request), "outcome": "refused"},
                    level=logging.WARNING,
                )
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None
            if secret is not None:
                write_secret(channel, secret, deadline=deadline)
    except Exception as fault:
        refusal = None if prepared else read_refusal(fault)
        if refusal is None:
            raise
        raise refusal from None
    delivered = _delivered_result(request, reply)
    if delivered is not None:
        operations.release_delivered_result(delivered)


def _delivered_result(request: _ReadRequest, reply: BaseModel) -> OperationId | None:
    """Name the operation whose whole settled result this written reply completed, if any."""
    if not isinstance(
        request, ProfileWorkerProjectRequest | ProfileWorkerProjectPageRequest | ProfileWorkerProjectDocumentRequest
    ):
        return None
    if not isinstance(request.projection, OperationResultProjectionRequestV1):
        return None
    if isinstance(reply, ProfileWorkerProjectionPage) and (
        reply.page.offset + PROJECTION_PAGE_BYTES < reply.page.total_bytes
    ):
        return None
    return request.projection.operation_id


@asynccontextmanager
async def _read_reply(
    operations: ProfileWorkerOperationHost, request: _ReadRequest
) -> AsyncGenerator[tuple[BaseModel, bytearray | None, bytes | None]]:
    """Lend one read's reply while its disclosure guard is held, with what follows it on the channel.

    A settled result's one-shot secret reply follows its projection; a whole
    result's document bytes follow the reply that announces them.
    """
    if isinstance(request, ProfileWorkerManageRequest):
        async with _management_reply(operations, request) as managed:
            yield managed, None, None
        return
    if isinstance(request, ProfileWorkerProjectDocumentRequest):
        async with operations.project_document(request.session_id, request.projection, frontend=request.frontend) as (
            encoded,
            release,
        ):
            yield (
                ProfileWorkerProjectionDocument(
                    identity=operations.custody.identity,
                    request_id=request.request_id,
                    total_bytes=len(encoded.encoded),
                    document_digest=encoded.digest,
                    release=release,
                ),
                None,
                encoded.encoded,
            )
        return
    if isinstance(request, ProfileWorkerObserveRequest):
        async with operations.observe(request.session_id, request.observation, frontend=request.frontend) as (
            observation,
            release,
        ):
            yield (
                ProfileWorkerObservation(
                    identity=operations.custody.identity,
                    request_id=request.request_id,
                    observation=observation,
                    release=release,
                ),
                None,
                None,
            )
        return
    if isinstance(request, ProfileWorkerProjectPageRequest):
        async with operations.project_page(
            request.session_id, request.projection, frontend=request.frontend, page=request.page
        ) as (page, release):
            yield (
                ProfileWorkerProjectionPage(
                    identity=operations.custody.identity,
                    request_id=request.request_id,
                    page=page,
                    release=release,
                ),
                None,
                None,
            )
        return
    async with operations.project(request.session_id, request.projection, frontend=request.frontend) as (
        document,
        release,
    ):
        # The settled result of an act that left a secret reply hands it over once, to its own session.
        secret = (
            operations.take_secret_reply(request.projection.operation_id, request.session_id)
            if isinstance(request.projection, OperationResultProjectionRequestV1)
            else None
        )
        try:
            yield (
                ProfileWorkerProjection(
                    identity=operations.custody.identity,
                    request_id=request.request_id,
                    document=document,
                    release=release,
                    secret_byte_count=None if secret is None else len(secret),
                ),
                secret,
                None,
            )
        finally:
            if secret is not None:
                secret[:] = bytes(len(secret))


@asynccontextmanager
async def _management_reply(
    operations: ProfileWorkerOperationHost, request: ProfileWorkerManageRequest
) -> AsyncGenerator[ProfileWorkerProjection]:
    """Lend the reply of one control or response request while its guard is held."""
    async with operations.manage(request.session_id, request.management, frontend=request.frontend) as (
        document,
        release,
    ):
        if (
            release.operation_id != request.management.operation_id
            or release.request.action is not operation_management_action(request.management)
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        yield ProfileWorkerProjection(
            identity=operations.custody.identity,
            request_id=request.request_id,
            document=document,
            release=release,
        )
