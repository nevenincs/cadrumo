"""Pages of a row-id store that a selection narrows, read a bounded run at a time."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

import pytest

from ..page_contract import PageCursorRefusedError, PageRequest, encode_page_cursor, page_position
from ..row_id_pages import filtered_row_id_page, row_id_page

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_OPERATION = "fixture.rows.list"
_PROFILE = UUID("55555555-5555-4555-8555-555555555555")


class _Store:
    """Rows stored under ids 1..count, served newest first, counting every read."""

    def __init__(self, count: int) -> None:
        self.rows = {row_id: f"row-{row_id}" for row_id in range(1, count + 1)}
        self.reads: list[tuple[int | None, int]] = []

    def fetch(self, before: int | None, limit: int) -> Sequence[tuple[int, str]]:
        self.reads.append((before, limit))
        ids = sorted((row_id for row_id in self.rows if before is None or row_id < before), reverse=True)
        return tuple((row_id, self.rows[row_id]) for row_id in ids[:limit])


def _position(*, limit: int, cursor: str | None = None):
    return page_position(PageRequest(limit=limit, cursor=cursor), operation=_OPERATION, profile_id=_PROFILE)


def _even(rows: Sequence[str]) -> tuple[str | None, ...]:
    return tuple(row if int(row.removeprefix("row-")) % 2 == 0 else None for row in rows)


def _walk(store: _Store, *, limit: int, scan_limit: int, select=_even) -> tuple[list[str], int]:
    served: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        items, cursor = filtered_row_id_page(
            store.fetch, select, position=_position(limit=limit, cursor=cursor), scan_limit=scan_limit
        )
        served.extend(items)
        pages += 1
        if cursor is None:
            return served, pages


def test_a_narrowed_page_serves_the_kept_rows_newest_first_and_continues_after_the_last_one_served() -> None:
    store = _Store(20)

    items, cursor = filtered_row_id_page(store.fetch, _even, position=_position(limit=3))

    assert items == ("row-20", "row-18", "row-16")
    assert cursor == encode_page_cursor((16,), operation=_OPERATION, profile_id=_PROFILE)


def test_following_the_cursors_serves_every_kept_row_once() -> None:
    served, _pages = _walk(_Store(101), limit=7, scan_limit=500)

    assert served == [f"row-{row_id}" for row_id in range(100, 0, -2)]


def test_a_page_stops_after_its_scan_limit_with_fewer_items_and_a_cursor() -> None:
    store = _Store(100)

    items, cursor = filtered_row_id_page(
        store.fetch, lambda rows: (None,) * len(rows), position=_position(limit=10), scan_limit=25
    )

    assert items == ()
    assert cursor == encode_page_cursor((76,), operation=_OPERATION, profile_id=_PROFILE)
    assert store.reads == [(None, 10), (91, 10), (81, 5)]


def test_a_selection_that_keeps_nothing_still_ends_after_a_bounded_number_of_pages() -> None:
    served, pages = _walk(_Store(100), limit=10, scan_limit=25, select=lambda rows: (None,) * len(rows))

    # Four runs of 25 read the hundred rows; the fourth ends on a full run, so
    # a fifth read, of nothing, is what shows the store has no more.
    assert (served, pages) == ([], 5)


def test_an_exhausted_store_ends_with_no_cursor() -> None:
    assert filtered_row_id_page(_Store(0).fetch, _even, position=_position(limit=5)) == ((), None)
    assert filtered_row_id_page(_Store(3).fetch, _even, position=_position(limit=5)) == (("row-2",), None)


def test_a_selection_answering_for_a_different_number_of_rows_is_refused() -> None:
    with pytest.raises(ValueError, match="answers for every row"):
        filtered_row_id_page(_Store(5).fetch, lambda rows: tuple(rows)[:-1], position=_position(limit=5))


def test_a_cursor_naming_no_row_id_is_refused() -> None:
    cursor = encode_page_cursor(("not-a-row-id",), operation=_OPERATION, profile_id=_PROFILE)

    with pytest.raises(PageCursorRefusedError):
        filtered_row_id_page(_Store(5).fetch, _even, position=_position(limit=5, cursor=cursor))
    with pytest.raises(PageCursorRefusedError):
        row_id_page(_Store(5).fetch, position=_position(limit=5, cursor=cursor))
