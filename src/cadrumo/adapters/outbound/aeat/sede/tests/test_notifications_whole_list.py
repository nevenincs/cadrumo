"""Every message AEAT lists is read, although one search shows ten rows.

The register here answers as AEAT does: newest first, ten rows at most, with
the line that says how many the search found. The rows it serves are the real
captured row with another number and date.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, timedelta
from urllib.parse import urlsplit

import pytest

from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ......tests.inventory import FIXTURES_DIR
from ..notifications import (
    NotificationsSnapshot,
    notifications_query_url,
    parse_notifications_query,
    read_remaining_rows,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_PAGE = (FIXTURES_DIR / "aeat-sede" / "notifications-query-results.html").read_text(encoding="utf-8")
_ROW_AT = _PAGE.index('<tr id="filaNum0"')
_ROW = _PAGE[_ROW_AT : _PAGE.index("</tr>", _ROW_AT) + len("</tr>")]
#: The captured row prints its issue date first.
_ROW_ISSUED = re.findall(r"\d{2}-\d{2}-\d{4}", _ROW)[0]
_COUNTS = "Mostrados los registros 1 a 1 de un total de 1"
_ROWS_SHOWN = 10
_UNTIL = date(filing_year_envelope().horizon, 12, 24)
_SINCE = date(_UNTIL.year - 10, 12, 1)
_URL = notifications_query_url(today=_UNTIL)


class _Register:
    """The messages AEAT holds, and each window it was asked for."""

    def __init__(self, issued: list[date], *, newest_first: bool = True, applies_window: bool = True) -> None:
        self._rows = [(f"26{index:011d}", day) for index, day in enumerate(sorted(issued, reverse=newest_first))]
        self._applies_window = applies_window
        self.asked: list[tuple[date, date]] = []

    def page(self, since: date, until: date) -> NotificationsSnapshot:
        self.asked.append((since, until))
        found = [row for row in self._rows if not self._applies_window or since <= row[1] <= until]
        shown = found[:_ROWS_SHOWN]
        rows = "".join(
            _ROW.replace("2699101808461", number).replace(_ROW_ISSUED, f"{day:%d-%m-%Y}") for number, day in shown
        )
        counts = f"Mostrados los registros 1 a {len(shown)} de un total de {len(found)}" if found else ""
        return parse_notifications_query(_PAGE.replace(_ROW, rows).replace(_COUNTS, counts), source_url=_URL)

    async def read(self, since: date, until: date) -> NotificationsSnapshot:
        return self.page(since, until)

    async def whole(self) -> tuple[NotificationsSnapshot, tuple[str, ...]]:
        first = self.page(_SINCE, _UNTIL)
        rows = await read_remaining_rows(first, since=_SINCE, until=_UNTIL, read=self.read)
        return first, tuple(row.certificado_id for row in rows)

    @property
    def numbers(self) -> tuple[str, ...]:
        return tuple(number for number, _day in self._rows)


def _every(days: int, count: int) -> list[date]:
    return [_UNTIL - timedelta(days=days * index) for index in range(count)]


def test_the_page_says_how_many_messages_the_search_found() -> None:
    """The captured line is read, and a total above a thousand keeps its size."""
    captured = parse_notifications_query(_PAGE, source_url=_URL)
    large = parse_notifications_query(
        _PAGE.replace(_COUNTS, "Mostrados los registros 1 a 10 de un total de 1.204"), source_url=_URL
    )

    assert (captured.shown, captured.listed_total) == (1, 1)
    assert (large.shown, large.listed_total) == (10, 1204)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 10, 11, 34, 83])
async def test_every_message_is_read_once_and_in_order(count: int) -> None:
    """The rows past the tenth are read too, without repeating any."""
    register = _Register(_every(40, count))

    first, numbers = await register.whole()

    assert numbers == register.numbers
    assert first.listed_total == count
    # Each further search brings nine new rows: its first is the last one already shown.
    assert len(register.asked) <= 1 + max(0, -(-(count - _ROWS_SHOWN) // 9))


@pytest.mark.asyncio
async def test_messages_issued_on_the_same_day_as_the_last_one_shown_are_not_lost() -> None:
    """A day split between two pages is read whole."""
    register = _Register([*_every(1, 8), *([_UNTIL - timedelta(days=20)] * 6), *_every(100, 3)[1:]])

    _first, numbers = await register.whole()

    assert sorted(numbers) == sorted(register.numbers)


@pytest.mark.asyncio
async def test_another_order_still_gives_every_message() -> None:
    """The counts, not the assumed order, decide that a window is complete."""
    register = _Register(_every(40, 34), newest_first=False)

    _first, numbers = await register.whole()

    assert sorted(numbers) == sorted(register.numbers)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "register",
    [
        pytest.param(lambda: _Register([_UNTIL - timedelta(days=5)] * 14), id="more-than-ten-on-one-day"),
        pytest.param(lambda: _Register(_every(40, 34), applies_window=False), id="window-not-applied"),
    ],
)
async def test_a_list_that_cannot_be_read_whole_keeps_the_total_that_says_so(register: Callable[[], _Register]) -> None:
    """The rows AEAT shows are kept, and its total shows that some are missing."""
    first, numbers = await register().whole()

    assert len(numbers) == _ROWS_SHOWN
    assert first.listed_total is not None
    assert first.listed_total > len(numbers)


def test_a_narrower_window_is_the_same_search() -> None:
    """The reads differ from the first one only in their dates, so the read guard admits them alike."""
    assert urlsplit(_URL).path == urlsplit(notifications_query_url(today=_SINCE)).path
