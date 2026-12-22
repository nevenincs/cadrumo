"""Authenticated CLI bridge for the pension contribution certificate operations."""

from __future__ import annotations

from typing import Final

import typer

from cadrumo_client.commands.registered_operation_errors import invalid_completion_error

from ...application.prevision_social_contribution.contracts import (
    PREVISION_SOCIAL_LIST_OPERATION_DEFINITION_ID,
    PREVISION_SOCIAL_RECORD_OPERATION_DEFINITION_ID,
    PREVISION_SOCIAL_REMOVE_OPERATION_DEFINITION_ID,
)
from ...application.prevision_social_contribution.requests import (
    PrevisionSocialListRequest,
    PrevisionSocialRecordRequest,
    PrevisionSocialRemoveRequest,
)
from ...application.prevision_social_contribution.results import (
    PrevisionSocialListProjection,
    PrevisionSocialMutationProjection,
    PrevisionSocialRowProjection,
)
from ...core.operations import OperationEffect, OperationTerminalCondition
from .operation_ledger_certificate_records import submit_certificate_mutation, submit_profile_operation
from .prevision_social_results import (
    PrevisionSocialListResult,
    PrevisionSocialRecordResult,
    PrevisionSocialRemoveResult,
    PrevisionSocialRowPayload,
)

_REFUSAL_MESSAGE_LOCALE_KEYS: Final[dict[str, str]] = {
    "identity_mismatch": "aggregation.prevision_social_contribution.errors.identity_mismatch",
    "certificate_not_in_custody": "aggregation.prevision_social_contribution.errors.certificate_not_in_custody",
    "unplaced_clave": "aggregation.prevision_social_contribution.served.unplaced_clave",
    "indirect_match": "aggregation.prevision_social_contribution.served.indirect_match",
    "design_not_bundled": "aggregation.prevision_social_contribution.served.design_not_bundled",
    "same_plan_split_unstated": "aggregation.prevision_social_contribution.errors.same_plan_split_unstated",
    "beneficiary_out_of_scope": "aggregation.prevision_social_contribution.served.beneficiary_out_of_scope",
    "stale_revision": "aggregation.prevision_social_contribution.errors.stale_revision",
    "certificate_fingerprint_required": (
        "aggregation.prevision_social_contribution.errors.certificate_fingerprint_required"
    ),
    "certificate_file_unreadable": "aggregation.prevision_social_contribution.errors.certificate_file_unreadable",
    "certificate_fingerprint_mismatch": (
        "aggregation.prevision_social_contribution.errors.certificate_fingerprint_mismatch"
    ),
    "clave_pair_undefined": "aggregation.prevision_social_contribution.errors.clave_pair_undefined",
    "not_found": "aggregation.prevision_social_contribution.errors.not_found",
    "validation": "aggregation.prevision_social_contribution.errors.validation",
}


def _row_payload(row: PrevisionSocialRowProjection) -> PrevisionSocialRowPayload:
    return PrevisionSocialRowPayload(
        ejercicio=row.ejercicio,
        issuer_ref=row.issuer_ref,
        issuer_name=row.issuer_legal_name,
        plan_ref=row.plan_ref,
        plan_name=row.plan_name,
        clave=row.clave.value,
        subclave=None if row.subclave is None else row.subclave.value,
        amount=row.amount.decimal,
        beneficiary=row.beneficiary.value,
        employer_same_plan=row.employer_contributed_to_same_plan,
        casilla_id=row.casilla_id,
        evidence_sha256=row.evidence_fingerprint,
        replaces_evidence_sha256=row.replaces_evidence_fingerprint,
        revision_id=row.revision_id,
    )


def list_prevision_social(ctx: typer.Context, request: PrevisionSocialListRequest) -> PrevisionSocialListResult:
    """Read the stored contribution records of one ejercicio through the profile worker."""
    completed = submit_profile_operation(
        ctx,
        request,
        definition_id=PREVISION_SOCIAL_LIST_OPERATION_DEFINITION_ID,
        result_type=PrevisionSocialListProjection,
        allow_refusal_detail=False,
        subject_words="pension contribution",
    )
    projection = completed.projection
    if (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not OperationEffect.NONE
        or completed.refusal_code is not None
        or projection.ejercicio != request.ejercicio
    ):
        raise invalid_completion_error(completed)
    return PrevisionSocialListResult(
        bucket_id=str(request.profile_id),
        ejercicio=projection.ejercicio,
        rows=[_row_payload(row) for row in projection.rows],
        count=len(projection.rows),
    )


def record_prevision_social(ctx: typer.Context, request: PrevisionSocialRecordRequest) -> PrevisionSocialRecordResult:
    """Record or correct one contribution certificate through the profile worker."""
    completed, projection = submit_certificate_mutation(
        ctx,
        request,
        definition_id=PREVISION_SOCIAL_RECORD_OPERATION_DEFINITION_ID,
        outcome="recorded",
        result_type=PrevisionSocialMutationProjection,
        message_keys=_REFUSAL_MESSAGE_LOCALE_KEYS,
        subject_words="pension contribution",
    )
    if projection.row is None or projection.count is None:
        raise invalid_completion_error(completed)
    return PrevisionSocialRecordResult(
        bucket_id=str(request.profile_id),
        row=_row_payload(projection.row),
        count=projection.count,
    )


def remove_prevision_social(ctx: typer.Context, request: PrevisionSocialRemoveRequest) -> PrevisionSocialRemoveResult:
    """Remove one contribution record through the profile worker."""
    completed, projection = submit_certificate_mutation(
        ctx,
        request,
        definition_id=PREVISION_SOCIAL_REMOVE_OPERATION_DEFINITION_ID,
        outcome="removed",
        result_type=PrevisionSocialMutationProjection,
        message_keys=_REFUSAL_MESSAGE_LOCALE_KEYS,
        subject_words="pension contribution",
    )
    if projection.count is None or projection.row is not None:
        raise invalid_completion_error(completed)
    return PrevisionSocialRemoveResult(
        bucket_id=str(request.profile_id),
        ejercicio=request.ejercicio,
        issuer_ref=request.issuer_ref,
        plan_ref=request.plan_ref,
        clave=request.clave.value,
        subclave=None if request.subclave is None else request.subclave.value,
        count=projection.count,
    )


__all__ = ["list_prevision_social", "record_prevision_social", "remove_prevision_social"]
