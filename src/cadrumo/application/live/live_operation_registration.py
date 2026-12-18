"""Declaration contract shared by registered live AEAT operations.

Every live operation is recorded, has no interactive prompts, interrupts on
reconciliation and is offered on every frontend. A capture that persists what
it read takes a fresh COMMIT fence for those local writes.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel

from ...core.auth_provider import AuthProviderKind
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.operator_progress import AEAT_SIGN_IN_PHASE_CODE
from ..operations.capabilities import OperationCapabilities
from ..operations.models import (
    OperationTerminalReceipt,
    require_succeeded_receipt_references,
    require_terminal_receipt_match,
    require_terminal_receipt_match_any_effect,
)
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationReconciliationPolicy
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..operator_actions.models import ActionReference


def build_live_operation_definition[ExecutorT](
    *,
    definition_id: str,
    request_type: type[BaseModel],
    result_type: type[BaseModel],
    executor_type: type[ExecutorT],
    build: Callable[[], ExecutorT],
    phase_codes: tuple[str, ...],
    capabilities: OperationCapabilities,
    person_act: OperationPersonAct,
    signs_in_to_aeat: bool,
    action_reference: ActionReference | None = None,
) -> OperationDefinition:
    """Declare one non-interactive live operation offered on every frontend.

    ``signs_in_to_aeat`` says whether a run reads AEAT through the profile's
    session. Such a run reuses any session it can prove and otherwise signs in
    with the configured provider, so its contract declares every provider it
    may start and it declares the AEAT sign-in phase it stands in while the
    sign-in waits; a read of stored captures declares neither.
    """
    return OperationDefinition(
        definition_id=definition_id,
        request_type=request_type,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=result_type,
        executor_factory=OperationExecutorFactory(request_type=request_type, executor_type=executor_type, build=build),
        phase_codes=(*phase_codes, AEAT_SIGN_IN_PHASE_CODE) if signs_in_to_aeat else phase_codes,
        interaction_kinds=frozenset(),
        action_reference=action_reference,
        capabilities=capabilities,
        # Preserve scrubbed readiness/provider reasons in encrypted result custody;
        # a generic authentication refusal cannot identify the appropriate remedy.
        public_error_detail=True,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
        person_act=person_act,
        aeat_sign_in=frozenset(AuthProviderKind) if signs_in_to_aeat else frozenset(),
    )


def require_live_read_receipt(
    receipt: OperationTerminalReceipt, *, definition_id: str, bucket_id: str, message: str
) -> None:
    """Raise ``ValueError(message)`` unless ``receipt`` settled this profile's read with no effect."""
    require_terminal_receipt_match(
        receipt,
        definition_id=definition_id,
        subject_ref=profile_operation_subject(bucket_id),
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        message=message,
    )


_STORED_CAPTURE_EFFECTS = frozenset({OperationEffect.UPDATED})
_UNSTORED_CAPTURE_EFFECTS = frozenset({OperationEffect.NONE, OperationEffect.UPDATED})


def require_live_capture_receipt(
    receipt: OperationTerminalReceipt, *, definition_id: str, bucket_id: str, stored: bool, message: str
) -> None:
    """Raise ``ValueError(message)`` unless ``receipt`` settled this profile's capture as its executor reports it.

    A capture that stored something reports UPDATED. One that stored nothing
    reports NONE, or UPDATED when it still refreshed the provider session.
    """
    require_terminal_receipt_match_any_effect(
        receipt,
        definition_id=definition_id,
        subject_ref=profile_operation_subject(bucket_id),
        condition=OperationTerminalCondition.SUCCEEDED,
        effects=_STORED_CAPTURE_EFFECTS if stored else _UNSTORED_CAPTURE_EFFECTS,
        message=message,
    )
    require_succeeded_receipt_references(receipt, message=message)
