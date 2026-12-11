"""Encrypted SQL repository for the bucket-event-history catalogue.

:class:`BucketEventHistoryRepository` persists
:class:`~domain.buckets.event.BucketEventHistoryCatalogue` through
:class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`, which
handles encrypted BLOB storage and key management for the active profile
bucket. Each stored record is wrapped in an
:class:`~adapters.persistence.storage.envelope.contract.Envelope` at
``FINANCIAL`` :class:`~core.classification.policies.SensitivityClass`.

The write path (``to_secure_object_write`` / ``save`` / ``exists``) composes
:class:`~adapters.persistence.profile.secure_enveloped_document.ProfileEnvelopedModelSecurePersistence`
for the shared envelope-construction mechanic. The read path
(``load`` / ``load_revisioned``) stays hand-rolled here rather than routing
through the shared kernel's generic checks: this repository's classification
and schema-version mismatch errors carry a richer, test-asserted
``translated_message``/``context`` shape distinguishing an outer (SQL-row)
integrity failure from an inner (envelope-payload) classification or version
drift, plus a dedicated schema-drift (``ValidationError``) translation none
of that is part of the shared kernel's generic contract, and collapsing it
would be a silent, observable error-message regression for every caller and
test that depends on the specific translated message.

This concrete repository is the persistence adapter behind the read-side
:class:`~domain.buckets.protocols.BucketEventHistoryRepositoryProtocol`. It lives in
the persistence adapter (not in :mod:`~domain.buckets`) because its
secure-object coupling is SQL/crypto-bound; the domain package owns only the
typed :class:`~domain.buckets.event.BucketEventHistoryCatalogue` model, its
narrow port, and the
:class:`~domain.buckets.event_repository.BucketEventHistoryPersistenceError` boundary error.
The namespace/version constants are redeclared here as the persisted-envelope
contract; the strings are preserved to avoid orphaning persisted envelopes.

See Also:
    :mod:`~domain.buckets`
        Public bucket-event facade that owns the catalogue, event taxonomy, and
        repository protocol.
    :class:`~domain.buckets.event.BucketEventHistoryCatalogue`
        Domain payload encrypted by this repository.
    :class:`~domain.buckets.protocols.BucketEventHistoryRepositoryProtocol`
        Domain port this concrete persistence adapter implements.
    :data:`~adapters.persistence.storage.secure_object_namespaces.BUCKET_EVENT_HISTORY_NAMESPACE`
        Central namespace, sensitivity, schema-version, and singleton-key
        contract for these secure objects.
    :func:`~adapters.persistence.storage.runtime_repository.secure_object_repository_for_active_bucket`
        Runtime storage factory used when no secure-object repository is injected.
    :mod:`~application.bucket_maintenance`
        Application lifecycle surface that records bucket-maintenance events
        through this repository.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex
from ....core.logging import get_logger
from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, SecureObjectWrite
from ....core.time.clock import now
from ....domain.buckets.errors import BucketEventValidationError
from ....domain.buckets.event import BucketEvent, BucketEventHistoryCatalogue, verify_bucket_event_id
from ....domain.buckets.event_repository import BucketEventHistoryPersistenceError
from ..storage.secure_object_namespaces import BUCKET_EVENT_HISTORY_NAMESPACE
from .bucket_event_segments import (
    SEGMENT_LOOKUP,
    BucketEventHistorySegment,
    event_named_transaction_lookup,
    event_object_lookup,
    event_segment_id,
    event_segment_object_key,
    event_segment_routes,
    named_transaction_id,
)
from .secure_enveloped_document import ProfileEnvelopedModelSecurePersistence
from .store_upgrade import ProfileStoreNeedsUpgradeError

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator
    from datetime import datetime

    from ..storage.sql.secure_object_records import SecureObjectRecord

    # pragma: no cover — import-cycle guard
    from ..storage.sql.secure_objects import SecureObjectRepository

_LOGGER = get_logger(__name__)
_NAMESPACE = BUCKET_EVENT_HISTORY_NAMESPACE.namespace
_OBJECT_KEY = BUCKET_EVENT_HISTORY_NAMESPACE.require_default_object_key()
_CATALOGUE_VERSION = BUCKET_EVENT_HISTORY_NAMESPACE.schema_version
_CATALOGUE_SENSITIVITY = BUCKET_EVENT_HISTORY_NAMESPACE.sensitivity
_STORE = "events"
#: Segments read per keyed page, and events stored per segment when a whole history is split.
_SEGMENT_PAGE = 500


class BucketEventHistoryRepository:
    """Repository over encrypted SQL-backed event-history catalogue storage.

    :data:`~adapters.persistence.storage.secure_object_namespaces.BUCKET_EVENT_HISTORY_NAMESPACE`
    is the central profile-local namespace, schema-version, sensitivity, and
    singleton-key contract for the encrypted
    :class:`~domain.buckets.event.BucketEventHistoryCatalogue`. The catalogue
    preserves the append-only
    :class:`~domain.buckets.event.BucketEvent` history, is wrapped in
    :class:`~adapters.persistence.storage.envelope.contract.Envelope`, and is persisted
    through :class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
    The same envelope can be emitted as a
    :class:`~core.secure_object_write.SecureObjectWrite` when sibling
    catalogue updates need one transaction. This class exposes the concrete
    load/save implementation behind
    :class:`~domain.buckets.protocols.BucketEventHistoryRepositoryProtocol`, composing
    :class:`~adapters.persistence.profile.secure_enveloped_document.ProfileEnvelopedModelSecurePersistence`
    for the write-path envelope mechanic (see module docstring for why the
    read path stays separate).
    """

    def __init__(
        self,
        *,
        objects: SecureObjectRepository | None = None,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """Bind to the active profile bucket's secure-object store, or an injected one.

        Args:
            objects: Optional injected secure-object repository (testing seam);
                the active-bucket store is resolved at runtime when ``None``.
            mutation_writer: Optional admission callback around the actual write.
        """
        self._mutation_writer = mutation_writer
        if objects is not None:
            self._objects = objects
        else:
            from ..storage.runtime_repository import secure_object_repository_for_active_bucket

            self._objects = secure_object_repository_for_active_bucket()
        self._storage = ProfileEnvelopedModelSecurePersistence(
            objects=self._objects,
            definition=BUCKET_EVENT_HISTORY_NAMESPACE,
            model_type=BucketEventHistoryCatalogue,
            empty_document=BucketEventHistoryCatalogue,
        )

    @property
    def secure_object_repository(self) -> SecureObjectRepository:
        """Return the secure-object backend used by this catalogue.

        Returns:
            The
            :class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
            backing this repository.
        """
        return self._objects

    def exists(self) -> bool:
        """Return whether any bucket event has been persisted."""
        if self._storage.exists():
            return True
        return any(True for _ in self._stored_objects())

    def load(self) -> BucketEventHistoryCatalogue:
        """Return every persisted event, or an empty catalogue if none is stored.

        Returns:
            The :class:`~domain.buckets.event.BucketEventHistoryCatalogue` of
            the catalogue object and every appended segment.

        Raises:
            :class:`~domain.buckets.event_repository.BucketEventHistoryPersistenceError`: If
                secure-object classification, envelope version, or payload
                validation fails.
        """
        catalogue, _revision_id = self.load_revisioned()
        return catalogue

    def load_revisioned(self) -> tuple[BucketEventHistoryCatalogue, str]:
        """Load every persisted event and the revision of the catalogue object observed.

        The revision guards a writer that stores the whole history back into
        the catalogue object against another such writer. Appended segments
        are objects of their own and need no such guard: nothing rewrites them.
        """
        from ..storage.crypto.encrypted_columns import secure_object_key_digest

        catalogue_digest = secure_object_key_digest(_OBJECT_KEY)
        base = BucketEventHistoryCatalogue()
        revision_id = ABSENT_SECURE_OBJECT_REVISION_ID
        segments: list[tuple[SecureObjectRecord, BucketEventHistorySegment]] = []
        for record in self._stored_objects():
            if bytes(record.object_key) == catalogue_digest:
                base, revision_id = self._decode(record, BucketEventHistoryCatalogue), str(record.revision_id)
            else:
                segments.append((record, self._decode(record, BucketEventHistorySegment)))
        if not segments:
            return base, revision_id
        events = dict(base.events)
        # The earliest record of an event stands, as it does when an append meets a recorded event.
        for _record, segment in sorted(segments, key=lambda item: (item[0].written_at, item[1].segment_id)):
            for event_id, event in segment.events.items():
                recorded = events.setdefault(event_id, event)
                if recorded != event:
                    _LOGGER.error(
                        "bucket event recorded twice with different payload versions event_id=%s kept=%d other=%d",
                        event_id,
                        recorded.payload_version,
                        event.payload_version,
                    )
        # Every member was validated when its object was decoded; the key-match invariant holds by construction.
        return BucketEventHistoryCatalogue.model_construct(events=events), revision_id

    def event(self, event_id: str) -> BucketEvent | None:
        """Return the recorded event ``event_id``, or ``None`` when the history holds none.

        The catalogue object and the object of a write that appended this
        event alone are each read by their key, so the cost does not grow with
        the events recorded since. Only an event appended together with others
        is found by reading every object.
        """
        catalogue = self._keyed(_OBJECT_KEY)
        if catalogue is not None:
            # The earliest record of an event stands, as it does in a whole load.
            recorded = self._decode(catalogue, BucketEventHistoryCatalogue).events.get(event_id)
            if recorded is not None:
                return recorded
        own = self._keyed(event_segment_object_key(event_segment_id((event_id,))))
        if own is not None:
            recorded = self._decode(own, BucketEventHistorySegment).events.get(event_id)
            if recorded is not None:
                return recorded
        return self.load().get(event_id)

    def catalogue_revision(self) -> str:
        """Return the revision of the catalogue object, which every writer of the whole history advances."""
        catalogue = self._keyed(_OBJECT_KEY)
        return ABSENT_SECURE_OBJECT_REVISION_ID if catalogue is None else str(catalogue.revision_id)

    def _keyed(self, object_key: str) -> SecureObjectRecord | None:
        """Read one object of the history by its key, refusing one that cannot be read."""
        from ..storage.errors import ClassificationError, EnvelopeVersionError

        try:
            return self._objects.load(
                _NAMESPACE,
                object_key,
                expected_class=_CATALOGUE_SENSITIVITY,
                max_supported_version=_CATALOGUE_VERSION,
            )
        except (ClassificationError, EnvelopeVersionError) as exc:
            _LOGGER.error("bucket-event-history object integrity error", exc_info=True)
            raise BucketEventHistoryPersistenceError(
                context={"namespace": _NAMESPACE, "error": type(exc).__name__},
                translated_message=getattr(exc, "translated_message", None)
                or "errors.integrity.integrity_storage_validation",
            ) from exc

    def _stored_objects(self) -> Iterator[SecureObjectRecord]:
        """Yield every stored object of the history, refusing one that cannot be read."""
        from ..storage.errors import ClassificationError, EnvelopeVersionError
        from ..storage.sql.secure_object_records import SecureObjectRecord

        try:
            for item in self._objects.iter_records_with_failures(
                _NAMESPACE,
                expected_class=_CATALOGUE_SENSITIVITY,
                max_supported_version=_CATALOGUE_VERSION,
            ):
                if not isinstance(item, SecureObjectRecord):
                    _LOGGER.error("bucket-event-history object cannot be read kind=%s", item.kind.value)
                    raise BucketEventHistoryPersistenceError(
                        context={"namespace": _NAMESPACE, "unreadable": item.kind.value},
                        translated_message="errors.integrity.integrity_storage_validation",
                    )
                yield item
        except (ClassificationError, EnvelopeVersionError) as exc:
            _LOGGER.error("bucket-event-history catalogue integrity error", exc_info=True)
            raise BucketEventHistoryPersistenceError(
                context={"namespace": _NAMESPACE, "object_key": _OBJECT_KEY, "error": type(exc).__name__},
                translated_message=getattr(exc, "translated_message", None)
                or "errors.integrity.integrity_storage_validation",
            ) from exc

    @staticmethod
    def _decode[PayloadT: BaseModel](record: SecureObjectRecord, payload_type: type[PayloadT]) -> PayloadT:
        """Decode one stored object of the history, refusing drift in its envelope or payload."""
        from ..storage.envelope.contract import Envelope
        from ..storage.schema_lineage import (
            inner_envelope_classification_is_expected,
            inner_envelope_version_is_current,
        )

        try:
            envelope = Envelope[PayloadT].for_payload_type(payload_type).model_validate_json(record.payload)
        except ValidationError as exc:
            _LOGGER.error("bucket-event-history catalogue schema drift", exc_info=True)
            raise BucketEventHistoryPersistenceError(
                context={
                    "namespace": _NAMESPACE,
                    "object_key": _OBJECT_KEY,
                },
                translated_message="errors.storage.stored_data_validation_boundary",
            ) from exc
        if not inner_envelope_classification_is_expected(envelope.classification, _CATALOGUE_SENSITIVITY):
            _LOGGER.error(
                "bucket-event-history catalogue classification mismatch classification=%s",
                envelope.classification.value,
            )
            raise BucketEventHistoryPersistenceError(
                context={
                    "namespace": _NAMESPACE,
                    "object_key": _OBJECT_KEY,
                    "classification": envelope.classification.value,
                    "expected": _CATALOGUE_SENSITIVITY.value,
                },
                translated_message="errors.integrity.integrity_storage_classification",
            )
        if not inner_envelope_version_is_current(envelope.schema_version, _CATALOGUE_VERSION):
            _LOGGER.error(
                "bucket-event-history catalogue envelope version mismatch schema_version=%d",
                envelope.schema_version,
            )
            raise BucketEventHistoryPersistenceError(
                context={
                    "namespace": _NAMESPACE,
                    "object_key": _OBJECT_KEY,
                    "schema_version": envelope.schema_version,
                    "expected": _CATALOGUE_VERSION,
                },
                translated_message="errors.integrity.integrity_storage_envelope_version",
            )
        return envelope.payload

    def append_write(self, events: tuple[BucketEvent, ...]) -> SecureObjectWrite:
        """Return the write that appends ``events`` as one object of their own, without committing it.

        The write reads nothing of the stored history: its cost is that of
        the events it carries, however many are recorded. The object's key is
        derived from the event ids, so the same events offered again address
        the same object and are stored once; offered with a different payload
        version they are refused, as an append to a loaded catalogue refuses
        them. A new object is written only while no object has its key.
        """
        from ..storage.envelope.contract import Envelope

        appended: dict[str, BucketEvent] = {}
        for event in events:
            verify_bucket_event_id(event)
            self._require_same_record(appended.get(event.event_id), event)
            appended[event.event_id] = event
        segment = BucketEventHistorySegment(segment_id=event_segment_id(appended), events=appended)
        object_key = event_segment_object_key(segment.segment_id)
        stored = self._objects.load(
            _NAMESPACE,
            object_key,
            expected_class=_CATALOGUE_SENSITIVITY,
            max_supported_version=_CATALOGUE_VERSION,
        )
        expected_revision_id = ABSENT_SECURE_OBJECT_REVISION_ID
        if stored is not None:
            recorded = self._decode(stored, BucketEventHistorySegment).events
            for event_id, event in appended.items():
                self._require_same_record(recorded.get(event_id), event)
            expected_revision_id = str(stored.revision_id)
        envelope = Envelope[BucketEventHistorySegment](
            schema_version=_CATALOGUE_VERSION,
            written_at=now(),
            classification=_CATALOGUE_SENSITIVITY,
            payload=segment,
        )
        return SecureObjectWrite(
            namespace=_NAMESPACE,
            object_key=object_key,
            classification=_CATALOGUE_SENSITIVITY,
            schema_version=_CATALOGUE_VERSION,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode(UTF_8_ENCODING),
            expected_revision_id=expected_revision_id,
            routes=event_segment_routes(segment.segment_id, appended.values()),
        )

    def events_of_objects(self, object_ids: Collection[str]) -> tuple[BucketEvent, ...]:
        """Return the events anchored on any of ``object_ids``, read by key.

        Only the segments that hold such an event are read, so the cost is
        that of the objects asked about, however many events are recorded.

        Raises:
            ProfileStoreNeedsUpgradeError: A stored segment has no lookup yet.
        """
        wanted = frozenset(object_ids)
        return self._events_found(
            (event_object_lookup(object_id) for object_id in sorted(wanted)),
            lambda event: event.object_id in wanted,
        )

    def events_naming_transactions(self, transaction_ids: Collection[str]) -> tuple[BucketEvent, ...]:
        """Return the events anchored elsewhere that name any of ``transaction_ids`` in their payload, read by key.

        Raises:
            ProfileStoreNeedsUpgradeError: A stored segment has no lookup yet.
        """
        wanted = frozenset(transaction_ids)
        return self._events_found(
            (event_named_transaction_lookup(transaction_id) for transaction_id in sorted(wanted)),
            lambda event: named_transaction_id(event) in wanted,
        )

    def _events_found(self, lookups: Iterable[str], keep: Callable[[BucketEvent], bool]) -> tuple[BucketEvent, ...]:
        base = self._require_segment_lookups()
        found: dict[str, tuple[SecureObjectRecord, BucketEventHistorySegment]] = {}
        for lookup in lookups:
            before: int | None = None
            while page := self._objects.page_routed_records(
                _NAMESPACE,
                lookup,
                before_route_id=before,
                limit=_SEGMENT_PAGE,
                expected_class=_CATALOGUE_SENSITIVITY,
                max_supported_version=_CATALOGUE_VERSION,
            ):
                for _route_id, record in page:
                    segment = self._decode(record, BucketEventHistorySegment)
                    found.setdefault(segment.segment_id, (record, segment))
                before = page[-1][0]
        # A history some writer stored whole since the profile was opened is still read, at that history's cost.
        events = {event_id: event for event_id, event in base.events.items() if keep(event)}
        # The earliest record of an event stands, as it does in a whole load.
        for _record, segment in sorted(found.values(), key=lambda item: (item[0].written_at, item[1].segment_id)):
            for event_id, event in segment.events.items():
                if keep(event):
                    events.setdefault(event_id, event)
        return tuple(events.values())

    def _segment_counts(self) -> tuple[int | None, int | None]:
        """Return how many objects the history stores and how many of them the segment lookup finds."""
        return (
            self._objects.namespace_row_count(_NAMESPACE),
            self._objects.routed_row_count(_NAMESPACE, SEGMENT_LOOKUP),
        )

    def _require_segment_lookups(self) -> BucketEventHistoryCatalogue:
        """Return the catalogue object's events, refusing a history holding a segment no lookup names."""
        rows, routed = self._segment_counts()
        catalogue = self._keyed(_OBJECT_KEY)
        if rows is None or routed is None or rows - (0 if catalogue is None else 1) != routed:
            raise ProfileStoreNeedsUpgradeError(store=_STORE)
        if catalogue is None:
            return BucketEventHistoryCatalogue()
        return self._decode(catalogue, BucketEventHistoryCatalogue)

    def adopt_stored_layout(self) -> None:
        """Give every stored event its lookups, once; a history holding them costs three keyed reads.

        Each segment is stored again unchanged with its lookups, and the
        events only the catalogue object holds are stored as segments of
        their own, grouped by the object they are anchored on. Every write
        addresses a key derived from the events it carries, so a run cut
        short is resumed by the next one. The catalogue object is emptied
        last, under its revision, and only once the segments hold every
        event recorded before, by count and by digest of their ids.

        Raises:
            ProfileStoreNeedsUpgradeError: The rewritten history does not agree.
        """
        from ..storage.envelope.contract import Envelope

        rows, routed = self._segment_counts()
        if rows is None or routed is None:
            raise ProfileStoreNeedsUpgradeError(store=_STORE)
        catalogue = self._keyed(_OBJECT_KEY)
        base = (
            BucketEventHistoryCatalogue() if catalogue is None else self._decode(catalogue, BucketEventHistoryCatalogue)
        )
        if rows - (0 if catalogue is None else 1) == routed and not base.events:
            return
        from ..storage.crypto.encrypted_columns import secure_object_key_digest

        catalogue_digest = secure_object_key_digest(_OBJECT_KEY)
        segments = [
            (record, self._decode(record, BucketEventHistorySegment))
            for record in self._stored_objects()
            if bytes(record.object_key) != catalogue_digest
        ]
        segmented = {event_id for _record, segment in segments for event_id in segment.events}
        recorded = segmented | set(base.events)

        def segment_write(
            events: dict[str, BucketEvent], written_at: datetime, expected_revision_id: str
        ) -> SecureObjectWrite:
            segment = BucketEventHistorySegment(segment_id=event_segment_id(events), events=events)
            envelope = Envelope[BucketEventHistorySegment](
                schema_version=_CATALOGUE_VERSION,
                written_at=written_at,
                classification=_CATALOGUE_SENSITIVITY,
                payload=segment,
            )
            return SecureObjectWrite(
                namespace=_NAMESPACE,
                object_key=event_segment_object_key(segment.segment_id),
                classification=_CATALOGUE_SENSITIVITY,
                schema_version=_CATALOGUE_VERSION,
                written_at=envelope.written_at,
                payload=envelope.model_dump_json().encode(UTF_8_ENCODING),
                expected_revision_id=expected_revision_id,
                routes=event_segment_routes(segment.segment_id, events.values()),
            )

        # A segment keeps the instant it was written at: a whole load orders segments by it.
        writes = [
            segment_write(dict(segment.events), record.written_at, str(record.revision_id))
            for record, segment in segments
        ]
        if catalogue is not None:
            by_object: dict[str, dict[str, BucketEvent]] = {}
            for event_id, event in base.events.items():
                if event_id not in segmented:
                    by_object.setdefault(event.object_id, {})[event_id] = event
            for _object_id, events in sorted(by_object.items()):
                event_ids = sorted(events)
                for start in range(0, len(event_ids), _SEGMENT_PAGE):
                    chunk = {event_id: events[event_id] for event_id in event_ids[start : start + _SEGMENT_PAGE]}
                    writes.append(segment_write(chunk, catalogue.written_at, ABSENT_SECURE_OBJECT_REVISION_ID))
        for start in range(0, len(writes), _SEGMENT_PAGE):
            self._write_many(tuple(writes[start : start + _SEGMENT_PAGE]))
        stored = {
            event_id
            for record in self._stored_objects()
            if bytes(record.object_key) != catalogue_digest
            for event_id in self._decode(record, BucketEventHistorySegment).events
        }
        if len(stored) != len(recorded) or _identity_digest(stored) != _identity_digest(recorded):
            raise ProfileStoreNeedsUpgradeError(store=_STORE)
        if catalogue is not None and base.events:
            self._write_many(
                (
                    self.to_secure_object_write(
                        BucketEventHistoryCatalogue(), expected_revision_id=str(catalogue.revision_id)
                    ),
                )
            )
        rows, routed = self._segment_counts()
        if rows is None or routed is None or rows - (0 if catalogue is None else 1) != routed:
            raise ProfileStoreNeedsUpgradeError(store=_STORE)

    def append_events(self, events: tuple[BucketEvent, ...]) -> None:
        """Append ``events`` to the history as one committed unit, reading nothing of what is stored."""
        if events:
            self._write_many((self.append_write(events),))

    @staticmethod
    def _require_same_record(recorded: BucketEvent | None, offered: BucketEvent) -> None:
        """Refuse an event whose id is already recorded with a different payload version."""
        if recorded is None or recorded == offered:
            return
        raise BucketEventValidationError(
            translated_message="errors.error.error_storage_bucket",
            context={
                "event_id": offered.event_id,
                "recorded_payload_version": recorded.payload_version,
                "offered_payload_version": offered.payload_version,
                "payload_versions_agree": False,
            },
        )

    def save(self, catalogue: BucketEventHistoryCatalogue) -> None:
        """Persist ``catalogue`` atomically through the secure-object repository.

        Args:
            catalogue: The
                :class:`~domain.buckets.event.BucketEventHistoryCatalogue` to
                persist.
        """
        self._write_many((self.to_secure_object_write(catalogue),))

    def _write_many(self, writes: tuple[SecureObjectWrite, ...]) -> None:
        def write() -> None:
            self._objects.save_many(writes)

        if self._mutation_writer is None:
            write()
        else:
            self._mutation_writer(write)

    def append_guarded(
        self,
        appender: Callable[[BucketEventHistoryCatalogue], BucketEventHistoryCatalogue],
        *,
        attempts: int = 4,
    ) -> BucketEventHistoryCatalogue:
        """Append through ``appender`` as one revision-guarded unit of work.

        The event history is a SINGLETON row, so appending one event rewrites
        the whole catalogue. Performed unguarded, two callers recording
        DIFFERENT transitions both read the same catalogue and the later write
        discards the earlier event. Nothing detects it: the events are
        content-addressed, so the survivors all look internally consistent and
        the missing one leaves no gap to notice. On an append-only audit trail
        that is the worst shape of loss -- the record reads as complete.

        The write carries the revision the catalogue was READ at, so the
        substrate refuses it if the row moved, and ``appender`` is re-applied to
        the newly-current catalogue. It is therefore called once per attempt and
        MUST be a pure function of what it is handed.

        Args:
            appender: Builds the next catalogue from the current one.
            attempts: Maximum reads before the contention is surfaced.

        Returns:
            The catalogue as written.

        Raises:
            SecureObjectRevisionConflictError: Contention persisted across every
                attempt.
        """
        from ..storage.errors import SecureObjectRevisionConflictError

        last_conflict: SecureObjectRevisionConflictError | None = None
        for _attempt in range(attempts):
            current, revision_id = self.load_revisioned()
            updated = appender(current)
            try:
                self._write_many(
                    (self.to_secure_object_write(updated, expected_revision_id=revision_id),),
                )
            except SecureObjectRevisionConflictError as exc:
                last_conflict = exc
                continue
            return updated
        if last_conflict is not None:
            raise last_conflict
        raise AssertionError("append_guarded exhausted without a conflict")

    def to_secure_object_write(
        self,
        catalogue: BucketEventHistoryCatalogue,
        *,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        """Return the secure-object upsert for ``catalogue`` without committing it.

        The returned
        :class:`~core.secure_object_write.SecureObjectWrite` carries the
        same :class:`~adapters.persistence.storage.envelope.contract.Envelope` and
        :class:`~core.classification.policies.SensitivityClass`
        classification that :meth:`save` would persist directly.
        """
        write = self._storage.to_secure_object_write(catalogue)
        if expected_revision_id is not None:
            return write.model_copy(update={"expected_revision_id": expected_revision_id})
        return write


def _identity_digest(event_ids: Collection[str]) -> str:
    return sha256_hex("\n".join(sorted(event_ids)).encode(UTF_8_ENCODING))


def build_bucket_event_history_repository(*, bucket_id: str) -> BucketEventHistoryRepository:
    """Build the encrypted event-history repository for ``bucket_id``."""
    from ..storage.runtime_repository import secure_object_repository_for_bucket

    return BucketEventHistoryRepository(objects=secure_object_repository_for_bucket(bucket_id))


__all__ = [
    "BucketEventHistoryRepository",
    "build_bucket_event_history_repository",
]
