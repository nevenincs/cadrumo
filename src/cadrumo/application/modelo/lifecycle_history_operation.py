"""Registered, exact-profile read of one modelo's event history, a page at a time, newest recorded first."""

from __future__ import annotations

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.filing_year import FourDigitYear
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.period import Period, PeriodError
from ..bucket_event_projection import BucketEventProjection
from ..operations.access_resolution import (
    ADMISSION_REPLAY_ACTIONS,
    LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access_profile,
    require_admitted_submission,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.page_contract import PageRequest, PageResult
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .history import read_modelo_lifecycle_history_page
from .history_ports import ModeloHistoryPortsFactory

MODELO_HISTORY_OPERATION_DEFINITION_ID = "modelo.history"


class ModeloHistoryOperationRequest(CredentialFreeOperationRequest, PageRequest):
    """Address one modelo in a bound profile, optionally refining its history, and the page asked for.

    ``cursor`` is the ``next_cursor`` of the page before; it continues only a
    read of the same modelo, year and period.
    """

    profile_id: UUID
    modelo: str = Field(min_length=1, max_length=16)
    year: FourDigitYear | None = None
    period: str | None = Field(default=None, min_length=1, max_length=32)


class ModeloHistoryOperationProjection(PageResult[BucketEventProjection]):
    """One page of the modelo's events, newest recorded first, with every canonical field and payload detail."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    modelo: str = Field(min_length=1, max_length=16)
    year: FourDigitYear | None = None
    period: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def _bound_history_page(self) -> Self:
        if any(event.bucket_id != self.profile_id for event in self.items):
            raise ValueError("modelo history profile mismatch")
        if len({event.event_id for event in self.items}) != len(self.items):
            raise ValueError("modelo history repeats an event")
        return self


class ModeloHistoryExecutor:
    """Capture the canonical event read under the retained authority pin."""

    def __init__(self, factory: ModeloHistoryPortsFactory) -> None:
        """Retain only the outer profile-bound history factory."""
        self._factory = factory

    async def execute(
        self, request: OperationRequest[ModeloHistoryOperationRequest], context: OperationExecutorContext
    ) -> str:
        """Capture one page of the filtered event history without a repository write."""
        payload = request.payload
        if request.definition_id != MODELO_HISTORY_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(MODELO_HISTORY_OPERATION_DEFINITION_ID)

        def read() -> ModeloHistoryOperationProjection:
            ports = self._factory(bucket_id=str(payload.profile_id), operation=context.authority_operation)
            for repository in (
                ports.work_unit_repository,
                ports.calculation_repository,
                ports.verification_repository,
                ports.filing_repository,
            ):
                if repository.bucket_id != str(payload.profile_id):
                    raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            history = read_modelo_lifecycle_history_page(
                payload.modelo,
                filing_year=payload.year,
                period=payload.period,
                ports=ports,
                page=PageRequest(limit=payload.limit, cursor=payload.cursor),
                operation=MODELO_HISTORY_OPERATION_DEFINITION_ID,
                profile_id=payload.profile_id,
            )
            return ModeloHistoryOperationProjection(
                profile_id=payload.profile_id,
                modelo=str(history.modelo),
                year=history.filing_year,
                period=history.period,
                items=tuple(BucketEventProjection.from_event(event) for event in history.events),
                next_cursor=history.next_cursor,
            )

        return await capture_read_result(context, read, task_name="modelo-lifecycle-history")


def build_modelo_history_definition(factory: ModeloHistoryPortsFactory) -> OperationDefinition:
    """Declare a recorded, encrypted, nonmutating modelo history read."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_HISTORY_OPERATION_DEFINITION_ID,
        request_type=ModeloHistoryOperationRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloHistoryOperationProjection,
        executor_type=ModeloHistoryExecutor,
        build=lambda: ModeloHistoryExecutor(factory),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def _validated_history_access_payload(
    request: OperationRequest[BaseModel], context: OperationAccessContext
) -> ModeloHistoryOperationRequest:
    return require_access_request_profile_payload(
        request,
        definition_id=MODELO_HISTORY_OPERATION_DEFINITION_ID,
        payload_type=ModeloHistoryOperationRequest,
        access_profile_id=context.profile_id,
    )


def _resolve_history_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    payload = _validated_history_access_payload(request, context)
    admitted = context.admitted_request
    if admitted is not None and context.action in ADMISSION_REPLAY_ACTIONS:
        require_admitted_submission(admitted, profile_id=context.profile_id, definition_id=request.definition_id)
        periods, independent = admitted.periods, admitted.period_independent
    else:
        if context.authority_operation is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        periods, independent = frozenset[Period](), True
        if payload.year is not None and payload.period is not None:
            try:
                periods = frozenset({Period.from_year_and_code(payload.year, payload.period)})
            except PeriodError:
                # Censo lifecycle selectors such as ``alta`` are valid
                # history filters, yet do not identify a filing period.
                pass
            else:
                independent = False
    return bind_operation_access_profile(
        context,
        LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS
        if independent
        else LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
        profile_id=context.profile_id,
        definition_id=request.definition_id,
        periods=periods,
    )


def build_modelo_history_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Require exact profile and truthful period scope through every release."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloHistoryOperationProjection,
        access_resolver=_resolve_history_access,
    )
