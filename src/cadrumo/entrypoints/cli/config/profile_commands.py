"""Project profile creation and editing through the CLI.

`create` hands the verb to the scripted credential registration door, which
owns profile creation; `edit` runs the setup wizard bound to an existing
profile. The verb is the authority for which door runs.

Both are registered as per-LEAF lazy subcommands rather than built at
package-import time. :func:`~cadrumo.application.wizard.commands.build_wizard_command`
reaches ``application.wizard`` -> ``application.workflow`` ->
``application.filing`` -> the justificante PDF adapter, so constructing the
edit closure eagerly made every other `config` verb — `login` included — pay
for the wizard's whole dependency tail before parsing its own arguments.
Deferring only the *import* would not have helped: the closure was
CONSTRUCTED at module level, so the call kept the tail eager. The construction
itself has to move behind the resolution boundary, which is what
``LazySubcommand`` already provides for groups; `profile` is a
``CadrumoTyperGroup``, so the same machinery serves a leaf.

That deferral is why the CLI projection imports inside this module stay
function-local rather than moving to the top: hoisting them would re-eager
exactly the tail the lazy leaf exists to defer.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING, cast

import typer
from typer._click.core import Context as _TyperClickContext

from cadrumo_client.commands.output import activate_subcommand_output_language

from ..errors import command_error_boundary

if TYPE_CHECKING:
    from ....core.external_constants import OutputLanguage


def _parsed_context(kwargs: dict[str, object]) -> typer.Context:
    context = kwargs.get("ctx")
    if not isinstance(context, _TyperClickContext):
        raise TypeError("profile verbs require a parsed CLI context")
    return cast(typer.Context, context)


def profile_create(ctx: typer.Context, **parameters: object) -> None:
    """Run scripted profile registration through the canonical application door."""
    from ....application.wizard.catalogue import build_setup_flow
    from ..state_projection_support import authority_operation
    from .scripted_registration import register_profile_from_scripted_invocation

    kwargs: dict[str, object] = {"ctx": ctx, **parameters}
    parsed = _parsed_context(kwargs)
    operation = authority_operation(parsed)
    flow = build_setup_flow(operation)

    def _register(**invocation: object) -> None:
        activate_subcommand_output_language(parsed, cast("OutputLanguage | None", invocation.get("output_language")))
        register_profile_from_scripted_invocation(parsed, invocation, flow=flow, operation=operation)

    command_error_boundary(_register)(**kwargs)


def profile_edit(ctx: typer.Context, **parameters: object) -> None:
    """Run the setup wizard against an existing profile."""
    from cadrumo_client.commands.profile_authentication_notice import drain_profile_authentication_notices

    from ....application.wizard.catalogue import build_setup_flow
    from ....application.wizard.commands import build_wizard_command
    from ....core.json_contract import Notice
    from ...payer_fact_migration_notices import drain_payer_fact_migration_notices
    from ..state_projection_support import authority_operation
    from .operation_profile_patch import profile_patch_persister

    # The flow, the command and every profile context-dependent action share the
    # root command's operation, so no descriptor outlives the generation that made it.
    kwargs: dict[str, object] = {"ctx": ctx, **parameters}
    parsed = _parsed_context(kwargs)
    operation = authority_operation(parsed)

    def _drain_invocation_notices() -> tuple[Notice, ...]:
        from ..common import resolve_notice_actions

        return resolve_notice_actions(
            (
                *drain_profile_authentication_notices(),
                *drain_payer_fact_migration_notices(
                    open_authority=lambda: nullcontext(authority_operation(parsed)),
                ),
            ),
        )

    flow = build_setup_flow(operation)
    # The wizard emits its own envelope, below this package's funnel, so it is
    # handed the drain for the notices root authentication staged for this
    # invocation.
    wizard_command = build_wizard_command(
        flow,
        operation=operation,
        invocation_notices=_drain_invocation_notices,
        patch_persister=profile_patch_persister(parsed, flow=flow, operation=operation),
    )
    command_error_boundary(wizard_command)(**kwargs)


__all__ = [
    "profile_create",
    "profile_edit",
]
