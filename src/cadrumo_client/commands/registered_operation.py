"""Run bounded registered CLI operations and erase one-shot secrets on every exit."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import overload

from pydantic import BaseModel

from cadrumo.application.operations.capabilities import OperationRequestStoragePolicy, OperationSensitiveInputPolicy
from cadrumo.application.operations.frontend_requests import OperationPublicEventPageV1
from cadrumo.application.operations.registry import OperationPublicDefinitionContractV1
from cadrumo.application.operations.schema_identity import OperationSchemaIdentityV1
from cadrumo.core.time.clock import now
from cadrumo_client.commands.errors import (
    CliOperationContractStaleError,
    CliOperationStillRunningError,
    CliRefusedBoundaryError,
)
from cadrumo_client.commands.registered_operation_admission import (
    encode_registered_payload,
    registered_submission,
    require_registered_definition_contract,
    require_registered_review_contract,
    start_registered_operation,
    submit_registered_secret,
)
from cadrumo_client.commands.registered_operation_completion import (
    read_registered_completion,
    require_registered_settlement,
)
from cadrumo_client.commands.registered_operation_contracts import (
    RegisteredOperationCompletion,
    RegisteredOperationProgress,
    RegisteredOperationReviewCompletion,
    RegisteredOperationReviewHandler,
)
from cadrumo_client.commands.registered_operation_deadlines import (
    RegisteredOperationDeadline,
    operation_settlement_deadline,
)
from cadrumo_client.commands.registered_operation_errors import (
    map_registered_transport_failure,
    redact_submission_refusal,
)
from cadrumo_client.commands.registered_operation_exchange import (
    RegisteredOperationExchange,
    require_registered_frontend_identity,
)
from cadrumo_client.commands.registered_operation_observations import wait_registered_settlement
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import bounded_deadline_after
from cadrumo_client.contracts.operation_access import OperationSecretInput, OperationSubmitted
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError


@dataclass(frozen=True, slots=True)
class ProtectedRegisteredPayload:
    """Build a secure-reference request only after the runtime admits its contract."""

    request_type: type[BaseModel]
    build: Callable[[], BaseModel]


@overload
def run_registered_operation[ResultT: BaseModel](
    client: FrontendClient,
    payload: BaseModel | ProtectedRegisteredPayload,
    *,
    definition_id: str,
    subject_ref: str,
    result_type: type[ResultT],
    request_version: int,
    result_version: int,
    timeout: float,
    allow_refusal_detail: bool = False,
    secret: OperationSecretInput | None = None,
    review: None = None,
    settlement_timeout: float | None = None,
    pending_check_command: str | None = None,
    on_events: Callable[[OperationPublicEventPageV1], None] | None = None,
    financial_request_type: type[BaseModel] | None = None,
) -> RegisteredOperationCompletion[ResultT]: ...


@overload
def run_registered_operation[ResultT: BaseModel, ReviewT: BaseModel](
    client: FrontendClient,
    payload: BaseModel | ProtectedRegisteredPayload,
    *,
    definition_id: str,
    subject_ref: str,
    result_type: type[ResultT],
    request_version: int,
    result_version: int,
    timeout: float,
    review: RegisteredOperationReviewHandler[ReviewT],
    allow_refusal_detail: bool = False,
    secret: OperationSecretInput | None = None,
    settlement_timeout: float | None = None,
    pending_check_command: str | None = None,
    on_events: Callable[[OperationPublicEventPageV1], None] | None = None,
    financial_request_type: type[BaseModel] | None = None,
) -> RegisteredOperationCompletion[ResultT] | RegisteredOperationReviewCompletion[ReviewT]: ...


def run_registered_operation[ResultT: BaseModel, ReviewT: BaseModel](
    client: FrontendClient,
    payload: BaseModel | ProtectedRegisteredPayload,
    *,
    definition_id: str,
    subject_ref: str,
    result_type: type[ResultT],
    request_version: int,
    result_version: int,
    timeout: float,
    allow_refusal_detail: bool = False,
    secret: OperationSecretInput | None = None,
    review: RegisteredOperationReviewHandler[ReviewT] | None = None,
    settlement_timeout: float | None = None,
    pending_check_command: str | None = None,
    on_events: Callable[[OperationPublicEventPageV1], None] | None = None,
    financial_request_type: type[BaseModel] | None = None,
) -> RegisteredOperationCompletion[ResultT] | RegisteredOperationReviewCompletion[ReviewT]:
    """Run one registered operation with exact contract and result correlation.

    ``timeout`` bounds contract, submission, control and observation exchanges;
    ``settlement_timeout`` bounds how long the command waits for settlement.
    Its default ``None`` uses ``timeout``. With an explicit settlement wait, settled result/error documents and their
    page exchanges use the later of its deadline or a fresh ``timeout``.
    When settlement waiting ends first, the operation is reported still running
    with its identity and unknown effect, never as a refusal of work that may commit.
    ``on_events`` receives each observed event page, so a command can draw
    the operation's progress while it waits; it never decides settlement.
    ``financial_request_type`` names the amount-free registered request of an
    operation whose contract takes a transient financial operand: ``payload``
    is then the operator input the worker converts into that request, and the
    operand never enters the journal.
    A protected request reads its input after checking the live operation
    contract and retains receipt facts without rendering private error detail.
    Any one-shot secret is wiped on every exit.
    """
    try:
        bounded_deadline_after(timeout, subject="modelo operation")
        deadline = operation_settlement_deadline(timeout, settlement_timeout)

        budget = RegisteredOperationDeadline(deadline, timeout, settlement_timeout)
        call_deadline = budget.call_deadline
        settled_read_deadline = budget.settled_read_deadline

        profile_id, session_id, frontend = client.profile_id, client.session_id, client.frontend
        contract = client.contract(definition_id, deadline=call_deadline())
        protected = isinstance(payload, ProtectedRegisteredPayload)
        expected_request = OperationSchemaIdentityV1.from_model(
            schema_id=definition_id + ".request",
            schema_version=request_version,
            model_type=financial_request_type or (payload.request_type if protected else type(payload)),
        )
        expected_result = OperationSchemaIdentityV1.from_model(
            schema_id=definition_id + ".result", schema_version=result_version, model_type=result_type
        )
        financial_input = financial_request_type is not None
        require_registered_definition_contract(
            contract, definition_id, expected_request, expected_result, secret, financial_input=financial_input
        )
        require_registered_review_contract(contract, review)

        progress = RegisteredOperationProgress()

        exchange = RegisteredOperationExchange(
            client, profile_id, session_id, frontend, deadline, call_deadline, progress
        )

        submitted = _submit_payload(
            exchange,
            payload,
            contract,
            definition_id=definition_id,
            subject_ref=subject_ref,
            financial_input=financial_input,
        )
        operation_id = submitted.receipt.operation_id
        progress.started_at = now()
        try:
            submit_registered_secret(client, submitted, operation_id, definition_id, subject_ref, secret, call_deadline)
            start_registered_operation(operation_id, profile_id, session_id, exchange)
            state, detached_review = wait_registered_settlement(
                client,
                operation_id,
                profile_id,
                session_id,
                definition_id,
                subject_ref,
                contract,
                deadline,
                pending_check_command,
                progress,
                review,
                exchange,
                on_events,
                last_read=lambda: _last_read(exchange, settled_read_deadline()),
            )
            if detached_review is not None:
                return detached_review
            require_registered_settlement(
                client,
                operation_id,
                state,
                progress,
                contract,
                allow_refusal_detail,
                settled_read_deadline,
                include_error_detail=not protected,
            )
            return read_registered_completion(
                client,
                operation_id,
                state,
                progress,
                contract,
                expected_result,
                result_type,
                profile_id,
                session_id,
                frontend,
                settled_read_deadline,
            )
        except (CliRefusedBoundaryError, CliOperationStillRunningError):
            raise
        except Exception as error:
            mapped = map_registered_transport_failure(
                client, operation_id, error, progress, include_request_faults=not protected
            )
        # Do not chain a possibly private malformed projection into the public error.
        raise mapped from None
    finally:
        if isinstance(secret, bytearray):
            secret[:] = bytes(len(secret))


def _submit_payload(
    exchange: RegisteredOperationExchange,
    payload: BaseModel | ProtectedRegisteredPayload,
    contract: OperationPublicDefinitionContractV1,
    *,
    definition_id: str,
    subject_ref: str,
    financial_input: bool,
) -> OperationSubmitted:
    """Submit one request after checking custody before a deferred payload is read.

    ``definition_id`` is the caller's own id, which the contract was already
    checked against, so the submission names the operation its command chose.
    """
    protected = isinstance(payload, ProtectedRegisteredPayload)
    if protected:
        if contract.request_storage is not OperationRequestStoragePolicy.SECURE_REFERENCE:
            raise CliOperationContractStaleError(definition_id=definition_id, field="request_storage")
        if contract.sensitive_input is not OperationSensitiveInputPolicy.SECURE_REFERENCE:
            raise CliOperationContractStaleError(definition_id=definition_id, field="sensitive_input")
        require_registered_frontend_identity(
            exchange.client, exchange.profile_id, exchange.session_id, exchange.frontend, RefusalCode.CONNECTION_CLOSED
        )
    payload_json = encode_registered_payload(payload.build() if protected else payload)
    submission = registered_submission(
        profile_id=exchange.profile_id,
        session_id=exchange.session_id,
        definition_id=definition_id,
        subject_ref=subject_ref,
        payload_json=payload_json,
        financial_input=financial_input,
        omit_failure_detail=protected,
    )
    try:
        submitted = exchange(submission)
    except FrontendRefusedError as error:
        if not protected:
            raise
        refusal = redact_submission_refusal(error)
    else:
        if not isinstance(submitted, OperationSubmitted):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return submitted
    raise refusal from None


def _last_read(
    exchange: RegisteredOperationExchange, read_deadline: float
) -> tuple[RegisteredOperationExchange, float]:
    """Bound the read after the settlement wait by its own deadline, as a settled-result read is."""
    return replace(exchange, deadline=read_deadline, call_deadline=lambda: read_deadline), read_deadline
