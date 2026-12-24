"""Prepare an exact-profile censal review without contacting AEAT."""

from __future__ import annotations

import asyncio
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import Availability
from cadrumo_client.contracts.projection_pages import PROJECTION_RESULT_MAX_BYTES

from ...core.async_cleanup import await_cancellation_complete
from ...core.hashing import canonical_json_bytes
from ...core.logging import get_logger
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect
from ...core.time.clock import now
from ..operations.access_resolution import (
    OPERATION_LIFECYCLE_ACTIONS,
    OperationAccessContext,
    ResolvedOperationAccess,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
)
from ..operations.second_process_read import reads_in_serving_process
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..persistence_errors import PersistenceDegradationError
from .access_errors import ProfileAccessRefusedError
from .censal_access import bind_whole_profile_censal_access
from .censal_observation import CensalObservation
from .censal_operation import CensalOperationRequest, build_censal_operation_request
from .censal_readback import CensalObservationReader
from .censo_sync import CENSAL_ADOPTABLE_PATHS
from .profile_record_repository import ProfileRecordRepository
from .projections import record_to_effective_facts

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

_LOGGER = get_logger(__name__)

CENSAL_PREPARE_OPERATION_DEFINITION_ID = "user-profile.censo-prepare"
CENSAL_PREPARE_PHASE_READ = "user-profile.censo-prepare.read"
MAX_CENSAL_PREPARE_VALUE_LENGTH = 4_096

_BoundedEffectiveValue = Annotated[str, Field(max_length=MAX_CENSAL_PREPARE_VALUE_LENGTH)]
_CensalPath = Annotated[str, Field(min_length=1, max_length=256)]


class CensalPrepareOperationRequest(CredentialFreeOperationRequest):
    """Select one profile for a credential-free local preparation read."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    request_version: Literal[1] = 1
    profile_id: UUID


class CensalPrepareFieldState(StrEnum):
    """Distinguish absent, present, and explicitly cleared effective facts."""

    UNSET = "unset"
    VALUE = "value"
    CLEARED = "cleared"


class CensalPrepareFieldProjection(BaseModel):
    """One adoptable field's minimal effective state, without provenance."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    path: _CensalPath
    state: CensalPrepareFieldState
    effective_value: _BoundedEffectiveValue | None = None

    @model_validator(mode="after")
    def _validate_state_value(self) -> Self:
        if (self.state is CensalPrepareFieldState.VALUE) != (self.effective_value is not None):
            raise ValueError("censal field state and effective value disagree")
        if self.path not in CENSAL_ADOPTABLE_PATHS:
            raise ValueError("censal preparation may expose only canonical adoptable paths")
        return self


class CensalStoredObservationState(StrEnum):
    """Whether the profile's stored census can be offered, telling none from one that cannot be read."""

    NONE = "none"
    STORED = "stored"
    UNREADABLE = "unreadable"


class CensalPrepareOperationProjection(BaseModel):
    """Bounded public preparation data for one exact profile revision."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    response_version: Literal[1] = 1
    profile_id: UUID
    operation_request: CensalOperationRequest
    effective_fields: tuple[CensalPrepareFieldProjection, ...]
    observation_state: CensalStoredObservationState = CensalStoredObservationState.NONE
    observation: CensalObservation | None = None

    @model_validator(mode="after")
    def _validate_observation_state(self) -> Self:
        if (self.observation_state is CensalStoredObservationState.STORED) != (self.observation is not None):
            raise ValueError("the stored census state and its observation disagree")
        return self

    @model_validator(mode="after")
    def _validate_exact_profile_and_order(self) -> Self:
        if self.operation_request.baseline.profile_id != str(self.profile_id):
            raise ValueError("censal preparation request belongs to another profile")
        if tuple(item.path for item in self.effective_fields) != CENSAL_ADOPTABLE_PATHS:
            raise ValueError("censal preparation fields are not in canonical adoptable-path order")
        return self


def _prepare_exact_profile(
    profile_id: UUID,
    *,
    authority_operation: PinnedAuthorityOperation,
) -> CensalPrepareOperationProjection:
    """Load one authenticated record and project only censal preparation data."""
    profile_id_text = str(profile_id)
    profile_decode_context = authority_operation.profile_decode_context()
    record = ProfileRecordRepository.for_current_session(
        profile_id_text,
        profile_decode_context=profile_decode_context,
    ).load(profile_id_text)
    if record.profile_id != profile_id_text:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)

    effective = record_to_effective_facts(record)
    effective_fields: list[CensalPrepareFieldProjection] = []
    for path in CENSAL_ADOPTABLE_PATHS:
        current = effective.get(path)
        if current is None:
            field = CensalPrepareFieldProjection(path=path, state=CensalPrepareFieldState.UNSET)
        elif current.value is None:
            field = CensalPrepareFieldProjection(path=path, state=CensalPrepareFieldState.CLEARED)
        else:
            if len(current.value) > MAX_CENSAL_PREPARE_VALUE_LENGTH:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            field = CensalPrepareFieldProjection(
                path=path,
                state=CensalPrepareFieldState.VALUE,
                effective_value=current.value,
            )
        effective_fields.append(field)

    projection = CensalPrepareOperationProjection(
        profile_id=profile_id,
        operation_request=build_censal_operation_request(record),
        effective_fields=tuple(effective_fields),
    )
    if len(canonical_json_bytes(projection.model_dump(mode="json"))) > PROJECTION_RESULT_MAX_BYTES:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    return projection


# Its census readback opens the operation journal, whose index upkeep belongs to the process that writes it.
@reads_in_serving_process
class CensalPrepareOperationExecutor:
    """Read the current profile record and publish its bounded preparation."""

    def __init__(self, observation_reader: CensalObservationReader | None = None) -> None:
        """Bind the existing capture-history reader when composed by the runtime."""
        self._observation_reader = observation_reader

    async def execute(
        self,
        request: OperationRequest[CensalPrepareOperationRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Prepare the canonical review request without provider access or writes."""
        payload = request.payload
        if request.definition_id != CENSAL_PREPARE_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)

        await context.events.phase(CENSAL_PREPARE_PHASE_READ)
        projection = await asyncio.to_thread(
            _prepare_exact_profile,
            payload.profile_id,
            authority_operation=context.authority_operation,
        )
        if self._observation_reader is not None:
            try:
                observation = await self._observation_reader(payload.profile_id)
            except PersistenceDegradationError as error:
                # The preparation then offers no stored read to adopt, and a fresh AEAT read stays open.
                _LOGGER.warning("censal preparation without its stored observation: %s", error)
                observation, state = None, CensalStoredObservationState.UNREADABLE
            else:
                state = (
                    CensalStoredObservationState.NONE if observation is None else CensalStoredObservationState.STORED
                )
            projection = projection.model_copy(update={"observation": observation, "observation_state": state})
        if len(canonical_json_bytes(projection.model_dump(mode="json"))) > PROJECTION_RESULT_MAX_BYTES:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)

        async def capture() -> str:
            reference = await context.operands.put(projection, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            return reference

        return await await_cancellation_complete(capture(), task_name="censal-prepare-operation")


def resolve_censal_prepare_operation_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Resolve a period-independent, exact-profile read with no provider."""
    require_access_request_profile_payload(
        request,
        definition_id=CENSAL_PREPARE_OPERATION_DEFINITION_ID,
        payload_type=CensalPrepareOperationRequest,
        access_profile_id=context.profile_id,
    )
    return bind_whole_profile_censal_access(
        request, context, actions=OPERATION_LIFECYCLE_ACTIONS, provider=Availability.NOT_REQUIRED
    )


def build_censal_prepare_operation_definition(
    observation_reader: CensalObservationReader | None = None,
) -> OperationDefinition:
    """Declare the recorded, credential-free, nonmutating preparation read."""
    return OperationDefinition(
        person_act=OperationPersonAct.NONE,
        definition_id=CENSAL_PREPARE_OPERATION_DEFINITION_ID,
        request_type=CensalPrepareOperationRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=CensalPrepareOperationProjection,
        executor_factory=OperationExecutorFactory(
            request_type=CensalPrepareOperationRequest,
            executor_type=CensalPrepareOperationExecutor,
            build=lambda: CensalPrepareOperationExecutor(observation_reader),
        ),
        phase_codes=(CENSAL_PREPARE_PHASE_READ,),
        interaction_kinds=frozenset(),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
    )


def build_censal_prepare_operation_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the credential-free request and exact-profile result schemas."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=CensalPrepareOperationProjection,
        access_resolver=resolve_censal_prepare_operation_access,
    )


__all__ = [
    "CENSAL_PREPARE_OPERATION_DEFINITION_ID",
    "MAX_CENSAL_PREPARE_VALUE_LENGTH",
    "CensalPrepareFieldProjection",
    "CensalPrepareFieldState",
    "CensalPrepareOperationExecutor",
    "CensalPrepareOperationProjection",
    "CensalPrepareOperationRequest",
    "CensalStoredObservationState",
    "build_censal_prepare_operation_definition",
    "build_censal_prepare_operation_registration",
    "resolve_censal_prepare_operation_access",
]
