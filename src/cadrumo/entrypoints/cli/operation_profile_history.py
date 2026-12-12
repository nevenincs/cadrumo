"""CLI transport for one page of an authenticated profile's event history."""

from __future__ import annotations

import typer

from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error

from ...application.user_profile.history_contracts import ProfileHistoryProjection, ProfileHistoryRequest
from ...application.user_profile.history_operation import PROFILE_HISTORY_OPERATION_DEFINITION_ID
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject


def read_profile_history_for_cli(
    ctx: typer.Context,
    *,
    request: ProfileHistoryRequest,
) -> ProfileHistoryProjection:
    """Return only the exact-profile, exact-filter registered history page."""
    client = require_profile_client(ctx, expected_profile_id=request.profile_id)
    completed = run_registered_operation(
        client,
        request,
        definition_id=PROFILE_HISTORY_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(request.profile_id)),
        result_type=ProfileHistoryProjection,
        request_version=1,
        result_version=1,
        timeout=60,
    )
    result = completed.projection
    if _profile_history_receipt_invalid(completed, result, request):
        raise invalid_completion_error(completed)
    return result


__all__ = ["read_profile_history_for_cli"]


def _profile_history_receipt_invalid(
    completed: RegisteredOperationCompletion[ProfileHistoryProjection],
    result: ProfileHistoryProjection,
    request: ProfileHistoryRequest,
) -> bool:
    """Require the exact history filters and a page within its limit under a settled read receipt."""
    return (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not OperationEffect.NONE
        or completed.refusal_code is not None
        or (result.profile_id != request.profile_id)
        or (result.event_types != request.event_types)
        or (result.since != request.since)
        or (result.until != request.until)
        or (result.object_id != request.object_id)
        or (result.actor != request.actor)
        or (len(result.items) > request.limit)
    )
