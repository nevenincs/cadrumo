"""Registered act of finishing a profile creation the automatic recovery left unresolved.

A crash between publishing a new profile's capsule and writing its receipt is
settled at the next sign-in, but only while the selection is still the one the
create captured: recovery never replaces a selection someone changed since.
Such a create stays unresolved and the profile listing says so.

This operation is the operator's answer. Running it is choosing the profile, so
it finishes the create through the create's own contract: it observes the
current selection, whatever it names, and the custody service swaps it for this
profile and writes the normal receipt. A selection changed between that
observation and the swap is refused, never replaced. It runs in the profile's
own worker, so the operator has signed in to exactly that profile.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.time.clock import now
from ..operations.access_resolution import (
    HUMAN_SINGLE_RUN_COMMITTING_PERIOD_INDEPENDENT_DEFINITION_RESULT_PROFILE_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access_profile,
    require_declared_action,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_STORED_UPDATE_CAPABILITIES
from ..operations.models import OperationRequest, OperationTerminalReceipt, require_terminal_receipt_match
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1, OperationReconciliationPolicy
from ..operations.subject_reference import OperationSubjectReferenceV1
from .access_errors import ProfileAccessRefusedError
from .custody_service import (
    ProfileCreationNotUnresolvedError,
    ProfileCreationSelectionChangedError,
    ProfileCustodyTransactionService,
)
from .custody_transactions import ProfileCustodyTransactionOperation, ProfileCustodyTransactionReceipt
from .profile_pointer import observe_active_profile_pointer

CREATION_FINISH_OPERATION_DEFINITION_ID = "user-profile.creation.finish"
CREATION_FINISH_PHASE_EXECUTE = "user-profile.creation.finish.execute"
CREATION_FINISH_PHASE_SETTLEMENT = "user-profile.creation.finish.settlement"


class CreationFinishRequest(BaseModel):
    """The exact profile whose unresolved creation the operator finishes."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID


class CreationFinishResult(BaseModel):
    """The finished create: the profile is selected and its receipt is written."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    publication_unconfirmed: bool
    """The capsule is saved, but the disk has not yet confirmed the save is durable."""


class CreationFinishProjection(CreationFinishResult):
    """The receipt-validated public outcome ``config profile finish-create`` reports."""


def finish_profile_creation(profile_id: UUID) -> ProfileCustodyTransactionReceipt:
    """Observe the current selection and finish the profile's create from it."""
    service = ProfileCustodyTransactionService()
    return service.finish_unresolved_create(profile_id, observed_pointer=observe_active_profile_pointer())


def _validated_outcome(receipt: object, *, profile_id: UUID) -> CreationFinishResult:
    """Hold the custody receipt to this profile's create before the outcome is recorded."""
    if (
        type(receipt) is not ProfileCustodyTransactionReceipt
        or receipt.profile_id != profile_id
        or receipt.operation is not ProfileCustodyTransactionOperation.CREATE
        or receipt.pointer_published is not True
    ):
        raise ValueError("finishing the profile creation returned an invalid receipt")
    return CreationFinishResult(
        profile_id=profile_id,
        publication_unconfirmed=receipt.publication_unconfirmed,
    )


class CreationFinishExecutor:
    """Finish the bound profile's unresolved create under COMMIT authority."""

    async def execute(self, request: OperationRequest[CreationFinishRequest], context: OperationExecutorContext) -> str:
        """Select the profile, write the create's receipt, and store the outcome."""
        payload = request.payload
        if (
            type(payload) is not CreationFinishRequest
            or request.definition_id != CREATION_FINISH_OPERATION_DEFINITION_ID
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(CREATION_FINISH_PHASE_EXECUTE)

        async def publish() -> str:
            async with context.cancellation.irreversible_section():
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    receipt = await asyncio.to_thread(finish_profile_creation, payload.profile_id)
                except (ProfileCreationNotUnresolvedError, ProfileCreationSelectionChangedError):
                    # Both are refused before the selection moves or a receipt is
                    # written, so the profile is exactly as the operator found it.
                    await context.events.effect(OperationEffect.NONE)
                    raise
                result = _validated_outcome(receipt, profile_id=payload.profile_id)
                await context.events.effect(OperationEffect.UPDATED)
                await context.events.phase(CREATION_FINISH_PHASE_SETTLEMENT)
                return await context.operands.put(result, written_at=now())

        return await await_cancellation_complete(publish(), task_name="profile-creation-finish")


def resolve_creation_finish_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Resolve exact-profile human actions and output; the frontend decides nothing."""
    payload = require_access_request_profile_payload(
        request,
        definition_id=CREATION_FINISH_OPERATION_DEFINITION_ID,
        payload_type=CreationFinishRequest,
        access_profile_id=context.profile_id,
    )
    access_profile = HUMAN_SINGLE_RUN_COMMITTING_PERIOD_INDEPENDENT_DEFINITION_RESULT_PROFILE_VALUES_ACCESS
    require_declared_action(context, actions=access_profile.actions)
    return bind_operation_access_profile(
        context, access_profile, profile_id=payload.profile_id, definition_id=request.definition_id, periods=frozenset()
    )


def project_creation_finish_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> CreationFinishProjection:
    """Release the outcome only against the successful receipt of its own profile and effect."""
    message = "finished profile creation contradicts its terminal receipt"
    if type(result) is not CreationFinishResult:
        raise ValueError(message)
    require_terminal_receipt_match(
        receipt,
        definition_id=CREATION_FINISH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(result.profile_id)),
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.UPDATED,
        message=message,
    )
    return CreationFinishProjection.model_validate_json(result.model_dump_json(), strict=True)


def build_creation_finish_definition() -> OperationDefinition:
    """Declare the operator's act of finishing an unresolved create and its one permitted effect."""
    return OperationDefinition(
        person_act=OperationPersonAct.PERSONS,
        definition_id=CREATION_FINISH_OPERATION_DEFINITION_ID,
        request_type=CreationFinishRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=CreationFinishResult,
        executor_factory=OperationExecutorFactory(
            request_type=CreationFinishRequest,
            executor_type=CreationFinishExecutor,
            build=CreationFinishExecutor,
        ),
        phase_codes=(CREATION_FINISH_PHASE_EXECUTE, CREATION_FINISH_PHASE_SETTLEMENT),
        interaction_kinds=frozenset(),
        capabilities=RECORDED_IDEMPOTENT_SECURE_STORED_UPDATE_CAPABILITIES,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
        # A profile with nothing to finish and a selection that changed are told
        # apart by their catalogue keys, which carry no private context.
        public_error_detail=True,
    )


def build_creation_finish_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind the request and result schemas, the projector and the access resolver."""
    if definition.definition_id != CREATION_FINISH_OPERATION_DEFINITION_ID:
        raise ValueError("unexpected profile creation finish definition")
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=CreationFinishProjection,
        result_projector=project_creation_finish_result,
        access_resolver=resolve_creation_finish_access,
    )


def creation_finish_operation() -> tuple[OperationDefinition, OperationPublicDefinitionRegistrationV1]:
    """Compose the definition and its public registration for an operation registry."""
    definition = build_creation_finish_definition()
    return definition, build_creation_finish_registration(definition)


__all__ = [
    "CREATION_FINISH_OPERATION_DEFINITION_ID",
    "CreationFinishExecutor",
    "CreationFinishProjection",
    "CreationFinishRequest",
    "CreationFinishResult",
    "build_creation_finish_definition",
    "build_creation_finish_registration",
    "creation_finish_operation",
    "finish_profile_creation",
    "project_creation_finish_result",
    "resolve_creation_finish_access",
]
