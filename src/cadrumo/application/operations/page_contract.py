"""The one page contract every growing read serves.

A read whose rows grow with the profile serves them a bounded page at a time.
Its request carries :class:`PageRequest`'s ``limit`` and ``cursor``; its result
carries :class:`PageResult`'s ``items`` and ``next_cursor``, which is ``None``
once the last row has been served. There is no unbounded mode: a caller that
wants every row follows ``next_cursor``, through the batch helper of its
language.

The order is stable and total. Each operation names a sort key per row whose
last member is the row's own identity, so no two rows share a key, and a page
starts strictly after the key its cursor names. A row written while a caller
pages is served once if its key falls after the cursor and not at all
otherwise; no row already served repeats and none is skipped.

A cursor is opaque to its caller. It holds the sort key of the last row served
and a digest binding that key to the operation and the exact profile that
served it. :func:`page_position` refuses a cursor that is malformed, altered,
or minted by another operation or profile, with :class:`PageCursorRefusedError`.
The digest is not keyed: it proves a cursor was not handed across operations
or profiles and was not altered by accident, while a caller who forges one can
only choose where to start inside a read it is already admitted to.

A page reads only its own rows. A store that keeps its rows in key order
fetches ``limit + 1`` of them after the position and lets :func:`served_page`
cut the page and mint the next cursor; :func:`rows_after` does the same over a
sequence already held in key order.
"""

from __future__ import annotations

import base64
import binascii
import bisect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Final
from uuid import UUID

from pydantic import BaseModel, Field, StrictInt, StrictStr, TypeAdapter

from ...core.errors.hierarchy import CadrumoError
from ...core.hashing import canonical_json_bytes, sha256_hex

__all__ = [
    "KEYED_NARROWING_MAX",
    "PAGE_CURSOR_MAX_LENGTH",
    "PAGE_LIMIT_DEFAULT",
    "PAGE_LIMIT_MAX",
    "PageCursor",
    "PageCursorRefusedError",
    "PageLimit",
    "PagePosition",
    "PageRequest",
    "PageResult",
    "PageSortKey",
    "encode_page_cursor",
    "keyed_narrowing",
    "page_position",
    "rows_after",
    "served_page",
]

PAGE_LIMIT_DEFAULT: Final = 50
"""Rows a page serves when the request names no ``limit``."""

PAGE_LIMIT_MAX: Final = 500
"""The most rows one page serves; a larger ``limit`` is refused."""

PAGE_CURSOR_MAX_LENGTH: Final = 512
"""The longest cursor accepted, which bounds the sort key it may carry."""

KEYED_NARROWING_MAX: Final = 64
"""The most keys one narrowing names, so its rows always fit one page."""

_DIGEST_LENGTH: Final = 32
_SEPARATOR: Final = "."

type PageSortKeyMember = str | int
type PageSortKey = tuple[PageSortKeyMember, ...]
# A cursor's key as its body decodes: a JSON array of text and integers only.
_CURSOR_KEY: Final = TypeAdapter(tuple[StrictStr | StrictInt, ...])
"""A row's position in a listing's order; its last member is the row's own identity."""

type PageLimit = Annotated[int, Field(ge=1, le=PAGE_LIMIT_MAX, description="Rows to serve at most.")]
type PageCursor = Annotated[
    str,
    Field(
        min_length=1,
        max_length=PAGE_CURSOR_MAX_LENGTH,
        description="Where the page starts: the next_cursor of the page before it.",
    ),
]


class PageCursorRefusedError(CadrumoError):
    """A cursor is malformed, altered, or was served by another operation or profile."""

    def __init__(self) -> None:
        """Name nothing of the cursor, which a caller chose."""
        super().__init__(context={"cause": "page_cursor"})


class PageRequest(BaseModel):
    """The paging fields of a request: at most ``limit`` rows, after ``cursor`` when it is given."""

    limit: PageLimit = PAGE_LIMIT_DEFAULT
    cursor: PageCursor | None = None


class PageResult[ItemT](BaseModel):
    """One page of rows in the listing's order, and the cursor of the page after it."""

    items: tuple[ItemT, ...]
    next_cursor: PageCursor | None = None


@dataclass(frozen=True, slots=True)
class PagePosition:
    """A checked paging request: how many rows, after which key, for which operation and profile."""

    operation: str
    profile_id: UUID
    limit: int
    after: PageSortKey | None


def _binding(operation: str, profile_id: UUID, key: PageSortKey) -> str:
    return sha256_hex(canonical_json_bytes({"key": list(key), "operation": operation, "profile": str(profile_id)}))[
        :_DIGEST_LENGTH
    ]


def _check_key(key: Sequence[object]) -> PageSortKey:
    members: list[PageSortKeyMember] = []
    for member in key:
        if isinstance(member, bool) or not isinstance(member, str | int):
            raise PageCursorRefusedError
        members.append(member)
    if not members:
        raise PageCursorRefusedError
    return tuple(members)


def encode_page_cursor(key: PageSortKey, *, operation: str, profile_id: UUID) -> str:
    """Return the cursor of the page that starts after ``key``, bound to ``operation`` and ``profile_id``.

    Raises:
        ValueError: ``key`` is empty, holds a member that is neither text nor an
            integer, or is too long for a cursor.
    """
    try:
        checked = _check_key(key)
    except PageCursorRefusedError:
        raise ValueError("a page sort key holds text and integers only, and at least one member") from None
    body = base64.urlsafe_b64encode(canonical_json_bytes(list(checked))).decode("ascii").rstrip("=")
    cursor = f"{body}{_SEPARATOR}{_binding(operation, profile_id, checked)}"
    if len(cursor) > PAGE_CURSOR_MAX_LENGTH:
        raise ValueError("a page sort key is too long for a cursor")
    return cursor


def _decode_cursor(cursor: str, *, operation: str, profile_id: UUID) -> PageSortKey:
    body, separator, digest = cursor.partition(_SEPARATOR)
    if not separator or not body or len(digest) != _DIGEST_LENGTH:
        raise PageCursorRefusedError
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        key = _check_key(_CURSOR_KEY.validate_json(raw))
    except (binascii.Error, ValueError):
        raise PageCursorRefusedError from None
    if encode_page_cursor(key, operation=operation, profile_id=profile_id) != cursor:
        raise PageCursorRefusedError
    return key


def page_position(request: PageRequest, *, operation: str, profile_id: UUID) -> PagePosition:
    """Check ``request``'s paging fields for ``operation`` and the exact ``profile_id``.

    Raises:
        PageCursorRefusedError: The cursor is malformed or altered, or another
            operation or profile served it.
    """
    after = (
        None if request.cursor is None else _decode_cursor(request.cursor, operation=operation, profile_id=profile_id)
    )
    return PagePosition(operation=operation, profile_id=profile_id, limit=request.limit, after=after)


def keyed_narrowing(narrowings: Mapping[str, Sequence[object] | None], *, cursor: str | None) -> str | None:
    """Return the name of the one narrowing a list request gives, or ``None`` when it gives none.

    A list narrowed to named keys reads their rows by key and serves them in
    one page, so it takes no cursor, names no key twice, and is narrowed one
    way at a time. Every list that takes such a narrowing checks it here.

    Raises:
        ValueError: More than one narrowing is given, one comes with a
            cursor, or one repeats a key.
    """
    given = [name for name, keys in narrowings.items() if keys is not None]
    if not given:
        return None
    if len(given) > 1:
        raise ValueError(f"a list is narrowed one way at a time, not by {' and '.join(given)}")
    (name,) = given
    keys = narrowings[name]
    if cursor is not None:
        raise ValueError(f"a narrowing by {name} is served in one page, without a cursor")
    if keys is not None and len(set(keys)) != len(keys):
        raise ValueError(f"{name} must not repeat a key")
    return name


def served_page[RowT](
    fetched: Sequence[RowT], *, position: PagePosition, key: Callable[[RowT], PageSortKey]
) -> tuple[tuple[RowT, ...], str | None]:
    """Cut a page from the ``limit + 1`` rows a store fetched after the position, and mint the next cursor.

    ``fetched`` is in the listing's order and starts strictly after
    ``position.after``. The extra row only tells that more follow; it is not
    served.

    Raises:
        ValueError: More than ``limit + 1`` rows were fetched, so the store
            read past its own page.
    """
    if len(fetched) > position.limit + 1:
        raise ValueError("a page fetch reads at most one row past its limit")
    items = tuple(fetched[: position.limit])
    if len(fetched) <= position.limit:
        return items, None
    return items, encode_page_cursor(key(items[-1]), operation=position.operation, profile_id=position.profile_id)


def rows_after[RowT](
    ordered: Sequence[RowT], *, position: PagePosition, key: Callable[[RowT], PageSortKey], descending: bool = False
) -> tuple[RowT, ...]:
    """The ``limit + 1`` rows of ``ordered`` that follow the position, for :func:`served_page`.

    ``ordered`` is in the listing's order: ascending by ``key``, or descending
    with ``descending``. The start is found by bisection, so only the rows
    returned are visited.
    """
    start = 0
    if position.after is not None:
        after = _comparable(position.after)
        if descending:
            start = bisect.bisect_left(ordered, True, key=lambda row: _comparable(key(row)) < after)
        else:
            start = bisect.bisect_right(ordered, after, key=lambda row: _comparable(key(row)))
    return tuple(ordered[start : start + position.limit + 1])


def _comparable(key: PageSortKey) -> tuple[tuple[int, int, str], ...]:
    """``key`` as members that always compare; keys whose members agree in kind keep their own order."""
    return tuple((0, member, "") if isinstance(member, int) else (1, 0, member) for member in key)
