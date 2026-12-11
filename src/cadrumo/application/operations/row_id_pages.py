"""Pages of a store whose rows are served newest first by their stored row id.

A store that keeps one encrypted object per row serves them by row id: a row
keeps its id when it is rewritten, so the order is the order the rows were
first stored in, and the id is the row's own identity. The page's sort key is
``(row_id,)``, descending. ``fetch`` reads at most ``limit`` rows stored before
a row id, or the newest rows for ``None``, in one bounded query.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from .page_contract import PAGE_LIMIT_MAX, PageCursorRefusedError, PagePosition, encode_page_cursor, served_page

__all__ = ["RowIdPageFetch", "RowIdPageSelect", "filtered_row_id_page", "row_id_page"]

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


type RowIdPageSelect[RowT, ItemT] = Callable[[Sequence[RowT]], Sequence[ItemT | None]]
"""Answer, for a batch of rows in order, the item each serves, or ``None`` for a row the listing leaves out."""


def filtered_row_id_page[RowT, ItemT](
    fetch: RowIdPageFetch[RowT],
    select: RowIdPageSelect[RowT, ItemT],
    *,
    position: PagePosition,
    scan_limit: int = PAGE_LIMIT_MAX,
) -> tuple[tuple[ItemT, ...], str | None]:
    """Serve the rows ``select`` keeps, newest first, reading at most ``scan_limit`` stored rows.

    The rows are read and judged a batch of at most ``limit`` at a time, so
    whatever ``select`` looks up for its batch it can look up in one keyed
    read. A page stops when it holds ``limit`` items or when it has read
    ``scan_limit`` rows, so its cost does not grow with the rows the listing
    leaves out: a page can then hold fewer than ``limit`` items, even none,
    while its cursor names where reading continues. The cursor is ``None``
    only when every stored row has been read.

    Raises:
        PageCursorRefusedError: The cursor, though bound to this operation and
            profile, does not name a row id.
        ValueError: ``select`` answered for a different number of rows than
            it was given.
    """
    before = _before_row_id(position)
    served: list[ItemT] = []
    scanned = 0
    last: int | None = None
    while scanned < scan_limit:
        chunk = min(position.limit, scan_limit - scanned)
        fetched = fetch(before, chunk)
        kept = select(tuple(row for _row_id, row in fetched))
        if len(kept) != len(fetched):
            raise ValueError("a page selection answers for every row it is given")
        for (row_id, _row), item in zip(fetched, kept, strict=True):
            last = row_id
            scanned += 1
            if item is not None:
                served.append(item)
            if len(served) == position.limit:
                break
        if len(served) == position.limit:
            break
        if len(fetched) < chunk:
            return tuple(served), None
        before = last
    if last is None:
        return tuple(served), None
    return tuple(served), encode_page_cursor((last,), operation=position.operation, profile_id=position.profile_id)
