"""Human-only registered read of Home: the workbench generation's Home zone, read on its own.

Home shows declarations, the agenda, the ledger's counts and the work to do
next. The full generation also projects the Ledger workspace rows, the Modelo
workspaces and AEAT Sync, none of which Home shows; this read captures only
what Home renders, through the same read door, sources and currentness checks,
and returns the same Home state the generation carries.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from functools import cache
from typing import Self
from uuid import UUID

from pydantic import BaseModel, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import Availability, DisclosureCategory
from cadrumo_client.contracts.projection_pages import PROJECTION_DOCUMENT_MAX_BYTES

from ..core.async_cleanup import await_cancellation_complete
from ..core.errors.hierarchy import pydantic_validation_boundary
from ..core.external_constants import OutputLanguage
from ..core.hashing import canonical_json_bytes
from ..core.models import STRICT_FROZEN_CONFIG
from ..core.operations import OperationEffect, profile_operation_subject
from ..core.time.clock import now
from ..core.time.utc import validate_utc_aware
from ..core.type_guards import is_object_tuple
from .operations.access_resolution import (
    COMMITTING_OPERATION_LIFECYCLE_ACTIONS,
    OBSERVATION_DISCLOSING_ACTIONS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access,
    operation_disclosures,
)
from .operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from .operations.frontend_requests import OperationResultProjectionSuccessV1
from .operations.models import CredentialFreeOperationRequest, OperationIdentity, OperationRequest
from .operations.operation_definition import OperationDefinition, OperationExecutorFactory
from .operations.owner import OperationExecutorContext
from .operations.person_act_declaration import OperationPersonAct
from .operations.public_mirror import project_public_mirror, restore_public_mirror
from .operations.registry import (
    OperationPublicDefinitionContractV1,
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
)
from .operations.subject_reference import OperationSubjectReferenceV1
from .operator_actions.models import PreconditionVerdict
from .overview.home import HomeProjectionV1
from .user_profile.access_errors import ProfileAccessRefusedError
from .workbench_generation_contracts import WorkbenchGenerationProjectionResultV1
from .workbench_generation_identity import WORKBENCH_HOME_OPERATION_DEFINITION_ID
from .workbench_generation_projection import served_workbench_verdict
from .workbench_generation_public_contracts import PublicHomeGenerationStateV1

_PHASE = WORKBENCH_HOME_OPERATION_DEFINITION_ID + ".execute"

#: The canonical Home state the generation's ``home`` projects from, as its public mirror's source.
HOME_CANONICAL_RESULT = WorkbenchGenerationProjectionResultV1[HomeProjectionV1]

type HomeGenerationState = WorkbenchGenerationProjectionResultV1[HomeProjectionV1]
"""Home's state as the generation carries it: availability, observed time, refusal and projection."""


class WorkbenchHomeOperationRequest(CredentialFreeOperationRequest):
    """Exact profile and output language; no session or custody material."""

    profile_id: UUID
    output_language: OutputLanguage


class WorkbenchHomeOperationProjection(BaseModel):
    """Public exact-profile envelope around one Home state, the generation's own ``home`` shape."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    home: PublicHomeGenerationStateV1

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_utc_instants(self) -> Self:
        """Retain the canonical UTC-only boundary after primitive projection."""

        def inspect(value: object) -> None:
            if isinstance(value, datetime):
                validate_utc_aware(value)
            elif isinstance(value, BaseModel):
                for field_name in type(value).model_fields:
                    inspect(getattr(value, field_name))
            elif is_object_tuple(value):
                for item in value:
                    inspect(item)

        inspect(self.home)
        return self


#: The outer reader receives only the invocation identity, never the executor's
#: supervisor-owned capabilities.
type WorkbenchHomeReader = Callable[[OperationIdentity, WorkbenchHomeOperationRequest], Awaitable[HomeGenerationState]]


def project_workbench_home(profile_id: UUID, home: HomeGenerationState) -> WorkbenchHomeOperationProjection:
    """Project one Home state publicly, as the generation projects its ``home``, and prove it restores unchanged."""
    served: Mapping[type[BaseModel], Callable[[BaseModel], BaseModel]] = {PreconditionVerdict: served_workbench_verdict}
    public = project_public_mirror(home, HOME_CANONICAL_RESULT, PublicHomeGenerationStateV1, served=served)
    if not isinstance(public, PublicHomeGenerationStateV1):
        raise TypeError("Home public projection failed")
    restored = restore_public_mirror(public, HOME_CANONICAL_RESULT, PublicHomeGenerationStateV1)
    if project_public_mirror(restored, HOME_CANONICAL_RESULT, PublicHomeGenerationStateV1, served=served) != public:
        raise ValueError("Home public projection changed canonical meaning")
    return WorkbenchHomeOperationProjection(profile_id=profile_id, home=public)


class WorkbenchHomeExecutor:
    """Capture one Home under the canonical operation owner."""

    def __init__(self, reader: WorkbenchHomeReader | None) -> None:
        """Retain only the composed reader capability."""
        self.reader = reader

    async def execute(
        self,
        request: OperationRequest[WorkbenchHomeOperationRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Own the read, encrypted result and NONE effect through cancellation."""
        if (
            request.definition_id != WORKBENCH_HOME_OPERATION_DEFINITION_ID
            or request.subject_ref != profile_operation_subject(str(request.payload.profile_id))
            or context.identity.subject_ref != request.subject_ref
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        reader = self.reader
        if reader is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        await context.events.phase(_PHASE)

        async def capture() -> str:
            home = await reader(context.identity, request.payload)
            if not isinstance(home, WorkbenchGenerationProjectionResultV1) or (
                home.projection is not None and type(home.projection) is not HomeProjectionV1
            ):
                raise TypeError("Home reader returned an invalid state")
            projection = project_workbench_home(request.payload.profile_id, home)
            require_pageable_home(projection)
            result_ref = await context.operands.put(projection, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            return result_ref

        return await await_cancellation_complete(capture(), task_name="workbench-home-capture")


@cache
def _result_contract() -> OperationPublicDefinitionContractV1:
    definition = build_workbench_home_operation_definition()
    return build_workbench_home_operation_registration(definition).contract


def require_pageable_home(projection: WorkbenchHomeOperationProjection) -> None:
    """Reject a result that the canonical paged release cannot return."""
    contract = _result_contract()
    if contract.result_schema is None:
        raise TypeError("Home result schema is unavailable")
    document = OperationResultProjectionSuccessV1[WorkbenchHomeOperationProjection](
        result_schema=contract.result_schema,
        definition_contract_digest=contract.definition_contract_digest,
        projection=projection,
    ).model_dump(mode="json", serialize_as_any=True)
    if len(canonical_json_bytes(document)) > PROJECTION_DOCUMENT_MAX_BYTES:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)


def build_workbench_home_operation_definition(reader: WorkbenchHomeReader | None = None) -> OperationDefinition:
    """Enroll one recorded, read-only Home read with a real composed reader."""
    return OperationDefinition(
        person_act=OperationPersonAct.NONE,
        definition_id=WORKBENCH_HOME_OPERATION_DEFINITION_ID,
        request_type=WorkbenchHomeOperationRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=WorkbenchHomeOperationProjection,
        executor_factory=OperationExecutorFactory(
            request_type=WorkbenchHomeOperationRequest,
            executor_type=WorkbenchHomeExecutor,
            build=lambda: WorkbenchHomeExecutor(reader),
        ),
        phase_codes=(_PHASE,),
        interaction_kinds=frozenset(),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
    )


def build_workbench_home_operation_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Expose the exact request and Home state through canonical schemas."""
    if definition.definition_id != WORKBENCH_HOME_OPERATION_DEFINITION_ID:
        raise ValueError("wrong workbench Home definition")
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=WorkbenchHomeOperationProjection,
        access_resolver=resolve_workbench_home_access,
    )


def resolve_workbench_home_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require a live human session's authority for both profile and tax values, as the generation does."""
    payload = request.payload
    if type(payload) is not WorkbenchHomeOperationRequest:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    if (
        request.definition_id != WORKBENCH_HOME_OPERATION_DEFINITION_ID
        or payload.profile_id != context.profile_id
        or request.subject_ref != profile_operation_subject(str(payload.profile_id))
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    disclosures = operation_disclosures(
        context,
        observed_by=OBSERVATION_DISCLOSING_ACTIONS,
        result_categories=frozenset({DisclosureCategory.PROFILE_VALUES, DisclosureCategory.TAX_VALUES}),
        result_schema_id=None,
    )
    return bind_operation_access(
        context,
        profile_id=payload.profile_id,
        definition_id=request.definition_id,
        actions=COMMITTING_OPERATION_LIFECYCLE_ACTIONS,
        disclosures=disclosures,
        periods=frozenset(),
        period_independent=True,
        requires_all_periods=False,
        requires_human=True,
        provider=Availability.NOT_REQUIRED,
    )


__all__ = [
    "HOME_CANONICAL_RESULT",
    "HomeGenerationState",
    "WorkbenchHomeExecutor",
    "WorkbenchHomeOperationProjection",
    "WorkbenchHomeOperationRequest",
    "WorkbenchHomeReader",
    "build_workbench_home_operation_definition",
    "build_workbench_home_operation_registration",
    "project_workbench_home",
    "require_pageable_home",
    "resolve_workbench_home_access",
]
