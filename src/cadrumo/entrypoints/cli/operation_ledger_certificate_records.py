"""Steps shared by the authenticated CLI bridges for certificate record operations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Never
from uuid import UUID

import typer
from pydantic import BaseModel

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.transport.frontend_client import FrontendClient

from ...application.prevision_social_contribution.results import (
    PrevisionSocialMutationProjection,
    PrevisionSocialRefusalProjection,
)
from ...application.retencion_soportada_certificado.results import (
    RetencionSoportadaMutationProjection,
    RetencionSoportadaRefusalProjection,
)
from ...core.errors.hierarchy import InternalInvariantError
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject

_REFUSAL_EFFECTS = frozenset({OperationEffect.NONE, OperationEffect.PARTIAL})
"""A refusal leaves nothing, or only the certificate bytes custody kept before the record was refused."""


def submit_profile_operation[ProjectionT: BaseModel](
    ctx: typer.Context,
    request: BaseModel,
    *,
    definition_id: str,
    result_type: type[ProjectionT],
    allow_refusal_detail: bool,
    subject_words: str,
) -> RegisteredOperationCompletion[ProjectionT]:
    """Run a registered operation for the profile the request itself names."""
    profile_id = getattr(request, "profile_id", None)
    if not isinstance(profile_id, UUID):
        raise InternalInvariantError(f"{subject_words} request has no typed profile identity")
    client: FrontendClient = require_profile_client(ctx, expected_profile_id=profile_id)
    completed = run_registered_operation(
        client,
        request,
        definition_id=definition_id,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=result_type,
        request_version=1,
        result_version=1,
        timeout=120,
        allow_refusal_detail=allow_refusal_detail,
    )
    if getattr(completed.projection, "profile_id", None) != client.profile_id:
        raise invalid_completion_error(completed)
    return completed


def raise_certificate_refusal[ProjectionT: BaseModel](
    completed: RegisteredOperationCompletion[ProjectionT],
    refusal: PrevisionSocialRefusalProjection | RetencionSoportadaRefusalProjection,
    *,
    message_keys: Mapping[str, str],
) -> Never:
    """Raise the localized refusal once the receipt agrees with it."""
    message = message_keys.get(refusal.reason)
    if (
        message is None
        or completed.terminal_condition is not OperationTerminalCondition.REFUSED
        or completed.effect not in _REFUSAL_EFFECTS
        or completed.refusal_code != refusal.code
    ):
        raise invalid_completion_error(completed)
    raise CliRefusedBoundaryError(
        translated_message=message,
        context={
            "operation_id": str(completed.operation_id),
            "terminal_condition": completed.terminal_condition.value,
            "effect": completed.effect.value,
            "refusal_code": refusal.code,
            "reason": refusal.reason,
            "ejercicio": refusal.ejercicio,
        },
    )


def submit_certificate_mutation[MutationT: (PrevisionSocialMutationProjection, RetencionSoportadaMutationProjection)](
    ctx: typer.Context,
    request: BaseModel,
    *,
    definition_id: str,
    outcome: str,
    result_type: type[MutationT],
    message_keys: Mapping[str, str],
    subject_words: str,
) -> tuple[RegisteredOperationCompletion[MutationT], MutationT]:
    """Run a certificate record mutation and require the stated outcome, or raise its refusal."""
    completed = submit_profile_operation(
        ctx,
        request,
        definition_id=definition_id,
        result_type=result_type,
        allow_refusal_detail=True,
        subject_words=subject_words,
    )
    projection = completed.projection
    if projection.outcome == "refused":
        if projection.refusal is None:
            raise invalid_completion_error(completed)
        raise_certificate_refusal(completed, projection.refusal, message_keys=message_keys)
    if (
        projection.outcome != outcome
        or projection.count is None
        or completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not OperationEffect.UPDATED
        or completed.refusal_code is not None
    ):
        raise invalid_completion_error(completed)
    return completed, projection


__all__ = [
    "raise_certificate_refusal",
    "submit_certificate_mutation",
    "submit_profile_operation",
]
