"""Read every row of a paged operation by following its cursors in batches.

A paged read never serves every row at once; a caller that needs them all,
such as an export, reads page after page until the operation answers with no
``next_cursor``. ``fetch`` reads one page from the cursor it is given (``None``
for the first page) and is the caller's own registered-operation call, so the
request, its ``limit`` and the checks of each completion stay with the caller.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Sequence
from typing import Protocol

__all__ = ["Page", "PageCursorRepeatedError", "awaited_page_items", "page_items", "pages"]


class Page[ItemT](Protocol):
    """What a paged result serves: its rows and the cursor of the page after it."""

    @property
    def items(self) -> Sequence[ItemT]:
        """The page's rows, in the listing's order."""
        ...

    @property
    def next_cursor(self) -> str | None:
        """The cursor of the next page, or ``None`` after the last row."""
        ...


class PageCursorRepeatedError(RuntimeError):
    """The operation answered with a cursor it had already served, so following it would never end."""


def pages[PageT: Page[object]](fetch: Callable[[str | None], PageT]) -> Iterator[PageT]:
    """Yield each page in order, from the first until one names no ``next_cursor``.

    Raises:
        PageCursorRepeatedError: A page names a cursor an earlier page already
            named.
    """
    seen: set[str] = set()
    cursor: str | None = None
    while True:
        page = fetch(cursor)
        yield page
        cursor = page.next_cursor
        if cursor is None:
            return
        if cursor in seen:
            raise PageCursorRepeatedError("a paged read served the same cursor twice")
        seen.add(cursor)


def page_items[ItemT](fetch: Callable[[str | None], Page[ItemT]]) -> tuple[ItemT, ...]:
    """Every row of every page, in the listing's order."""
    return tuple(item for page in pages(fetch) for item in page.items)


async def awaited_page_items[ItemT](fetch: Callable[[str | None], Awaitable[Page[ItemT]]]) -> tuple[ItemT, ...]:
    """Every row of every page, in the listing's order, for a caller whose one-page read is awaited.

    Raises:
        PageCursorRepeatedError: A page names a cursor an earlier page already
            named.
    """
    items: list[ItemT] = []
    seen: set[str] = set()
    cursor: str | None = None
    while True:
        page = await fetch(cursor)
        items.extend(page.items)
        cursor = page.next_cursor
        if cursor is None:
            return tuple(items)
        if cursor in seen:
            raise PageCursorRepeatedError("a paged read served the same cursor twice")
        seen.add(cursor)
