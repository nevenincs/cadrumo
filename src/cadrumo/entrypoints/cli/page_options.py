"""The paging options every listing command takes, and the one way they are read.

A listing command serves one page: at most ``--limit`` rows (the operation's
default when omitted) after ``--cursor``, the cursor the previous page printed.
``--all`` reads every row by following the cursors in batches of the largest
page, through the client's batch helper; it starts at the first row, so it is
refused together with ``--cursor``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

import typer

from cadrumo_client.commands.page_batches import Page, page_items
from cadrumo_client.commands.parameters import OptionSpec
from cadrumo_client.commands.shared_contracts import (
    DeferredTarget,
    ParameterConstraint,
    ParameterDefault,
    ValueContract,
    translation_key,
)

from ...application.operations.page_contract import PAGE_CURSOR_MAX_LENGTH, PAGE_LIMIT_MAX
from ...core.i18n.render import tr

__all__ = ["PAGE_OPTIONS", "PageFetch", "page_more_line", "read_cli_page"]

type PageFetch[ItemT] = Callable[[int | None, str | None], Page[ItemT]]
"""Read one page of at most ``limit`` rows (the operation's default for ``None``) after a cursor."""

PAGE_OPTIONS: Final[tuple[OptionSpec, ...]] = (
    OptionSpec(
        name="limit",
        declarations=("--limit",),
        value=ValueContract(DeferredTarget("builtins", "int")),
        default=ParameterDefault.value(None),
        help_key=translation_key("cli.page.limit_help"),
        multiple=False,
        is_flag=False,
        flag_value=None,
        constraint=ParameterConstraint(minimum=1, maximum=PAGE_LIMIT_MAX),
    ),
    OptionSpec(
        name="cursor",
        declarations=("--cursor",),
        value=ValueContract(DeferredTarget("builtins", "str")),
        default=ParameterDefault.value(None),
        help_key=translation_key("cli.page.cursor_help"),
        multiple=False,
        is_flag=False,
        flag_value=None,
        constraint=ParameterConstraint(minimum=None, maximum=None),
    ),
    OptionSpec(
        name="all_rows",
        declarations=("--all",),
        value=ValueContract(DeferredTarget("builtins", "bool")),
        default=ParameterDefault.value(False),
        help_key=translation_key("cli.page.all_help"),
        multiple=False,
        is_flag=True,
        flag_value=None,
        constraint=ParameterConstraint(minimum=None, maximum=None),
    ),
)
"""``--limit``, ``--cursor`` and ``--all``, in that order, for a listing command's parameters."""


def read_cli_page[ItemT](
    fetch: PageFetch[ItemT], *, limit: int | None, cursor: str | None, all_rows: bool
) -> tuple[tuple[ItemT, ...], str | None]:
    """Return the rows the options ask for and the cursor of the page after them, ``None`` after the last row.

    Raises:
        typer.BadParameter: ``--all`` was given with ``--cursor``, or the
            cursor is longer than any cursor a page serves.
    """
    if cursor is not None and len(cursor) > PAGE_CURSOR_MAX_LENGTH:
        raise typer.BadParameter(tr("cli.page.cursor_invalid"))
    if all_rows:
        if cursor is not None:
            raise typer.BadParameter(tr("cli.page.all_with_cursor"))
        return page_items(lambda next_cursor: fetch(limit or PAGE_LIMIT_MAX, next_cursor)), None
    page = fetch(limit, cursor)
    return tuple(page.items), page.next_cursor


def page_more_line(next_cursor: str | None) -> str | None:
    """The line telling how to read the rows after this page, or ``None`` when none follow."""
    if next_cursor is None:
        return None
    return tr("cli.page.more", cursor=next_cursor)
