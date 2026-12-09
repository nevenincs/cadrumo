"""The independently loadable ``config profile list`` leaf.

The leaf reads storage exactly twice: one anchored summary observation and one
active-pointer read.  Everything after that is an in-memory join made by the
application's listing, so rendering cannot re-enter persistence and the listing
cost does not scale with how many times a row is displayed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import typer

from cadrumo_client.commands.output import activate_subcommand_output_language

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ..common import emit_envelope

if TYPE_CHECKING:
    from ....application.user_profile.profile_summary import ProfileListingResult, ProfileSummaryInventory
    from ....core.json_contract import Notice


def profile_list_lines(listing: ProfileListingResult) -> list[str]:
    """Render the joined rows; no row here can reach storage."""
    lines = [f"active_profile\t{listing.active_profile or '<none>'}"]
    if not listing.profiles:
        lines.append("profiles\t<none>")
        return lines
    for row in listing.profiles:
        lines.append(f"{'*' if row.active else ' '}\t{row.name}")
        if row.publication_unconfirmed:
            lines.append(f" \t{tr('cli.config.profile.list.publication_unconfirmed_line', profile=row.name)}")
        if row.creation_unresolved:
            lines.append(f" \t{tr('cli.config.profile.list.creation_unresolved_line', profile=row.name)}")
    return lines


def _incoherent_listing_notice(inventory: ProfileSummaryInventory) -> Notice:
    """Say plainly that the listing could not be trusted, and why.

    A degraded or concurrent observation carries no rows, and an empty list is
    otherwise indistinguishable from a store that holds no profiles.  Reporting
    it silently would tell an operator their profiles are gone.
    """
    from ..modelo_rendering import advisory_notice

    outcome = str(inventory.outcome)
    return advisory_notice(
        "config.profile.list.incoherent_observation",
        tr("cli.config.profile.list.incoherent_observation_advisory", outcome=outcome),
        context={"outcome": outcome, "detail": inventory.detail or ""},
    )


def _finish_create_notice(name: str) -> Notice:
    """Offer the operator the one act that finishes an unresolved creation: choosing that profile."""
    from ....application.operator_actions.catalogue import lookup_action
    from ....core.json_contract import (
        Notice,
        NoticeSeverity,
        ResolvedActionArgument,
        ResolvedActionReference,
        ResolvedNoticeAction,
    )
    from ....core.operator_action_enums import ActionArgumentSource, ActionArgumentStatus

    entry = lookup_action("operator.profile.finish_create")
    return Notice(
        severity=NoticeSeverity.WARNING,
        code="config.profile.list.creation_unresolved",
        message=tr("cli.config.profile.list.creation_unresolved_line", profile=name),
        action=ResolvedNoticeAction(
            action=ResolvedActionReference(action_id=entry.action_id, target_command_key=entry.target_command_key),
            argument_bindings=(
                ResolvedActionArgument(
                    argument_name="name",
                    status=ActionArgumentStatus.RESOLVED,
                    value=name,
                    source=ActionArgumentSource.VERDICT_CONTEXT,
                    source_key="name",
                ),
            ),
        ),
    )


def profile_list_notices(inventory: ProfileSummaryInventory, listing: ProfileListingResult) -> tuple[Notice, ...]:
    """Say when the listing cannot be trusted, and offer to finish each unresolved creation."""
    return (
        *(() if inventory.recognized else (_incoherent_listing_notice(inventory),)),
        *(_finish_create_notice(row.name) for row in listing.profiles if row.creation_unresolved),
    )


def config_list(
    ctx: typer.Context,
    output_language: OutputLanguage | None = None,
) -> None:
    """List committed profiles from one summary observation and one pointer read."""
    activate_subcommand_output_language(ctx, output_language)
    from ....application.user_profile.profile_summary import profile_listing
    from .profile_list_payloads import ConfigListResult

    listing = profile_listing()
    inventory = listing.inventory
    joined = listing.result()
    notices = profile_list_notices(inventory, joined)
    emit_envelope(
        ctx,
        command="config.profile.list",
        result=ConfigListResult.model_validate(joined.model_dump(mode="json")),
        lines=profile_list_lines(joined),
        notices=notices,
    )
