"""Receipt-checked public projections for the pension contribution certificate operations."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

from ...core.operations import (
    OperationEffect,
    profile_id_of_operation_subject,
    profile_operation_subject,
)
from ..operations.models import (
    OperationTerminalReceipt,
    require_succeeded_terminal_receipt,
)
from ..operations.profile_result_projection import execution_result_of, refusal_receipt_matches
from .contracts import (
    PREVISION_SOCIAL_LIST_OPERATION_DEFINITION_ID,
    PREVISION_SOCIAL_RECORD_OPERATION_DEFINITION_ID,
    PREVISION_SOCIAL_REFUSAL_CODES,
    PREVISION_SOCIAL_REMOVE_OPERATION_DEFINITION_ID,
)
from .results import (
    PrevisionSocialListProjection,
    PrevisionSocialMutationProjection,
    PrevisionSocialOperationExecutionResult,
)

_MUTATION_DEFINITIONS = {
    "record": PREVISION_SOCIAL_RECORD_OPERATION_DEFINITION_ID,
    "remove": PREVISION_SOCIAL_REMOVE_OPERATION_DEFINITION_ID,
}


def _profile_from_receipt(receipt: OperationTerminalReceipt, *, definition_id: str) -> UUID:
    if receipt.identity.definition_id != definition_id:
        raise ValueError("pension contribution result definition differs from its terminal receipt")
    profile_id = profile_id_of_operation_subject(receipt.identity.subject_ref)
    if profile_id is None:
        raise ValueError("pension contribution result has an invalid profile subject")
    return profile_id


def project_prevision_social_list_result(
    result: BaseModel,
    receipt: OperationTerminalReceipt,
    /,
) -> PrevisionSocialListProjection:
    """Release the stored records of one ejercicio only against a read-only receipt."""
    message = "pension contribution list result contradicts its terminal receipt"
    private = execution_result_of(
        result,
        PrevisionSocialOperationExecutionResult,
        message="pension contribution execution result has an incompatible type",
    )
    profile_id = _profile_from_receipt(receipt, definition_id=PREVISION_SOCIAL_LIST_OPERATION_DEFINITION_ID)
    if (
        private.operation_id != "list"
        or private.outcome != "success"
        or private.profile_id != profile_id
        or private.rows is None
        or private.ejercicios is None
    ):
        raise ValueError(message)
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=PREVISION_SOCIAL_LIST_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        effect=OperationEffect.NONE,
        message=message,
    )
    return PrevisionSocialListProjection(
        profile_id=profile_id,
        ejercicio=private.ejercicio,
        rows=private.rows,
        ejercicios=private.ejercicios,
    )


def project_prevision_social_mutation_result(
    result: BaseModel,
    receipt: OperationTerminalReceipt,
    /,
) -> PrevisionSocialMutationProjection:
    """Release one recorded or removed outcome, or its typed refusal that stored nothing."""
    message = "pension contribution mutation result contradicts its terminal receipt"
    private = execution_result_of(
        result,
        PrevisionSocialOperationExecutionResult,
        message="pension contribution execution result has an incompatible type",
    )
    definition_id = receipt.identity.definition_id
    profile_id = _profile_from_receipt(receipt, definition_id=definition_id)
    if _MUTATION_DEFINITIONS.get(private.operation_id) != definition_id or private.profile_id != profile_id:
        raise ValueError(message)
    if private.outcome == "refused":
        refusal = private.refusal
        if refusal is None or not refusal_receipt_matches(
            receipt, refusal.code, definition_id=definition_id, codes=PREVISION_SOCIAL_REFUSAL_CODES
        ):
            raise ValueError(message)
        return PrevisionSocialMutationProjection(
            outcome="refused",
            profile_id=profile_id,
            ejercicio=private.ejercicio,
            refusal=refusal,
        )
    if private.count is None or (private.operation_id == "record") != (private.row is not None):
        raise ValueError(message)
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=definition_id,
        subject_ref=profile_operation_subject(str(profile_id)),
        effect=OperationEffect.UPDATED,
        message=message,
    )
    return PrevisionSocialMutationProjection(
        outcome="recorded" if private.operation_id == "record" else "removed",
        profile_id=profile_id,
        ejercicio=private.ejercicio,
        row=private.row,
        count=private.count,
    )


__all__ = ["project_prevision_social_list_result", "project_prevision_social_mutation_result"]
