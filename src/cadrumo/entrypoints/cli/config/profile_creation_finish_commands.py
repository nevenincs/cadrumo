"""CLI projection for the registered act of finishing an unresolved profile creation."""

from __future__ import annotations

from uuid import UUID

import typer

from cadrumo_client.commands.output import activate_subcommand_output_language
from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation

from ....application.user_profile.creation_finish_operation import (
    CREATION_FINISH_OPERATION_DEFINITION_ID,
    CreationFinishProjection,
    CreationFinishRequest,
)
from ....core.errors.hierarchy import InternalInvariantError
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.operations import profile_operation_subject
from ..common import emit_envelope
from .profile_creation_finish_results import ProfileCreationFinishResult

#: Finishing reads two custody records, fences the capsule and writes the
#: selection and the receipt; a fence on a slow disk is the long part.
_FINISH_OPERATION_SECONDS = 120.0


def config_profile_finish_create(
    ctx: typer.Context,
    name: str,
    output_language: OutputLanguage | None = None,
) -> None:
    """Finish the named profile's unresolved creation, which selects it."""
    from ..profile_authentication_gate import resolved_command_profile_target

    activate_subcommand_output_language(ctx, output_language)
    pointer = resolved_command_profile_target(ctx)
    if pointer is None:
        raise InternalInvariantError("explicit profile finish-create target was not resolved by parsed dispatch")
    profile_id = UUID(str(pointer.bucket_id))
    client = require_profile_client(ctx, expected_profile_id=profile_id)
    completed = run_registered_operation(
        client,
        CreationFinishRequest(profile_id=profile_id),
        definition_id=CREATION_FINISH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        result_type=CreationFinishProjection,
        request_version=1,
        result_version=1,
        timeout=_FINISH_OPERATION_SECONDS,
        allow_refusal_detail=True,
    )
    finished = completed.projection
    if finished.profile_id != profile_id:
        raise InternalInvariantError("finished profile creation names another profile")
    lines = [tr("cli.config.profile.finish_create.finished", profile=pointer.label)]
    if finished.publication_unconfirmed:
        lines.append(tr("cli.config.profile.list.publication_unconfirmed_line", profile=pointer.label))
    emit_envelope(
        ctx,
        command="config.profile.finish_create",
        result=ProfileCreationFinishResult(
            profile_id=str(profile_id),
            name=pointer.label,
            selected=True,
            publication_unconfirmed=finished.publication_unconfirmed,
        ),
        lines=lines,
    )


__all__ = ["config_profile_finish_create"]
