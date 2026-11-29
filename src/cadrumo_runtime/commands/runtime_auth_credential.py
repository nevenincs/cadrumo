"""Exact-profile CLI bridge for the registered provider credential save operation."""

from __future__ import annotations

import json
from typing import Literal
from uuid import UUID

import typer

from cadrumo.application.auth.credential_operations import (
    AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
    AuthCredentialSaveRequest,
    AuthCredentialSaveResult,
)
from cadrumo.core.auth_provider import PASSWORD_CREDENTIAL_PROVIDERS, AuthProviderKind
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.contracts.contracts import RefusalError

from .profile_support import resolve_active_profile_pointer

type CredentialProvider = Literal["clave_permanente", "certificate"]


def credential_provider(provider: str) -> CredentialProvider:
    """Admit only a provider whose credential is a stored password, never echoing the input."""
    if provider == AuthProviderKind.CERTIFICATE.value:
        return "certificate"
    if provider == AuthProviderKind.CLAVE_PERMANENTE.value:
        return "clave_permanente"
    raise CliRefusedBoundaryError(
        translated_message="errors.refused.refused_cli_validation_boundary",
        context={"field": "provider", "choices": tuple(sorted(kind.value for kind in PASSWORD_CREDENTIAL_PROVIDERS))},
    )


def run_auth_credential_save(
    ctx: typer.Context, *, provider: CredentialProvider, password: bytearray
) -> AuthCredentialSaveResult:
    """Send the password as one protected frame to the exact profile, wiping every buffer on exit."""
    frame = bytearray()
    try:
        pointer = resolve_active_profile_pointer()
        if pointer is None:
            raise CliRefusedBoundaryError(translated_message="cli.config.auth.no_active_bucket")
        profile_id = UUID(str(pointer.bucket_id))
        frame.extend(b'{"password":')
        frame.extend(json.dumps(password.decode("utf-8")).encode("utf-8"))
        frame.extend(b"}")
        try:
            client = require_profile_client(ctx, expected_profile_id=profile_id)
            completed = run_registered_operation(
                client,
                AuthCredentialSaveRequest(provider=provider),
                definition_id=AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(str(profile_id)),
                result_type=AuthCredentialSaveResult,
                request_version=1,
                result_version=1,
                timeout=120,
                secret=frame,
            )
        except RefusalError as error:
            raise CliRefusedBoundaryError(context={"reason": error.reason.value}) from None
    finally:
        frame[:] = bytes(len(frame))
        password[:] = bytes(len(password))
    if _credential_receipt_invalid(completed, provider):
        raise invalid_completion_error(completed) from None
    return completed.projection


def _credential_receipt_invalid(
    completed: RegisteredOperationCompletion[AuthCredentialSaveResult], provider: CredentialProvider
) -> bool:
    """Correlate the echoed provider, the saved flag and the settled update receipt."""
    projection = completed.projection
    return (
        type(projection) is not AuthCredentialSaveResult
        or projection.provider != provider
        or not projection.saved
        or completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.refusal_code is not None
        or completed.effect is not OperationEffect.UPDATED
    )


__all__ = ["CredentialProvider", "credential_provider", "run_auth_credential_save"]
