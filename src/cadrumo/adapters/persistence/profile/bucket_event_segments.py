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
from ....domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType, bucket_event_order_key

#: Object-key prefix of an appended segment; the rest of the key is the segment id.
SEGMENT_KEY_PREFIX = "segment:"


def event_segment_id(event_ids: Iterable[str]) -> str:
    """Return the id of the segment holding exactly ``event_ids``: the SHA-256 of the sorted ids."""
    return sha256_hex("\n".join(sorted(event_ids)).encode())


def event_segment_object_key(segment_id: str) -> str:
    """Return the object key a segment is stored under."""
    return f"{SEGMENT_KEY_PREFIX}{segment_id}"


#: Lookup every segment carries, so the segments no lookup names yet can be counted. A store whose
#: segments were written before each event carried its own routes does not have it, so it is adopted again.
SEGMENT_LOOKUP = "bucket-event:segment-of-keyed-events"

#: Payload entry by which an event anchored on one object names a ledger transaction.
_NAMED_TRANSACTION_ENTRY = "transaction_id"

#: Payload entry naming the modelo an event concerns.
_MODELO_ENTRY = "modelo"

#: Lookup every event is routed under, for readers of the whole history in record order.
_EVERY_EVENT_LOOKUP = "bucket-event:every"

#: The events by which a ledger transaction came in through an import or was flagged by one.
_IMPORT_EVENT_TYPES = frozenset(
    {BucketEventType.LEDGER_TRANSACTION_IMPORTED, BucketEventType.LEDGER_IMPORT_DIAGNOSTIC_RECORDED}
)


def event_object_lookup(object_id: str) -> str:
    """Return the lookup that finds the segments holding an event anchored on ``object_id``."""
    return f"bucket-event:object:{object_id}"


def event_named_transaction_lookup(transaction_id: str) -> str:
    """Return the lookup that finds the segments holding an event that names ``transaction_id`` in its payload."""
    return f"bucket-event:names-transaction:{transaction_id}"


def event_every_lookup() -> str:
    """Return the lookup that finds every event, in the order the events were recorded."""
    return _EVERY_EVENT_LOOKUP


def event_modelo_lookup(modelo: str) -> str:
    """Return the lookup that finds the events whose payload names ``modelo``."""
    return f"bucket-event:modelo:{modelo}"


def event_import_lookup(import_batch_id: str) -> str:
    """Return the lookup whose route values are the transactions an import's events concern."""
    return f"bucket-event:import:{import_batch_id}"


def event_issue_lookup(diagnostic_kind: str) -> str:
    """Return the lookup whose route values are the transactions an import diagnostic of ``diagnostic_kind`` flags."""
    return f"bucket-event:issue:{diagnostic_kind}"


def event_import_issue_lookup(import_batch_id: str, diagnostic_kind: str) -> str:
    """Return the lookup of the transactions one import's diagnostic of ``diagnostic_kind`` flags.

    The batch id is length-prefixed, so no pair of values spells another's lookup.
    """
    return f"bucket-event:import-issue:{len(import_batch_id)}:{import_batch_id}:{diagnostic_kind}"


def _payload_text(event: BucketEvent, entry: str) -> str | None:
    value = event.payload.get(entry)
    return value if isinstance(value, str) and value else None


def event_lookups(event: BucketEvent) -> tuple[str, ...]:
    """Return the lookups whose routes name ``event`` itself: by its object, named transaction, modelo and all."""
    lookups = [event_object_lookup(event.object_id), _EVERY_EVENT_LOOKUP]
    named = named_transaction_id(event)
    if named is not None:
        lookups.append(event_named_transaction_lookup(named))
    modelo = _payload_text(event, _MODELO_ENTRY)
    if modelo is not None:
        lookups.append(event_modelo_lookup(modelo))
    return tuple(lookups)


def import_event_lookups(event: BucketEvent) -> tuple[str, ...]:
    """Return the lookups under which an import or import-diagnostic event names its transaction."""
    if event.event_type not in _IMPORT_EVENT_TYPES or event.object_type is not BucketEventObjectType.LEDGER_TRANSACTION:
        return ()
    batch = _payload_text(event, "import_batch_id")
    kind = _payload_text(event, "diagnostic_kind")
    lookups = [event_import_lookup(batch)] if batch is not None else []
    if kind is not None:
        lookups.append(event_issue_lookup(kind))
        if batch is not None:
            lookups.append(event_import_issue_lookup(batch, kind))
    return tuple(lookups)


def named_transaction_id(event: BucketEvent) -> str | None:
    """Return the ledger transaction ``event`` names in its payload while anchored on another object."""
    named = event.payload.get(_NAMED_TRANSACTION_ENTRY)
    return None if named is None or named in ("", event.object_id) else named


def event_route_value(segment_id: str, event_id: str) -> str:
    """Return the route value naming one event: its segment's id followed by its own, both 64 hex digits."""
    return f"{segment_id}{event_id}"


def routed_event(value: str) -> tuple[str, str]:
    """Return the segment id and the event id an :func:`event_route_value` names."""
    return value[:64], value[64:]


def event_segment_routes(segment_id: str, events: Iterable[BucketEvent]) -> tuple[SecureObjectRoute, ...]:
    """Return the lookups a segment is found by: its own, then each event's.

    An event is routed under every lookup of :func:`event_lookups` with a value
    naming the event, and under those of :func:`import_event_lookups` with the
    transaction it concerns as the value, so those reads need no decryption.
    The event routes follow the events' order, so the route ids a write is
    given keep the order the events occurred in, and a page of one object's
    events read by route id is in that order.
    """
    routes = [SecureObjectRoute(lookup_key=SEGMENT_LOOKUP, value=segment_id)]
    for event in sorted(events, key=bucket_event_order_key):
        value = event_route_value(segment_id, event.event_id)
        routes.extend(SecureObjectRoute(lookup_key=lookup, value=value) for lookup in event_lookups(event))
        routes.extend(
            SecureObjectRoute(lookup_key=lookup, value=event.object_id) for lookup in import_event_lookups(event)
        )
    return tuple(routes)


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
