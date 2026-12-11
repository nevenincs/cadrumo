"""The listing options read one page, or every row in batches, and refuse what cannot be read."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
import typer

from ....application.operations.page_contract import PAGE_CURSOR_MAX_LENGTH, PAGE_LIMIT_MAX
from ..page_options import PAGE_OPTIONS, page_more_line, read_cli_page

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_ROWS = tuple(f"row-{index:02d}" for index in range(23))


@dataclass(frozen=True)
class _Page:
    items: tuple[str, ...]
    next_cursor: str | None


class _Listing:
    """A listing of ``_ROWS`` whose cursor is the index of the next row; it records each request."""

    def __init__(self) -> None:
        self.requests: list[tuple[int | None, str | None]] = []

    def __call__(self, limit: int | None, cursor: str | None) -> _Page:
        self.requests.append((limit, cursor))
        start = 0 if cursor is None else int(cursor)
        end = start + (limit or 5)
        return _Page(items=_ROWS[start:end], next_cursor=str(end) if end < len(_ROWS) else None)


def test_one_page_is_read_with_the_options_given() -> None:
    listing = _Listing()

    rows, next_cursor = read_cli_page(listing, limit=None, cursor=None, all_rows=False)
    assert rows == _ROWS[:5]
    assert next_cursor == "5"

    rows, next_cursor = read_cli_page(listing, limit=10, cursor=next_cursor, all_rows=False)
    assert rows == _ROWS[5:15]
    assert next_cursor == "15"
    assert listing.requests == [(None, None), (10, "5")]


def test_all_follows_every_cursor_in_batches_of_the_largest_page_or_the_limit() -> None:
    listing = _Listing()
    rows, next_cursor = read_cli_page(listing, limit=None, cursor=None, all_rows=True)
    assert rows == _ROWS
    assert next_cursor is None
    assert listing.requests == [(PAGE_LIMIT_MAX, None)]

    listing = _Listing()
    rows, _next_cursor = read_cli_page(listing, limit=10, cursor=None, all_rows=True)
    assert rows == _ROWS
    assert listing.requests == [(10, None), (10, "10"), (10, "20")]


def test_all_with_a_cursor_and_an_overlong_cursor_are_refused_before_any_read() -> None:
    listing = _Listing()
    with pytest.raises(typer.BadParameter):
        read_cli_page(listing, limit=None, cursor="5", all_rows=True)
    with pytest.raises(typer.BadParameter):
        read_cli_page(listing, limit=None, cursor="x" * (PAGE_CURSOR_MAX_LENGTH + 1), all_rows=False)
    assert listing.requests == []


def test_the_more_line_names_the_cursor_only_when_rows_follow() -> None:
    line = page_more_line("abc.def")
    assert line is not None
    assert "--cursor abc.def" in line
    assert page_more_line(None) is None


def test_the_options_are_limit_cursor_and_all_with_the_limit_bounded() -> None:
    assert [option.declarations for option in PAGE_OPTIONS] == [("--limit",), ("--cursor",), ("--all",)]
    limit = PAGE_OPTIONS[0]
    assert limit.constraint.minimum == 1
    assert limit.constraint.maximum == PAGE_LIMIT_MAX
