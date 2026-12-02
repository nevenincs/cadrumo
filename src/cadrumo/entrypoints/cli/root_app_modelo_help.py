"""The app overview's modelo rows, read from the mounted ``app modelo`` command tree."""

from __future__ import annotations

import typer
from typer._click.core import Context as TyContext

from cadrumo_client.commands.suggestions import CadrumoTyperGroup

from ...application.operator_surface.help_models import HelpEntry

#: The widest description one overview row holds.
_DESCRIPTION_LIMIT = 80


def app_modelo_help_entries(ctx: typer.Context) -> tuple[HelpEntry, ...]:
    """One row for every visible command ``app modelo`` mounts, with the short help ``app modelo --help`` shows."""
    app_group = ctx.command
    if not isinstance(app_group, CadrumoTyperGroup):
        return ()
    modelo = app_group.get_command(ctx, "modelo")
    if not isinstance(modelo, CadrumoTyperGroup):
        return ()
    modelo_ctx = TyContext(modelo, info_name="modelo", parent=ctx)
    return tuple(
        HelpEntry(command=f"aeat app modelo {name}", description=summary)
        for name, summary in modelo.visible_command_summaries(modelo_ctx, limit=_DESCRIPTION_LIMIT)
    )


__all__ = ["app_modelo_help_entries"]
