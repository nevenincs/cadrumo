"""The page contract: bounded requests, cursors bound to their operation and profile, stable pages."""

from __future__ import annotations

import base64
from collections.abc import Callable
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from cadrumo.application.operations.page_contract import (
    PAGE_LIMIT_DEFAULT,
    PAGE_LIMIT_MAX,
    PageCursorRefusedError,
    PagePosition,
    PageRequest,
    PageResult,
    encode_page_cursor,
    page_position,
    served_page,
)
from cadrumo.core.errors.error_codes import ErrorCategory, get_registered_error_code
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years

PROFILE = UUID("11111111-1111-4111-8111-111111111111")
OTHER_PROFILE = UUID("22222222-2222-4222-8222-222222222222")
OPERATION = "ledger.example.list"

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


class _Row(BaseModel):
    day: str
    row_id: str


def _key(row: _Row) -> tuple[str, str]:
    return (row.day, row.row_id)


def _position(request: PageRequest, profile: UUID = PROFILE) -> PagePosition:
    return page_position(request, operation=OPERATION, profile_id=profile)


def _fetch(store: list[_Row], position: PagePosition, *, descending: bool = False) -> list[_Row]:
    """Play a store held in the listing's order: the ``limit + 1`` rows strictly after the position's key."""
    if position.after is None:
        return store[: position.limit + 1]
    after = tuple(member for member in position.after if isinstance(member, str))
    assert len(after) == len(position.after), "these rows' keys are text only"
    following = [row for row in store if (_key(row) < after if descending else _key(row) > after)]
    return following[: position.limit + 1]


def test_a_request_without_limit_serves_the_default_and_a_larger_limit_is_refused() -> None:
    assert PageRequest().limit == PAGE_LIMIT_DEFAULT == 50
    assert PageRequest(limit=PAGE_LIMIT_MAX).limit == 500
    with pytest.raises(ValidationError):
        PageRequest(limit=PAGE_LIMIT_MAX + 1)
    with pytest.raises(ValidationError):
        PageRequest(limit=0)


def test_a_cursor_names_the_key_it_was_minted_for() -> None:
    cursor = encode_page_cursor((f"{_anchor_year()}-01-02", 7, "row-9"), operation=OPERATION, profile_id=PROFILE)
    position = _position(PageRequest(limit=10, cursor=cursor))
    assert position.after == (f"{_anchor_year()}-01-02", 7, "row-9")
    assert position.limit == 10


@pytest.mark.parametrize(
    ("operation", "profile"),
    [("ledger.other.list", PROFILE), (OPERATION, OTHER_PROFILE)],
)
def test_a_cursor_of_another_operation_or_profile_is_refused(operation: str, profile: UUID) -> None:
    cursor = encode_page_cursor(("a", "b"), operation=operation, profile_id=profile)
    with pytest.raises(PageCursorRefusedError):
        _position(PageRequest(cursor=cursor))


def _altered_key(cursor: str) -> str:
    body, _, digest = cursor.partition(".")
    forged = base64.urlsafe_b64encode(b'["z","b"]').decode("ascii").rstrip("=")
    assert forged != body
    return f"{forged}.{digest}"


@pytest.mark.parametrize(
    "tamper",
    [
        _altered_key,
        lambda cursor: cursor[:-1] + ("0" if cursor[-1] != "0" else "1"),
        lambda cursor: cursor.partition(".")[0],
        lambda cursor: "." + cursor.partition(".")[2],
        lambda cursor: "%%%%." + cursor.partition(".")[2],
        lambda cursor: cursor + "=",
    ],
)
def test_an_altered_or_malformed_cursor_is_refused(tamper: Callable[[str], str]) -> None:
    cursor = encode_page_cursor(("a", "b"), operation=OPERATION, profile_id=PROFILE)
    with pytest.raises(PageCursorRefusedError):
        _position(PageRequest(cursor=tamper(cursor)))


@pytest.mark.parametrize("payload", [b'{"a":1}', b"[]", b"[true]", b"[1.5]", b'[["a"]]', b"not json"])
def test_a_cursor_whose_key_is_not_text_and_integers_is_refused(payload: bytes) -> None:
    body = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    with pytest.raises(PageCursorRefusedError):
        _position(PageRequest(cursor=f"{body}.{'0' * 32}"))


def test_the_cursor_refusal_is_a_registered_keyed_refusal() -> None:
    registered = get_registered_error_code(PageCursorRefusedError())
    assert registered.code == "REFUSED_PAGE_CURSOR"
    assert registered.category is ErrorCategory.REFUSED
    assert registered.message_key == "errors.refused.refused_page_cursor"


def test_a_sort_key_that_cannot_be_a_cursor_is_refused_when_minted() -> None:
    with pytest.raises(ValueError, match="text and integers"):
        encode_page_cursor((), operation=OPERATION, profile_id=PROFILE)
    with pytest.raises(ValueError, match="too long"):
        encode_page_cursor(("x" * 600,), operation=OPERATION, profile_id=PROFILE)


def _rows(count: int) -> list[_Row]:
    return [_Row(day=f"{_anchor_year()}-01-{1 + index % 28:02d}", row_id=f"r{index:05d}") for index in range(count)]


@pytest.mark.parametrize("descending", [False, True])
def test_following_cursors_serves_every_row_once_while_rows_are_written_between_pages(descending: bool) -> None:
    year = _anchor_year()
    store = sorted(_rows(173), key=_key, reverse=descending)
    served: list[str] = []
    written: list[_Row] = []
    request = PageRequest(limit=20)
    pages = 0
    while True:
        position = _position(request)
        items, cursor = served_page(_fetch(store, position, descending=descending), position=position, key=_key)
        assert len(items) <= 20
        served.extend(row.row_id for row in items)
        pages += 1
        if cursor is None:
            break
        # A write between pages: one row lands after the cursor, one before it.
        last = items[-1]
        # Each late row sorts past every row already in the store, so it lands after the cursor.
        late_day = f"{year}-03-{pages:02d}" if not descending else f"{year - 1}-11-{30 - pages:02d}"
        late = _Row(day=late_day, row_id=f"late{pages:03d}")
        early = _Row(day=f"{year - 1}-12-01" if not descending else f"{year}-02-01", row_id=f"early{pages:03d}")
        written.extend((late, early))
        store = sorted([*store, late, early], key=_key, reverse=descending)
        assert _key(late) != _key(last)
        request = PageRequest(limit=20, cursor=cursor)
    assert len(served) == len(set(served)), "no row is served twice"
    original = {row.row_id for row in _rows(173)}
    assert original <= set(served), "no row present at the start is skipped"
    assert {row.row_id for row in written if row.row_id.startswith("late")} <= set(served)
    assert not any(row_id.startswith("early") for row_id in served)


def test_the_default_page_serves_at_most_fifty_rows_and_a_working_cursor() -> None:
    store = sorted(_rows(120), key=_key)
    position = _position(PageRequest())
    items, cursor = served_page(_fetch(store, position), position=position, key=_key)
    assert len(items) == 50
    assert cursor is not None
    following = _position(PageRequest(cursor=cursor))
    more, _ = served_page(_fetch(store, following), position=following, key=_key)
    assert more[0] == store[50]


def test_a_store_that_reads_past_its_page_is_refused() -> None:
    position = _position(PageRequest(limit=2))
    with pytest.raises(ValueError, match="one row past"):
        served_page(_rows(4), position=position, key=_key)


def test_a_page_result_carries_items_and_the_next_cursor() -> None:
    class _RowPage(PageResult[_Row]):
        pass

    page = _RowPage(items=tuple(_rows(2)))
    assert page.next_cursor is None
    assert set(_RowPage.model_json_schema()["properties"]) == {"items", "next_cursor"}
