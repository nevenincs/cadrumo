"""One encrypted object per record, with a counted head, for a profile store that grows.

A store that kept all of a profile's records in one encrypted document had to
decrypt and rewrite the whole document for every read and every change, so
each cost grew with the store. :class:`KeyedRowStore` keeps each record as its
own object under a key derived from the record's id, beside one head object
that every mutation rewrites guarded on the revision its caller read. Writers
are therefore serialised as the one document serialised them, a total is one
keyed read of the head, and a read of one record, a batch of records or one
page reads only those rows: pages come newest first by the row's storage id,
which a row keeps when it is rewritten.

A store written before its records had rows still holds the one document
under the bucket id. Reads refuse it until :meth:`KeyedRowStore.adopt_stored_layout`
turns it into rows, once, when the profile is opened; the adoption commits
only when the namespace then holds exactly a row for each record.

Core types: :class:`~cadrumo.adapters.persistence.storage.envelope.contract.Envelope`,
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, Field, NonNegativeInt
from sqlalchemy import select

from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex
from ....core.i18n.render import tr
from ....core.logging import get_logger
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, SecureObjectRoute, SecureObjectWrite
from ....core.time.clock import now
from ..storage.crypto.encrypted_columns import secure_object_key_digest
from ..storage.errors import PersistenceError, SecureObjectRevisionConflictError
from ..storage.sql.secure_object_records import SecureObjectDeletion
from ..storage.sql.tables import secure_objects_table
from .secure_enveloped_document import decode_enveloped_payload
from .store_upgrade import ProfileStoreNeedsUpgradeError

if TYPE_CHECKING:
    from sqlalchemy import Connection

    from ..storage.secure_object_namespaces import SecureObjectNamespaceDefinition
    from ..storage.sql.secure_object_records import SecureObjectRecord
    from ..storage.sql.secure_objects import SecureObjectRepository

__all__ = ["ROW_CHUNK", "KeyedRowHead", "KeyedRowLayout", "KeyedRowStore", "keyed_row_namespace_object_key"]

_log = get_logger(__name__)
#: Rows per read when every record or a batch of records is read, under SQLite's bound-variable ceiling.
ROW_CHUNK: Final = 500
_REVISION_CONFLICT_LOCALE_KEY: Final = "errors.fail.fail_storage_secure_object_revision_conflict"


class KeyedRowHead(BaseModel):
    """The one object every mutation of a store rewrites, so concurrent mutations meet one revision."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: str = Field(min_length=1)
    row_count: NonNegativeInt


@dataclass(frozen=True, slots=True)
class KeyedRowLayout[RowT: BaseModel]:
    """How one store's records are keyed, checked and found.

    Attributes:
        definition: The registered namespace the rows, the head and any
            legacy document share.
        store: The store's name in an upgrade refusal and in logs.
        row_type: The record model of one row.
        prefix: The text before ``:`` in a row's object key.
        id_field: The record field naming the record, after the prefix.
        row_bucket: The profile a record says it belongs to, or ``None`` when
            the record does not say; a row naming another profile is refused.
        routes: The keyed lookups a record is found by, replaced with every
            write of its row.
        legacy_type: The one-document model a store written before rows holds.
        legacy_field: The field of that document holding its records.
    """

    definition: SecureObjectNamespaceDefinition
    store: str
    row_type: type[RowT]
    prefix: str
    id_field: str
    row_bucket: Callable[[RowT], str | None]
    routes: Callable[[RowT], tuple[SecureObjectRoute, ...]]
    legacy_type: type[BaseModel]
    legacy_field: str

    @property
    def head_key(self) -> str:
        """Return the object key of the store's head."""
        return f"{self.prefix}-head"

    def row_key(self, record_id: str) -> str:
        """Return the object key of one record's row."""
        return f"{self.prefix}:{record_id}"

    def record_id(self, row: RowT) -> str:
        """Return the id a record is keyed by."""
        value = getattr(row, self.id_field)
        if not isinstance(value, str) or not value:
            raise PersistenceError(f"a {self.store} record names no id")
        return value


def keyed_row_namespace_object_key[RowT: BaseModel](
    payload: bytes, bucket_id: str, *, layout: KeyedRowLayout[RowT]
) -> str:
    """Return the key a decrypted object of a keyed-row namespace is stored under.

    The namespace holds one row per record and the head, and in a store
    written before records had rows, one document holding them all under the
    bucket id.
    """
    envelope = json.loads(payload.decode(UTF_8_ENCODING))
    document = envelope.get("payload") if isinstance(envelope, dict) else None
    if not isinstance(document, dict):
        raise PersistenceError(f"a stored {layout.store} object carries no document")
    record_id = document.get(layout.id_field)
    if isinstance(record_id, str) and layout.legacy_field not in document:
        return layout.row_key(record_id)
    if "row_count" in document:
        return layout.head_key
    return bucket_id


class KeyedRowStore[RowT: BaseModel]:
    """One profile's records, one encrypted object each, with the counted head.

    Bound to one profile: every row read is checked to carry this store's key
    and, where the record says, this profile.
    """

    def __init__(
        self,
        *,
        objects: SecureObjectRepository,
        layout: KeyedRowLayout[RowT],
        bucket_id: str,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """Bind the store's layout to one profile's secure objects."""
        self._objects = objects
        self._layout = layout
        self._bucket_id = bucket_id
        self._mutation_writer = mutation_writer
        self._layout_ready = False

    @property
    def objects(self) -> SecureObjectRepository:
        """Return the secure-object backend the rows are kept in."""
        return self._objects

    @property
    def _namespace(self) -> str:
        return self._layout.definition.namespace

    def _require_row_layout(self) -> None:
        """Refuse a store still holding its one document; a read never adopts it."""
        if self._layout_ready:
            return
        if self._objects.exists(self._namespace, self._bucket_id):
            raise ProfileStoreNeedsUpgradeError(store=self._layout.store)
        self._layout_ready = True

    def _decode_row(self, record: SecureObjectRecord) -> RowT:
        layout = self._layout
        row = decode_enveloped_payload(
            record.payload, definition=layout.definition, model_type=layout.row_type, object_key=layout.store
        )
        owner = layout.row_bucket(row)
        if (owner is not None and owner != self._bucket_id) or record.object_key != secure_object_key_digest(
            layout.row_key(layout.record_id(row))
        ):
            raise PersistenceError(f"a stored {layout.store} row is filed under another key or profile")
        return row

    def _head(self) -> tuple[KeyedRowHead, str]:
        layout = self._layout
        record = self._objects.load(
            self._namespace,
            layout.head_key,
            expected_class=layout.definition.sensitivity,
            max_supported_version=layout.definition.schema_version,
        )
        if record is None:
            return KeyedRowHead(bucket_id=self._bucket_id, row_count=0), ABSENT_SECURE_OBJECT_REVISION_ID
        head = decode_enveloped_payload(
            record.payload, definition=layout.definition, model_type=KeyedRowHead, object_key=layout.head_key
        )
        if head.bucket_id != self._bucket_id:
            raise PersistenceError(f"the {layout.store} head belongs to another profile")
        return head, str(record.revision_id)

    def page(self, *, before_row_id: int | None, limit: int) -> tuple[tuple[int, RowT], ...]:
        """Return at most ``limit`` records stored before ``before_row_id``, newest first, with their row ids."""
        self._require_row_layout()
        head_key = secure_object_key_digest(self._layout.head_key)
        # The head shares the namespace, so one extra row covers it.
        fetched = self._objects.page_records(
            self._namespace,
            before_row_id=before_row_id,
            limit=limit + 1,
            expected_class=self._layout.definition.sensitivity,
            max_supported_version=self._layout.definition.schema_version,
        )
        rows = tuple((row_id, self._decode_row(record)) for row_id, record in fetched if record.object_key != head_key)
        return rows[:limit]

    def load_all(self) -> tuple[RowT, ...]:
        """Return every record, oldest first, read a bounded batch at a time."""
        rows: list[RowT] = []
        before: int | None = None
        while page := self.page(before_row_id=before, limit=ROW_CHUNK):
            rows.extend(row for _, row in page)
            before = page[-1][0]
        rows.reverse()
        return tuple(rows)

    def get(self, record_id: str) -> RowT | None:
        """Return the record with ``record_id``, read by its key, or ``None``."""
        self._require_row_layout()
        record = self._objects.load(
            self._namespace,
            self._layout.row_key(record_id),
            expected_class=self._layout.definition.sensitivity,
            max_supported_version=self._layout.definition.schema_version,
        )
        return None if record is None else self._decode_row(record)

    def get_many(self, record_ids: Collection[str]) -> Mapping[str, RowT]:
        """Return the stored records among ``record_ids``, one keyed read per batch; absent ids are left out."""
        self._require_row_layout()
        wanted = tuple(dict.fromkeys(record_ids))
        found: dict[str, RowT] = {}

        def refuse(_keys: tuple[str, ...]) -> None:
            raise ProfileStoreNeedsUpgradeError(store=self._layout.store)

        for start in range(0, len(wanted), ROW_CHUNK):
            for record in self._objects.load_many_current(
                self._namespace,
                (self._layout.row_key(record_id) for record_id in wanted[start : start + ROW_CHUNK]),
                expected_class=self._layout.definition.sensitivity,
                current_version=self._layout.definition.schema_version,
                refuse_legacy=refuse,
            ):
                row = self._decode_row(record)
                found[self._layout.record_id(row)] = row
        return found

    def routed(self, lookup_keys: Sequence[str]) -> Mapping[str, tuple[str, ...]]:
        """Return the record ids each lookup finds, every lookup in one keyed read per batch."""
        self._require_row_layout()
        return self._objects.routed_values_many(self._namespace, lookup_keys)

    def row_count(self) -> int:
        """Return how many records the store holds, as its head counts them."""
        self._require_row_layout()
        return self._head()[0].row_count

    def mutation_revision(self) -> str:
        """Return the head's revision, which the next mutation is guarded on."""
        self._require_row_layout()
        return self._head()[1]

    def commit_if_revision(
        self,
        *,
        inserted: Sequence[RowT] = (),
        replaced: Sequence[RowT] = (),
        removed: Sequence[str] = (),
        expected_revision_id: str,
        extra_writes: tuple[SecureObjectWrite, ...] = (),
    ) -> None:
        """Commit row changes and sibling writes iff the head is still at ``expected_revision_id``.

        A new row must be absent, so a record is never written twice under one
        id; the head carries the changed row count.

        Raises:
            SecureObjectRevisionConflictError: Another mutation committed since
                the head was read.
        """
        self._require_row_layout()
        layout = self._layout
        if any(layout.row_bucket(row) not in {None, self._bucket_id} for row in (*inserted, *replaced)):
            raise PersistenceError(f"a {layout.store} row belongs to another profile")
        head, revision = self._head()
        if revision != expected_revision_id:
            raise SecureObjectRevisionConflictError(
                tr(_REVISION_CONFLICT_LOCALE_KEY),
                context={
                    "namespace": self._namespace,
                    "expected_revision_id": expected_revision_id,
                    "current_revision_id": revision,
                    "reason": f"the {layout.store} store changed since it was read",
                },
                translated_message=_REVISION_CONFLICT_LOCALE_KEY,
            )
        count = head.row_count + len(inserted) - len(removed)
        writes = (
            *(self._row_write(row, expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID) for row in inserted),
            *(self._row_write(row, expected_revision_id=None) for row in replaced),
            self._head_write(count, expected_revision_id=expected_revision_id),
            *extra_writes,
        )
        deletions = tuple(
            SecureObjectDeletion(
                namespace=self._namespace,
                hashed_object_key=secure_object_key_digest(layout.row_key(record_id)),
                expected_revision_id=None,
            )
            for record_id in removed
        )

        def write() -> None:
            self._objects.apply_batch(writes, deletions)

        if self._mutation_writer is None:
            write()
        else:
            self._mutation_writer(write)

    def adopt_stored_layout(self) -> None:
        """Turn a stored one-document store into one row per record, once, in one transaction.

        The document is removed in the transaction that writes its records as
        rows and the head, guarded on the revision it was read at, and the
        transaction commits only when the namespace holds exactly a row for
        each record: the same count and the same digest of their sorted keys.
        A store already adopted costs one probe.
        """
        layout = self._layout
        record = self._objects.load(
            self._namespace,
            self._bucket_id,
            expected_class=layout.definition.sensitivity,
            max_supported_version=layout.definition.schema_version,
        )
        if record is None:
            self._layout_ready = True
            return
        document = decode_enveloped_payload(
            record.payload, definition=layout.definition, model_type=layout.legacy_type, object_key=layout.store
        )
        if getattr(document, "bucket_id", None) != self._bucket_id:
            raise PersistenceError(f"the stored {layout.store} document belongs to another profile")
        held = tuple(getattr(document, layout.legacy_field))
        records = tuple(row for row in held if isinstance(row, layout.row_type))
        if len(records) != len(held):
            raise PersistenceError(f"the stored {layout.store} document holds a record of another kind")
        keys = sorted(secure_object_key_digest(layout.row_key(layout.record_id(row))) for row in records)
        if len(set(keys)) != len(keys):
            raise PersistenceError(f"the stored {layout.store} document repeats a record")
        expected_digest = sha256_hex(b"".join(keys))
        writes = (
            *(self._row_write(row, expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID) for row in records),
            self._head_write(len(records), expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID),
        )
        deletion = SecureObjectDeletion(
            namespace=self._namespace,
            hashed_object_key=secure_object_key_digest(self._bucket_id),
            expected_revision_id=str(record.revision_id),
        )
        namespace = self._namespace

        def verify(session: Connection) -> None:
            head_key = secure_object_key_digest(layout.head_key)
            stored = sorted(
                bytes(key)
                for (key,) in session.execute(
                    select(secure_objects_table.c.object_key).where(secure_objects_table.c.namespace == namespace)
                )
                if bytes(key) != head_key
            )
            if len(stored) != len(keys) or sha256_hex(b"".join(stored)) != expected_digest:
                raise PersistenceError(f"the {layout.store} rows do not name exactly the stored records")

        self._objects.apply_batch(writes, (deletion,), update_routing=verify)
        self._layout_ready = True
        _log.info(
            "stored records given rows store=%s entries=%d membership_sha256=%s",
            layout.store,
            len(records),
            expected_digest,
        )

    def _row_write(self, row: RowT, *, expected_revision_id: str | None) -> SecureObjectWrite:
        return self._enveloped_write(
            self._layout.row_key(self._layout.record_id(row)),
            row,
            expected_revision_id=expected_revision_id,
            routes=self._layout.routes(row),
        )

    def _head_write(self, row_count: int, *, expected_revision_id: str) -> SecureObjectWrite:
        return self._enveloped_write(
            self._layout.head_key,
            KeyedRowHead(bucket_id=self._bucket_id, row_count=row_count),
            expected_revision_id=expected_revision_id,
            routes=None,
        )

    def _enveloped_write(
        self,
        object_key: str,
        payload: BaseModel,
        *,
        expected_revision_id: str | None,
        routes: tuple[SecureObjectRoute, ...] | None,
    ) -> SecureObjectWrite:
        from ..storage.envelope.contract import Envelope

        definition = self._layout.definition
        envelope = Envelope.for_payload_type(type(payload))(
            schema_version=definition.schema_version,
            written_at=now(),
            classification=definition.sensitivity,
            payload=payload,
        )
        return SecureObjectWrite(
            namespace=definition.namespace,
            object_key=object_key,
            classification=definition.sensitivity,
            schema_version=definition.schema_version,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode(UTF_8_ENCODING),
            expected_revision_id=expected_revision_id,
            routes=routes,
        )
