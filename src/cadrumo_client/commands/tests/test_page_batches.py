"""The client batch helper follows cursors until a page names none."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from cadrumo_client.commands.page_batches import PageCursorRepeatedError, awaited_page_items, page_items, pages

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


@dataclass(frozen=True)
class _Page:
    items: tuple[int, ...]
    next_cursor: str | None


def _paged(rows: tuple[int, ...], size: int, asked: list[str | None]):
    def fetch(cursor: str | None) -> _Page:
        asked.append(cursor)
        start = 0 if cursor is None else int(cursor)
        end = start + size
        return _Page(items=rows[start:end], next_cursor=str(end) if end < len(rows) else None)

    return fetch


def test_every_row_is_read_once_in_order() -> None:
    asked: list[str | None] = []
    rows = tuple(range(11))
    assert page_items(_paged(rows, 4, asked)) == rows
    assert asked == [None, "4", "8"]


def test_an_empty_listing_reads_one_page() -> None:
    asked: list[str | None] = []
    assert page_items(_paged((), 4, asked)) == ()
    assert asked == [None]


def test_a_repeated_cursor_stops_the_reading() -> None:
    def fetch(cursor: str | None) -> _Page:
        return _Page(items=(1,), next_cursor="same")

    with pytest.raises(PageCursorRepeatedError):
        list(pages(fetch))


def test_an_awaited_read_serves_every_row_once_in_order() -> None:
    asked: list[str | None] = []
    rows = tuple(range(11))

    async def fetch(cursor: str | None) -> _Page:
        asked.append(cursor)
        start = 0 if cursor is None else int(cursor)
        end = start + 4
        return _Page(items=rows[start:end], next_cursor=str(end) if end < len(rows) else None)

    assert asyncio.run(awaited_page_items(fetch)) == rows
    assert asked == [None, "4", "8"]


def test_an_awaited_read_stops_at_a_repeated_cursor() -> None:
    async def fetch(cursor: str | None) -> _Page:
        return _Page(items=(1,), next_cursor="same")

    with pytest.raises(PageCursorRepeatedError):
        asyncio.run(awaited_page_items(fetch))
