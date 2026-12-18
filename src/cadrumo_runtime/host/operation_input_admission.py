"""Validation and admission of registered operation inputs."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel, ValidationError
from pydantic_core import InitErrorDetails

from cadrumo.application.operations.capabilities import OperationRequestStoragePolicy
from cadrumo.application.operations.errors import OperationContractStaleError
from cadrumo.application.operations.models import (
    OperationRequest,
)
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.async_cleanup import await_cancellation_complete
from cadrumo.core.diagnostic_log import diagnostic_error_fields, diagnostic_event
from cadrumo.core.errors.hierarchy import CadrumoError
from cadrumo.core.logging import get_logger
from cadrumo.core.request_faults import registered_error_fault, request_faults
from cadrumo.domain.calculations.registry.governed_fact_boundary import validate_governed_model
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalError

if TYPE_CHECKING:
    from cadrumo.application.operations.composition import OperationSubmission
    from cadrumo.core.operations import OperationFrontendProjection

    from .operation_host import ProfileWorkerOperationHost

_LOGGER = get_logger(__name__)


@contextmanager
def refusing_unexpected_faults_before_admission(definition_id: str) -> Generator[None]:
    """Answer a fault nobody typed as an unavailable operation, while nothing has been admitted yet.

    The profile's sessions share one worker, and an untyped fault would end it
    for all of them. Until the operation is admitted no effect can exist, so the
    refusal is a true answer. It must not enclose the admission itself, where a
    refusal could deny an effect that happened. Refusals the request loop
    already answers pass through, and so does a transport refusal, which says
    the worker's own channel can no longer be trusted. The fault is logged by
    type and origin only, since its message may quote a private operand.
    """
    try:
        yield
    except (
        AutomationCustodyError,
        ProfileAccessRefusedError,
        ValidationError,
        OperationContractStaleError,
        RefusalError,
    ):
        raise
    except Exception as fault:
        diagnostic_event(
            _LOGGER,
            "profile_worker_submission_fault_refused",
            fields={**diagnostic_error_fields(fault), "definition_id": definition_id, "outcome": "refused"},
            level=logging.ERROR,
            primary_error=fault,
        )
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None


@contextmanager
def _refusing_what_its_readers_refuse(*, omit_failure_detail: bool = False) -> Generator[None]:
    """Translate input faults to typed invalid-request replies.

    Ordinary submissions carry validator messages. Protected submissions carry
    the refusal code alone because a validator can quote a private operand.
    """
    try:
        yield
    except ValidationError as refused:
        faults = () if omit_failure_detail else request_faults(refused)
        raise AutomationCustodyError(AutomationCustodyCode.INVALID, request_faults=faults) from None
    except AutomationCustodyError as refused:
        if omit_failure_detail and refused.request_faults:
            raise AutomationCustodyError(refused.reason) from None
        raise
    except ProfileAccessRefusedError:
        raise
    except CadrumoError as refused:
        faults = () if omit_failure_detail else (registered_error_fault(refused),)
        raise AutomationCustodyError(AutomationCustodyCode.INVALID, request_faults=faults) from None
    except (ValueError, TypeError, RecursionError):
        raise AutomationCustodyError(AutomationCustodyCode.INVALID) from None


async def submit_financial_input(
    host: ProfileWorkerOperationHost,
    *,
    session_id: UUID,
    frontend: OperationFrontendProjection,
    definition_id: str,
    subject_ref: str,
    input_json: str,
) -> OperationSubmission:
    """Convert volatile human input before binding or journaling the safe request."""
    from cadrumo.application.modelo.edit_operator_input import (
        PreparedModeloEditOperand,
        prepare_modelo_edit_operand,
    )
    from cadrumo.application.operations.financial_operand_contract import OperationFinancialOperandRefusedError

    with refusing_unexpected_faults_before_admission(definition_id):
        await host.composed_off_loop()
        contract = await await_cancellation_complete(
            asyncio.to_thread(host.contract, session_id, definition_id), task_name="profile-financial-input-contract"
        )
    if contract.transient_financial_operand is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)

    def prepare() -> PreparedModeloEditOperand:
        # A fault of the operand is a validator's message and never the operand ithost.
        with _refusing_what_its_readers_refuse(), host.governed():
            return prepare_modelo_edit_operand(
                definition_id=definition_id,
                profile_id=host.custody.identity.binding.profile_id,
                subject_ref=subject_ref,
                input_json=input_json,
                authority=host.pinned(),
            )

    with refusing_unexpected_faults_before_admission(definition_id):
        prepared = await await_cancellation_complete(
            asyncio.to_thread(prepare), task_name="profile-financial-input-prepare"
        )
    input_json = ""

    async def transfer() -> OperationSubmission:
        try:
            submitted = await host.submit(
                session_id=session_id,
                frontend=frontend,
                request=OperationRequest(
                    definition_id=definition_id,
                    subject_ref=subject_ref,
                    payload=prepared.request,
                    idempotency_key=None,
                ),
            )
            operand = prepared.operand
            if operand is None:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
            supervisor = host.composed().submission.supervisor
            try:
                await supervisor.bind_typed_financial_operand(submitted.receipt.operation_id, operand)
            except OperationFinancialOperandRefusedError as refused:
                await supervisor.refuse_unstarted_financial_input(submitted.receipt.operation_id)
                faults = (registered_error_fault(refused),)
                raise AutomationCustodyError(AutomationCustodyCode.INVALID, request_faults=faults) from None
            finally:
                del operand
            return submitted
        finally:
            prepared.release()

    return await await_cancellation_complete(transfer(), task_name="profile-financial-operand-admission")


async def submit_payload(
    host: ProfileWorkerOperationHost,
    *,
    session_id: UUID,
    frontend: OperationFrontendProjection,
    definition_id: str,
    subject_ref: str,
    payload_json: str,
    idempotency_key: str | None = None,
    omit_failure_detail: bool = False,
) -> OperationSubmission:
    """Decode through the exact registered model after exact-profile custody."""

    def decode() -> BaseModel:
        # Custody and a registered model's validators both run here, never on the service loop.
        contract = host.contract(session_id, definition_id)
        execution = host.execution
        if execution is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        if omit_failure_detail:
            from cadrumo.application.invoices.catalogue_update_operation import (
                INVOICE_UPDATE_OPERATION_DEFINITION_ID,
                InvoiceUpdateRequest,
            )

            if (
                definition_id != INVOICE_UPDATE_OPERATION_DEFINITION_ID
                or idempotency_key is not None
                or contract.request_storage is not OperationRequestStoragePolicy.SECURE_REFERENCE
                or contract.request_schema.schema_id != f"{INVOICE_UPDATE_OPERATION_DEFINITION_ID}.request"
                or contract.request_schema.schema_version != 1
                or execution.registry.lookup(definition_id).request_type is not InvoiceUpdateRequest
            ):
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        with _refusing_what_its_readers_refuse(omit_failure_detail=omit_failure_detail), host.governed():
            payload = execution.registry.decode_request_payload(definition_id, payload_json)
            try:
                return validate_governed_model(payload, authority=host.pinned())
            except (ValidationError, CadrumoError):
                raise
            except ValueError as refused:
                # A governed validator refuses as a model validator does, so its message reaches an ordinary caller.
                detail: InitErrorDetails = {"type": "value_error", "loc": (), "input": None, "ctx": {"error": refused}}
                raise ValidationError.from_exception_data(type(payload).__name__, [detail]) from None

    with refusing_unexpected_faults_before_admission(definition_id):
        await host.composed_off_loop()
        payload = await await_cancellation_complete(asyncio.to_thread(decode), task_name="profile-payload-decode")
    with _refusing_what_its_readers_refuse(omit_failure_detail=True) if omit_failure_detail else nullcontext():
        return await host.submit(
            session_id=session_id,
            frontend=frontend,
            request=OperationRequest(
                definition_id=definition_id,
                subject_ref=subject_ref,
                payload=payload,
                idempotency_key=idempotency_key,
                omit_failure_detail=omit_failure_detail,
            ),
        )
