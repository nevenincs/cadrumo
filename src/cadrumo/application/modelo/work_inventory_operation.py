"""Recorded, exact-profile discovery of canonical Modelo work units."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.modelos.work_unit import WorkUnitState
from ..operations.access_resolution import (
    LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_replayed_period_independent_access,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .metadata_projection import ModeloWorkMetadataSnapshot
from .stale_filing_query import ModeloStaleFilingV1
from .work_lifecycle import list_work_units
from .work_lifecycle_ports import ActiveWorkLifecyclePortsFactory

MODELO_WORK_LIST_OPERATION_DEFINITION_ID = "modelo.work.list"

type StaleFilingsReader = Callable[[str, PinnedAuthorityOperation], tuple[ModeloStaleFilingV1, ...]]
"""Read one profile's finalized declarations that no longer match their sources."""


class ModeloWorkListRequest(CredentialFreeOperationRequest):
    """Select complete work inventory under one immutable profile identity."""

    profile_id: UUID
    include_discarded: bool = False
    #: Compare every finalized declaration with the ledger, register and invoices it was worked out from.
    include_stale_filings: bool = False


class ModeloWorkListProjection(BaseModel):
    """One complete encrypted snapshot of canonical work metadata."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    include_discarded: bool
    units: tuple[ModeloWorkMetadataSnapshot, ...]
    #: The finalized declarations that no longer match their sources; ``None`` when the comparison was not asked for.
    stale_filings: tuple[ModeloStaleFilingV1, ...] | None = None

    @model_validator(mode="after")
    def _exact_rows(self) -> Self:
        if len({row.work_unit_id for row in self.units}) != len(self.units):
            raise ValueError("work inventory repeats an identity")
        if any(row.bucket_id != str(self.profile_id) for row in self.units):
            raise ValueError("work inventory contains another profile")
        if not self.include_discarded and any(row.state is not WorkUnitState.BORRADOR for row in self.units):
            raise ValueError("work inventory contains hidden discarded work")
        return self


class ModeloWorkListExecutor:
    """Capture the lifecycle reader's complete order inside profile custody."""

    def __init__(self, factory: ActiveWorkLifecyclePortsFactory, stale_filings: StaleFilingsReader) -> None:
        """Retain the composition-owned exact-profile work repository factory and stale-filing read."""
        self._factory = factory
        self._stale_filings = stale_filings

    async def execute(self, request: OperationRequest[ModeloWorkListRequest], context: OperationExecutorContext) -> str:
        """Store one encrypted inventory without writing domain state."""
        payload = request.payload
        profile_id = str(payload.profile_id)
        if request.definition_id != MODELO_WORK_LIST_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(MODELO_WORK_LIST_OPERATION_DEFINITION_ID)

        def read() -> ModeloWorkListProjection:
            ports = self._factory()
            if ports.work_unit_repository.bucket_id != profile_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            units = list_work_units(
                bucket_id=profile_id,
                include_discarded=payload.include_discarded,
                ports=ports,
            )
            if any(unit.bucket_id != profile_id for unit in units):
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            return ModeloWorkListProjection(
                profile_id=payload.profile_id,
                include_discarded=payload.include_discarded,
                units=tuple(ModeloWorkMetadataSnapshot.from_work_unit(unit) for unit in units),
                stale_filings=(
                    self._stale_filings(profile_id, context.authority_operation)
                    if payload.include_stale_filings
                    else None
                ),
            )

        return await capture_read_result(context, read, task_name="modelo-work-list")


def build_modelo_work_list_definition(
    factory: ActiveWorkLifecyclePortsFactory, stale_filings: StaleFilingsReader
) -> OperationDefinition:
    """Declare one credential-free request with an encrypted result."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_WORK_LIST_OPERATION_DEFINITION_ID,
        request_type=ModeloWorkListRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloWorkListProjection,
        executor_type=ModeloWorkListExecutor,
        build=lambda: ModeloWorkListExecutor(factory, stale_filings),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def build_modelo_work_list_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Require unrestricted whole-profile consent for work discovery."""

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        require_access_request_profile_payload(
            request,
            definition_id=definition.definition_id,
            payload_type=ModeloWorkListRequest,
            access_profile_id=context.profile_id,
        )
        return bind_replayed_period_independent_access(
            context, LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS, definition_id=request.definition_id
        )

    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloWorkListProjection,
        access_resolver=resolve,
    )
