"""Profile readiness rendered from one runtime-authorized record snapshot."""

from __future__ import annotations

from uuid import UUID

import typer

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.output import activate_subcommand_output_language, precondition_action_lines
from cadrumo_client.commands.payloads import ConfigStatusResult
from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ....application.user_profile.view_operation import ProfileViewPageKind, ProfileViewStatusItem
from ....application.workflow.profile_bucket_scan import read_profile_bucket_by_id
from ....application.workflow.profile_health import ProfileHealthStatus, assess_active_profile_health
from ....core.bucket_pointer import resolve_active_bucket_id
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.json_contract import ResolvedPreconditionAction
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ..common import emit_envelope, resolve_cli_precondition_action
from .operation_profile_view import profile_view_cli_notices, resolve_profile_output_language
from .status_rendering import blocked_readiness_status

_STATUS_FACT_PATHS = frozenset({"identity.tax_id", "activities.description", "iva.regime", "tax_residence.ccaa"})


def _unregistered_status(ctx: typer.Context) -> None:
    """Retain public empty/dangling diagnostics without opening profile custody."""
    with bundled_indexed_authority().operation() as operation:
        health = assess_active_profile_health(operation=operation, include_private_record=False)
    # Dispatch permits this route only when public discovery found no live
    # capsule. A concurrent registration must not turn it into a private read.
    if health.status not in {ProfileHealthStatus.NONE, ProfileHealthStatus.DANGLING_POINTER}:
        raise RefusalError(RefusalCode.UNAVAILABLE)
    action = (
        resolve_cli_precondition_action(health.precondition_verdict)
        if health.precondition_verdict is not None
        else None
    )
    result = ConfigStatusResult(
        active_profile=None, registered_profile=False, configured=False, precondition_action=action
    )
    lines = (
        (tr("cli.config.status.empty_profile"), *precondition_action_lines(action))
        if health.status is ProfileHealthStatus.NONE
        else (
            "profile\t",
            "readiness\tdangling_pointer",
            "registered_profile\tmissing",
            *precondition_action_lines(action),
        )
    )
    emit_envelope(ctx, command="config.profile.status", result=result, lines=lines)
    if health.status is ProfileHealthStatus.DANGLING_POINTER:
        raise typer.Exit(code=2)


def _emit_runtime_status(ctx: typer.Context, status: ProfileViewStatusItem, *, profile_id: UUID) -> None:
    """Render canonical completeness and baseline outcomes without re-evaluating them."""
    health = status.health
    if health.active_profile != str(profile_id) or health.status not in {
        ProfileHealthStatus.INCOMPLETE,
        ProfileHealthStatus.READY,
    }:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    values = {fact.path: fact.value for fact in status.facts}
    # A fact too wide for the status item is named there; the facts page serves its value.
    listed = frozenset(pointer.path for pointer in status.facts_listed_on)
    if (
        len(values) != len(status.facts)
        or len(listed) != len(status.facts_listed_on)
        or (set(values) | listed) - _STATUS_FACT_PATHS
    ):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    counts = {"missing_required_count": health.missing_required_count, "blocking_count": status.blocking_count}
    action = (
        resolve_cli_precondition_action(health.precondition_verdict.to_verdict())
        if health.precondition_verdict is not None
        else None
    )
    if health.status is ProfileHealthStatus.INCOMPLETE or not status.baseline_ready:
        result, lines = _blocked_runtime_status(status, profile_id, values, listed, action)
    elif not status.projection_valid:
        result = ConfigStatusResult(
            active_profile=status.display_name,
            profile_id=str(profile_id),
            tax_id_present=bool(values.get("identity.tax_id")) or "identity.tax_id" in listed,
            activity_present=bool(values.get("activities.description")) or "activities.description" in listed,
            configured=False,
        )
        lines = (tr("cli.config.status.empty_profile"),)
    else:
        result = ConfigStatusResult(
            active_profile=status.display_name,
            profile_id=str(profile_id),
            tax_id_present=bool(values.get("identity.tax_id")) or "identity.tax_id" in listed,
            activity_present=bool(values.get("activities.description")) or "activities.description" in listed,
            configured=True,
            iva_regime=values.get("iva.regime", ""),
            tax_residence_ccaa=values.get("tax_residence.ccaa", ""),
        )
        lines = (
            f"profile\t{status.display_name}",
            f"profile_id\t{profile_id}",
            *(
                _ready_fact_line(path, values, listed)
                for path in ("identity.tax_id", "activities.description", "iva.regime", "tax_residence.ccaa")
            ),
            tr("cli.config.status.next_step"),
        )
    notices = profile_view_cli_notices(status.notices)
    emit_envelope(
        ctx,
        command="config.profile.status",
        result=result.model_copy(update=counts),
        lines=(
            *lines,
            *(f"{name}\t{count}" for name, count in counts.items()),
            *(f"notice\t{notice.code}\t{notice.message}" for notice in notices),
        ),
        notices=notices,
    )


def _ready_fact_line(path: str, values: dict[str, str], listed: frozenset[str]) -> str:
    """Render one scoped fact, or name the facts page that serves a value too wide for the status item."""
    if path in listed:
        return f"{path}\tlisted_on\t{ProfileViewPageKind.FACTS.value}"
    return f"{path}\t{values.get(path, '<unset>')}"


def config_status(ctx: typer.Context, output_language: OutputLanguage | None = None) -> None:
    """Show readiness through exact profile authority; keep unregistered diagnostics public."""
    activate_subcommand_output_language(ctx, output_language)
    active = resolve_active_bucket_id()
    if active is None or read_profile_bucket_by_id(active) is None:
        _unregistered_status(ctx)
        return
    profile_id = UUID(active)
    client = require_profile_client(ctx, expected_profile_id=profile_id)
    language = resolve_profile_output_language(client, requested=output_language)
    activate_subcommand_output_language(ctx, language)
    try:
        collection = client.read_profile_view((ProfileViewPageKind.STATUS,), output_language=language)
    except FrontendRefusedError as error:
        raise CliRefusedBoundaryError(error.reason, context=error.context) from error
    items = collection.items(ProfileViewPageKind.STATUS)
    if len(items) != 1 or not isinstance(items[0], ProfileViewStatusItem):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    _emit_runtime_status(ctx, items[0], profile_id=profile_id)


def _blocked_runtime_status(
    status: ProfileViewStatusItem,
    profile_id: UUID,
    values: dict[str, str],
    listed: frozenset[str],
    action: ResolvedPreconditionAction | None,
) -> tuple[ConfigStatusResult, tuple[str, ...]]:
    """Render incomplete and baseline-blocked status without re-evaluating profile facts."""
    health = status.health
    incomplete = health.status is ProfileHealthStatus.INCOMPLETE
    result, lines = blocked_readiness_status(
        active_profile=status.display_name,
        profile_id=str(profile_id) if incomplete else None,
        values=values,
        listed_on_facts_page=listed,
        precondition_action=action if incomplete else None,
        missing_required=health.missing_required if incomplete else (),
    )
    return result, lines
