"""Registered operation exchanges and bounded private payload submission."""

from __future__ import annotations

from cadrumo.core.hashing import canonical_json_bytes, sha256_hex

from ..contracts.contracts import RefusalCode, RefusalError
from ..contracts.operation_access import (
    OperationAcknowledged,
    OperationContractReply,
    OperationContractsReply,
    OperationDocument,
    OperationFinancialInput,
    OperationManaged,
    OperationObserved,
    OperationPage,
    OperationPayloadReady,
    OperationProjected,
    OperationRan,
    OperationReply,
    OperationRequest,
    OperationResultDocument,
    OperationRun,
    OperationSecret,
    OperationSubmit,
    OperationSubmitPayload,
    OperationSubmitted,
)
from ..contracts.profile_access import AccessRefusal
from ..contracts.projection_pages import PROJECTION_DOCUMENT_MAX_BYTES
from ..contracts.submission_payload import (
    SUBMISSION_PAYLOAD_CHUNK_BYTES,
    SUBMISSION_PAYLOAD_MAX_BYTES,
    FinancialOperandInputDescriptor,
    SubmissionPayloadDescriptor,
)
from .enrollment_transport import EnrollmentTransport
from .frame_io import MAXIMUM_FRAME_BYTES, read_document_bytes, write_document, write_secret


def _fits_one_frame(request: OperationSubmit | OperationRun) -> bool:
    """Whether ``request`` travels as one document; a larger submission is streamed instead."""
    try:
        return len(canonical_json_bytes(request.model_dump(mode="json"))) <= MAXIMUM_FRAME_BYTES
    except (UnicodeError, ValueError):
        raise RefusalError(RefusalCode.INVALID_FRAME) from None


def operation_run(submission: OperationSubmit, *, settle_wait_ms: int, page_limit: int = 1) -> OperationRun | None:
    """The run that submits, starts and observes ``submission`` in one exchange, or None when it cannot.

    A run is one document, so a submission too large for one frame keeps the
    streamed submission and its own start.
    """
    run = OperationRun(
        request_id=submission.request_id,
        profile_id=submission.profile_id,
        session_id=submission.session_id,
        definition_id=submission.definition_id,
        subject_ref=submission.subject_ref,
        payload_json=submission.payload_json,
        idempotency_key=submission.idempotency_key,
        omit_failure_detail=submission.omit_failure_detail,
        settle_wait_ms=settle_wait_ms,
        page_limit=page_limit,
    )
    return run if _fits_one_frame(run) else None


class OperationTransport(EnrollmentTransport):
    """Registered operation exchanges and bounded private payload submission."""

    def operation(self, request: OperationRequest, *, deadline: float) -> OperationReply | AccessRefusal:
        """Use only registered operation doors bound to this live profile connection."""
        if isinstance(request, OperationSecret | OperationSubmitPayload | OperationResultDocument):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        with self._exchange(deadline=deadline):
            try:
                if self._closed:
                    raise RefusalError(RefusalCode.CONNECTION_CLOSED)
                if isinstance(request, OperationFinancialInput):
                    return self._submit_payload(request, deadline=deadline)
                if isinstance(request, OperationSubmit) and not _fits_one_frame(request):
                    return self._submit_payload(request, deadline=deadline)
                write_document(self._channel, request, deadline=deadline)
                result = self._reply(request.request_id, deadline=deadline).root
                if not isinstance(
                    result,
                    OperationSubmitted
                    | OperationRan
                    | OperationAcknowledged
                    | OperationObserved
                    | OperationContractReply
                    | OperationContractsReply
                    | OperationProjected
                    | OperationPage
                    | OperationManaged
                    | AccessRefusal,
                ):
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                return result
            except BaseException as error:
                self._close_after_failure(error)
                raise

    def operation_document(
        self, request: OperationResultDocument, *, deadline: float
    ) -> tuple[OperationDocument, bytes] | AccessRefusal:
        """Read one whole settled result in a single exchange: its announcement, then its verified bytes."""
        with self._exchange(deadline=deadline):
            try:
                if self._closed:
                    raise RefusalError(RefusalCode.CONNECTION_CLOSED)
                write_document(self._channel, request, deadline=deadline)
                header = self._reply(request.request_id, deadline=deadline).root
                if isinstance(header, AccessRefusal):
                    return header
                if not isinstance(header, OperationDocument):
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                with read_document_bytes(
                    self._channel,
                    byte_count=header.total_bytes,
                    digest=header.document_digest,
                    maximum=PROJECTION_DOCUMENT_MAX_BYTES,
                    deadline=deadline,
                ) as document:
                    return header, bytes(document)
            except BaseException as error:
                self._close_after_failure(error)
                raise

    def _submit_payload(
        self, request: OperationSubmit | OperationFinancialInput, *, deadline: float
    ) -> OperationSubmitted | AccessRefusal:
        """Stream private UTF-8 under the existing exchange lock and exact readiness."""
        try:
            content = bytearray(request.payload_json, "utf-8")
        except UnicodeError:
            raise RefusalError(RefusalCode.INVALID_FRAME) from None
        try:
            if not 2 <= len(content) <= SUBMISSION_PAYLOAD_MAX_BYTES:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            descriptor = (
                FinancialOperandInputDescriptor(byte_count=len(content))
                if isinstance(request, OperationFinancialInput)
                else SubmissionPayloadDescriptor(
                    byte_count=len(content),
                    payload_digest=sha256_hex(bytes(content)),
                    omit_failure_detail=request.omit_failure_detail,
                )
            )
            begin = OperationSubmitPayload(
                request_id=request.request_id,
                profile_id=request.profile_id,
                session_id=request.session_id,
                definition_id=request.definition_id,
                subject_ref=request.subject_ref,
                idempotency_key=request.idempotency_key,
                descriptor=descriptor,
            )
            write_document(self._channel, begin, deadline=deadline)
            ready = self._reply(request.request_id, deadline=deadline).root
            if isinstance(ready, AccessRefusal):
                return ready
            if not isinstance(ready, OperationPayloadReady) or ready.descriptor != descriptor:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            for offset in range(0, len(content), SUBMISSION_PAYLOAD_CHUNK_BYTES):
                write_secret(
                    self._channel, content[offset : offset + SUBMISSION_PAYLOAD_CHUNK_BYTES], deadline=deadline
                )
            submitted = self._reply(request.request_id, deadline=deadline).root
            if not isinstance(submitted, OperationSubmitted | AccessRefusal):
                raise RefusalError(RefusalCode.INVALID_FRAME)
            return submitted
        finally:
            content[:] = bytes(len(content))
