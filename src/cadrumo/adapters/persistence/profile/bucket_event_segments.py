"""Stored form of the bucket events one write appends to the event history.

The event history is append-only, so a write that records events stores them
as one small encrypted object of their own instead of rewriting the object
that holds every earlier event. It works with :class:`BucketEvent`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from pydantic import BaseModel, Field, model_validator

from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.hashing import sha256_hex
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.secure_object_write import SecureObjectRoute
from ....domain.buckets.errors import BucketEventValidationError
from ....domain.buckets.event import BucketEvent

#: Object-key prefix of an appended segment; the rest of the key is the segment id.
SEGMENT_KEY_PREFIX = "segment:"


def event_segment_id(event_ids: Iterable[str]) -> str:
    """Return the id of the segment holding exactly ``event_ids``: the SHA-256 of the sorted ids."""
    return sha256_hex("\n".join(sorted(event_ids)).encode())


def event_segment_object_key(segment_id: str) -> str:
    """Return the object key a segment is stored under."""
    return f"{SEGMENT_KEY_PREFIX}{segment_id}"


#: Lookup every segment carries, so the segments no lookup names yet can be counted.
SEGMENT_LOOKUP = "bucket-event:segment"

#: Payload entry by which an event anchored on one object names a ledger transaction.
_NAMED_TRANSACTION_ENTRY = "transaction_id"


def event_object_lookup(object_id: str) -> str:
    """Return the lookup that finds the segments holding an event anchored on ``object_id``."""
    return f"bucket-event:object:{object_id}"


def event_named_transaction_lookup(transaction_id: str) -> str:
    """Return the lookup that finds the segments holding an event that names ``transaction_id`` in its payload."""
    return f"bucket-event:names-transaction:{transaction_id}"


def named_transaction_id(event: BucketEvent) -> str | None:
    """Return the ledger transaction ``event`` names in its payload while anchored on another object."""
    named = event.payload.get(_NAMED_TRANSACTION_ENTRY)
    return None if named is None or named in ("", event.object_id) else named


def event_segment_routes(segment_id: str, events: Iterable[BucketEvent]) -> tuple[SecureObjectRoute, ...]:
    """Return the lookups a segment is found by: its own, each object anchored, each transaction named."""
    lookups = {SEGMENT_LOOKUP}
    for event in events:
        lookups.add(event_object_lookup(event.object_id))
        named = named_transaction_id(event)
        if named is not None:
            lookups.add(event_named_transaction_lookup(named))
    return tuple(SecureObjectRoute(lookup_key=lookup, value=segment_id) for lookup in sorted(lookups))


class BucketEventHistorySegment(BaseModel):
    """The events one write appended, stored under a key derived from their ids.

    ``segment_id`` is carried in the payload so the object's key can be
    recovered from the decrypted object alone, which a profile export that
    re-addresses every object needs.
    """

    model_config = STRICT_FROZEN_CONFIG

    segment_id: str = Field(min_length=64, max_length=64)
    events: Mapping[str, BucketEvent] = Field(default_factory=dict)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _segment_names_its_events(self) -> BucketEventHistorySegment:
        if any(key != event.event_id for key, event in self.events.items()) or self.segment_id != event_segment_id(
            self.events
        ):
            raise BucketEventValidationError(
                translated_message="errors.error.error_storage_bucket",
                context={"segment_id": self.segment_id, "segment_names_its_events": False},
            )
        return self
