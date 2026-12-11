"""One page of a profile's bucket events, read by key and continued by a cursor bound to its filters.

A history read names the events it wants by a :class:`BucketEventSelection`
the store keeps keyed routes for, and narrows them further with a filter. The
page serves the kept events newest recorded first. Its cursor names the
operation, the profile and a digest of the filters it was served for, so it
continues only the read it came from.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final
from uuid import UUID

from ..core.errors.hierarchy import InternalInvariantError
from ..core.hashing import canonical_json_bytes, sha256_hex
from ..domain.buckets.event import BucketEvent
from ..domain.buckets.protocols import BucketEventKeyedReaderProtocol, BucketEventSelection
from .operations.page_contract import (
    PageCursorRefusedError,
    PageRequest,
    encode_page_cursor,
    page_position,
)

_FILTER_DIGEST_LENGTH: Final = 32


def bucket_event_filter_digest(filters: Mapping[str, object]) -> str:
    """Return the digest a cursor carries for the filters of the read it continues."""
    return sha256_hex(canonical_json_bytes(dict(filters)))[:_FILTER_DIGEST_LENGTH]


def keyed_bucket_event_reader(repository: object) -> BucketEventKeyedReaderProtocol:
    """Return ``repository`` as a keyed reader; every profile store reads its events by key.

    Raises:
        InternalInvariantError: The composition bound a history that cannot read by key.
    """
    if not isinstance(repository, BucketEventKeyedReaderProtocol):
        raise InternalInvariantError("a paged history read needs an event history that reads by key")
    return repository


def bucket_event_page(
    repository: BucketEventKeyedReaderProtocol,
    *,
    selection: BucketEventSelection,
    keep: Callable[[BucketEvent], bool],
    request: PageRequest,
    operation: str,
    profile_id: UUID,
    filter_digest: str,
) -> tuple[tuple[BucketEvent, ...], str | None]:
    """Return one page of the kept events newest recorded first, and the cursor of the page after it.

    Raises:
        PageCursorRefusedError: The cursor is malformed or altered, another
            operation or profile served it, or it continues a read with other filters.
    """
    position = page_position(request, operation=operation, profile_id=profile_id)
    before: int | None = None
    if position.after is not None:
        match position.after:
            case (str() as served_for, int() as last) if served_for == filter_digest:
                before = last
            case _:
                raise PageCursorRefusedError
    page = repository.page_events(selection=selection, keep=keep, before=before, limit=position.limit)
    next_cursor = (
        None
        if page.next_before is None
        else encode_page_cursor((filter_digest, page.next_before), operation=operation, profile_id=profile_id)
    )
    return page.events, next_cursor


__all__ = ["bucket_event_filter_digest", "bucket_event_page", "keyed_bucket_event_reader"]
