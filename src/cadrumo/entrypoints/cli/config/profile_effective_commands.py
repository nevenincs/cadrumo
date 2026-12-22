"""CLI adapter for editing one bounded effective profile fact.

Its result is an :class:`OutputSchema` envelope.
"""

from __future__ import annotations

import json
from uuid import UUID

import typer
from pydantic import Field, field_validator

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.secure_input import MachineSecretPayload, read_protected_json_stdin

from ....application.user_profile.profile_operation_contracts import ProfileFieldMutationOperationRequest
from ....application.user_profile.view_operation import ProfileViewPageKind
from ....core.bucket_pointer import resolve_active_bucket_id
from ....core.i18n.render import tr
from ....core.json_contract import OutputSchema
from ....core.operations import OperationEffect
from ....domain.user_profile.values import ProfileFactEffectiveWindow
from ..common import common_no_active_profile_refusal, emit_envelope
from .profile_mutation import execute_profile_mutation, mutation_deadline, read_mutation_baseline


class _BoundedFactInput(MachineSecretPayload):
    path: str = Field(min_length=1, max_length=256)
    value: str = Field(max_length=4096, repr=False)
    effective_window: ProfileFactEffectiveWindow

    @field_validator("effective_window", mode="before")
    @classmethod
    def _parse_window(cls, value: object) -> ProfileFactEffectiveWindow:
        return ProfileFactEffectiveWindow.model_validate_json(json.dumps(value))


class ProfileSetEffectiveResult(OutputSchema):
    """The settled record revision and whether the edit wrote a new revision."""

    record_revision: int
    changed: bool


def profile_set_effective(ctx: typer.Context, fact_stdin: bool = False) -> None:
    """Set one effective profile fact from a protected JSON input object."""
    refusal_key = "cli.config.profile.set_effective.input_refused"
    if not fact_stdin:
        raise CliRefusedBoundaryError(translated_message=refusal_key)
    fact = read_protected_json_stdin(_BoundedFactInput, refusal_message=refusal_key)
    profile_id = resolve_active_bucket_id()
    if profile_id is None:
        raise common_no_active_profile_refusal()
    target = UUID(profile_id)
    client = require_profile_client(ctx, expected_profile_id=target)
    deadline = mutation_deadline()
    baseline = read_mutation_baseline(client, deadline=deadline, page_kind=ProfileViewPageKind.OVERVIEW)
    completed, _ = execute_profile_mutation(
        client,
        ProfileFieldMutationOperationRequest(
            profile_id=target,
            expected_revision=baseline.record_revision,
            expected_content_digest=baseline.content_digest,
            path=fact.path,
            value=fact.value,
            effective_window=fact.effective_window,
        ),
        deadline=deadline,
    )
    result = ProfileSetEffectiveResult(
        record_revision=completed.projection.record_revision,
        changed=completed.effect is OperationEffect.UPDATED,
    )
    emit_envelope(
        ctx,
        command="config.profile.set_effective",
        result=result,
        lines=[
            tr(
                "cli.config.profile.set_effective.completed"
                if result.changed
                else "cli.config.profile.set_effective.unchanged",
                revision=result.record_revision,
            )
        ],
    )


__all__ = ["ProfileSetEffectiveResult", "profile_set_effective"]
