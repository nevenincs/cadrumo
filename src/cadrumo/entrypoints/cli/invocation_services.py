"""Process effects supplied to the AEAT interface by its owning host."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import typer

from cadrumo_client.contracts.contracts import RefusalCode, RefusalError

if TYPE_CHECKING:
    from cadrumo_client.transport.frontend_client import FrontendClient

    # Only the field annotation names it; the assessment's model graph loads with a deletion.
    from ...application.bucket_maintenance.contracts import BucketDeletionAssessment

_SERVICES_KEY = "cadrumo.cli.invocation_services"


@dataclass(frozen=True)
class CliInvocationServices:
    """Effects the interface requests without owning processes or connections."""

    launch_tui: Callable[[], None]
    delete_profile: Callable[[BucketDeletionAssessment], str]
    open_signed_in_profile: Callable[[], Awaitable[FrontendClient | None]]
    """Open an admitted connection to the profile a person is signed in to, or return ``None`` when no one is."""


def bind_invocation_services(ctx: typer.Context, services: CliInvocationServices) -> None:
    """Supply one invocation's externally owned effects."""
    ctx.meta[_SERVICES_KEY] = services


def invocation_services(ctx: typer.Context) -> CliInvocationServices:
    """Require services supplied by the owner; never construct a host locally."""
    services = ctx.meta.get(_SERVICES_KEY)
    if not isinstance(services, CliInvocationServices):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return services
