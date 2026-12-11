"""Pages of a store whose rows are served newest first by their stored row id.

A store that keeps one encrypted object per row serves them by row id: a row
keeps its id when it is rewritten, so the order is the order the rows were
first stored in, and the id is the row's own identity. The page's sort key is
``(row_id,)``, descending. ``fetch`` reads at most ``limit`` rows stored before
a row id, or the newest rows for ``None``, in one bounded query.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from .page_contract import PageCursorRefusedError, PagePosition, served_page

__all__ = ["RowIdPageFetch", "row_id_page"]

type RowIdPageFetch[RowT] = Callable[[int | None, int], Sequence[tuple[int, RowT]]]
"""Read at most ``limit`` rows stored before a row id, newest first, each with its row id."""


def _before_row_id(position: PagePosition) -> int | None:
    if position.after is None:
        return None
    match position.after:
        case (int() as row_id,) if row_id > 0:
            return row_id
        case _:
            raise PageCursorRefusedError


def row_id_page[RowT](fetch: RowIdPageFetch[RowT], *, position: PagePosition) -> tuple[tuple[RowT, ...], str | None]:
    """Serve the page ``position`` names, and the cursor of the page after it.

    Raises:
        PageCursorRefusedError: The cursor, though bound to this operation and
            profile, does not name a row id.
    """
    fetched = fetch(_before_row_id(position), position.limit + 1)
    rows, next_cursor = served_page(fetched, position=position, key=lambda row: (row[0],))
    return tuple(row for _row_id, row in rows), next_cursor
