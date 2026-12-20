"""Encrypted secure-object write and revision-lineage implementation."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, cast

from sqlalchemy import Connection, bindparam, delete, insert, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError

from .....core.classification.policies import SensitivityClass
from .....core.hashing import sha256_hex
from .....core.i18n.render import tr
from .....core.secure_object_write import (
    ABSENT_SECURE_OBJECT_REVISION_ID,
    DEFAULT_WRITE_PROVENANCE,
    SecureObjectRevisionAssertion,
    SecureObjectRoute,
    SecureObjectWrite,
)
from .....core.time.utc import validate_utc_aware
from ..crypto.encrypted_columns import (
    HashedLookup,
    SecureObjectCallKeys,
    encrypt_secure_object_payload,
    secure_object_key_digest,
    secure_object_payload_aad,
)
from ..errors import RepositoryError, SecureObjectRevisionConflictError
from .secure_object_crypto import derive_revision_id
from .secure_object_records import SecureObjectDeletion
from .secure_object_schema import build_revision_ancestor_ids, parse_revision_ancestor_ids
from .session import session_scope
from .tables import secure_namespace_generation_table, secure_object_route_table, secure_objects_table

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from ..secure_object_namespaces import SecureObjectNamespaceDefinition

_DEFAULT_WRITE_PROVENANCE = DEFAULT_WRITE_PROVENANCE
_DEFAULT_CONFLICT_POLICY = "last-write-wins"
_CAS_CONFLICT_POLICY = "compare-and-swap"

#: Digests per ``IN (...)`` slice of a batched object-key read (previous-write
#: metadata, batch existence). Well under SQLite's bound-variable ceiling, and
#: large enough that a 20k-row batch costs ~40 reads instead of 20k.
OBJECT_KEY_SELECT_CHUNK = 500


def namespace_revision_id(namespace: str, generation: int) -> str:
    """Return the revision id a namespace holds after ``generation`` committed changes."""
    return sha256_hex(f"secure-namespace-generation\t{namespace}\t{generation}".encode())


def read_namespace_generation(session: Connection, namespace: str) -> int:
    """Return how many committed transactions changed ``namespace``, zero when none did."""
    generation = session.execute(
        select(secure_namespace_generation_table.c.generation).where(
            secure_namespace_generation_table.c.namespace == namespace
        )
    ).scalar_one_or_none()
    return 0 if generation is None else int(generation)


def routed_lookups_held(session: Connection, namespace: str, lookup_keys: Sequence[str]) -> frozenset[str]:
    """Return those of ``lookup_keys`` that find an object of ``namespace``, read in the caller's transaction.

    A batch precondition calls it under the batch's write reservation, so a
    lookup it does not find cannot be routed before the batch commits.
    """
    digest_to_lookup = _lookup_by_digest(lookup_keys)
    digests = tuple(digest_to_lookup)
    held: set[str] = set()
    for start in range(0, len(digests), OBJECT_KEY_SELECT_CHUNK):
        statement = (
            select(secure_object_route_table.c.lookup_key)
            .where(
                secure_object_route_table.c.namespace == namespace,
                secure_object_route_table.c.lookup_key.in_(digests[start : start + OBJECT_KEY_SELECT_CHUNK]),
            )
            .distinct()
        )
        held.update(digest_to_lookup[bytes(digest)] for digest in session.execute(statement).scalars())
    return frozenset(held)


def _lookup_by_digest(lookup_keys: Sequence[str]) -> dict[bytes, str]:
    """Digest every lookup text under one sub-key resolution, keyed by its digest."""
    if not lookup_keys:
        return {}
    return {digest: lookup_key for lookup_key, digest in HashedLookup.compute_many(lookup_keys).items()}


def advance_namespace_generations(session: Connection, namespaces: set[str]) -> None:
    """Count this transaction as one change of each namespace in ``namespaces``.

    Called by every path that inserts, updates or deletes a secure-object row,
    inside the transaction that does so: the counter and the rows commit or
    roll back together, so a reader never sees one without the other.
    """
    table = secure_namespace_generation_table
    for namespace in sorted(namespaces):
        counted = sqlite_insert(table).values(namespace=namespace, generation=1)
        session.execute(
            counted.on_conflict_do_update(
                index_elements=[table.c.namespace], set_={"generation": table.c.generation + 1}
            )
        )


class _PreviousRowMetadata(NamedTuple):
    """Revision lineage of the stored row a write supersedes."""

    row_id: int
    revision_id: str | None
    revision_ancestor_ids: tuple[str, ...]
    payload_hash: str | None


class _PendingSecureObjectWrite(NamedTuple):
    """One normalised write: UTC-validated instant plus its pre-computed key digest."""

    namespace: str
    object_key_digest: bytes
    classification: SensitivityClass
    schema_version: int
    written_at: datetime
    payload: bytes
    payload_hash: str
    ciphertext_hash: str
    write_provenance: str
    source_event_id: str | None
    expected_revision_id: str | None
    routes: tuple[SecureObjectRoute, ...] | None = None


#: Object keys per ``IN (...)`` slice, well under SQLite's bound-variable ceiling.
_ROUTE_KEY_CHUNK = 500
#: Routes one insert statement carries: four bound values each, under SQLite's
#: ceiling of 32,766 bound variables.
_ROUTE_INSERT_ROWS = 8000
_ROUTE_INSERT = "INSERT INTO secure_object_route (namespace, object_key, lookup_key, value) VALUES "
_ROUTE_INSERT_ROW = "(?, ?, ?, ?)"
_STORED_DIGEST = HashedLookup()


def replace_routes_of_objects(
    session: Connection, routes_by_object: Mapping[tuple[str, bytes], Sequence[SecureObjectRoute]]
) -> None:
    """Make each object's routes its keyed lookups, in statements that do not grow with the objects.

    ``routes_by_object`` maps ``(namespace, object key digest)`` to the routes
    that object is found by from now on. A route an object no longer has is
    removed and a new one inserted, a slice of keys at a time; a route it keeps
    stays as stored, with its id, so a page of the objects one lookup finds
    keeps its order while they are rewritten. New routes are inserted in the
    order they are given, so their ids keep the order a writer chose for them.
    """
    # One sub-key resolution for the whole call rather than one per route: each
    # resolution rechecks the profile session and its storage root.
    lookups = [route.lookup_key for routes in routes_by_object.values() for route in routes]
    digests = HashedLookup.compute_many(lookups) if lookups else {}
    wanted: dict[tuple[str, bytes], dict[tuple[bytes, str], None]] = {
        target: dict.fromkeys((digests[route.lookup_key], route.value) for route in routes)
        for target, routes in routes_by_object.items()
    }
    by_namespace: dict[str, list[bytes]] = {}
    for namespace, object_key_digest in routes_by_object:
        by_namespace.setdefault(namespace, []).append(object_key_digest)
    dropped: list[int] = []
    kept: dict[tuple[str, bytes], set[tuple[bytes, str]]] = {target: set() for target in routes_by_object}
    for namespace, digests in by_namespace.items():
        for start in range(0, len(digests), _ROUTE_KEY_CHUNK):
            stored = session.execute(
                select(
                    secure_object_route_table.c.id,
                    secure_object_route_table.c.object_key,
                    secure_object_route_table.c.lookup_key,
                    secure_object_route_table.c.value,
                ).where(
                    secure_object_route_table.c.namespace == namespace,
                    secure_object_route_table.c.object_key.in_(digests[start : start + _ROUTE_KEY_CHUNK]),
                )
            )
            for route_id, object_key, lookup_key, value in stored:
                target = (namespace, bytes(object_key))
                route = (bytes(lookup_key), value)
                if route in wanted[target] and route not in kept[target]:
                    kept[target].add(route)
                else:
                    dropped.append(route_id)
    for start in range(0, len(dropped), _ROUTE_KEY_CHUNK):
        session.execute(
            delete(secure_object_route_table).where(
                secure_object_route_table.c.id.in_(dropped[start : start + _ROUTE_KEY_CHUNK])
            )
        )
    # The statement below binds its values itself, so the column's own check of a
    # stored digest is made here, once for each object.
    rows = [
        (namespace, object_key, lookup_key, value)
        for (namespace, object_key_digest), routes in wanted.items()
        for object_key in (_STORED_DIGEST.process_bind_param(object_key_digest, session.dialect),)
        for lookup_key, value in routes
        if (lookup_key, value) not in kept[(namespace, object_key_digest)]
    ]
    # The route count is kept by a trigger, and SQLite pays for a trigger once
    # per statement run as well as per row: sixty thousand routes bound one row
    # at a time cost ten times what they cost in a handful of statements. The
    # values are the digests and ids computed above, bound as they are.
    for start in range(0, len(rows), _ROUTE_INSERT_ROWS):
        part = rows[start : start + _ROUTE_INSERT_ROWS]
        session.exec_driver_sql(
            _ROUTE_INSERT + ", ".join((_ROUTE_INSERT_ROW,) * len(part)),
            tuple(value for row in part for value in row),
        )


def replace_object_routes(
    session: Connection,
    *,
    namespace: str,
    object_key_digest: bytes,
    routes: Sequence[SecureObjectRoute],
) -> None:
    """Make ``routes`` the keyed lookups of one stored object, inside the caller's transaction.

    A route the object keeps stays as stored, with its id; see
    :func:`replace_routes_of_objects`.
    """
    replace_routes_of_objects(session, {(namespace, object_key_digest): routes})


class RowcountResult(Protocol):
    """Structural result shape for SQLAlchemy DML rowcount checks."""

    rowcount: int


class SecureObjectWriteOperations:
    """Cohesive encrypted write, batch-DML, and revision-lineage operations.

    The concrete repository owns construction, registration policy, session
    freshness, and read decoding. This sibling owns the one write funnel that
    every public mutation reaches, keeping encryption, lineage, and guarded
    DML together without exposing another repository surface.
    """

    if TYPE_CHECKING:
        # Supplied by the concrete repository that mixes these operations in.
        # Declared for the checker only so the mixin never shadows the host's
        # runtime definitions.
        _engine: Engine
        _mutation_writer: Callable[[Callable[[], None]], None] | None

        def _check_session_freshness(self, namespace: str | None = None) -> None: ...

        def _registered_namespace_definition(self, namespace: str) -> SecureObjectNamespaceDefinition | None: ...

        def _enforce_registered_write_policy(
            self,
            *,
            namespace: str,
            classification: SensitivityClass,
            schema_version: int,
            object_key: str | None = None,
        ) -> None: ...

    def save(
        self,
        *,
        namespace: str,
        object_key: str,
        classification: SensitivityClass,
        schema_version: int,
        written_at: datetime,
        payload: bytes,
        write_provenance: str = _DEFAULT_WRITE_PROVENANCE,
        source_event_id: str | None = None,
        expected_revision_id: str | None = None,
    ) -> None:
        """Encrypt and upsert one byte payload keyed by a natural string id.

        The natural ``object_key`` is HMAC-digested at the column
        boundary. To upsert against a pre-computed digest (e.g. when
        restoring an archive bundle whose natural key was lost in the
        original HMAC), use
        :meth:`~adapters.persistence.storage.sql.secure_object_writes.SecureObjectWriteOperations._save_internal`
        instead.

        Args:
            namespace: The storage namespace to write into.
            object_key: Natural string identifier for this record. Digested
                via HMAC before being stored on disk.
            classification: The
                :class:`~core.classification.policies.SensitivityClass`
                for this record.
            schema_version: Envelope schema version to stamp on the row.
            written_at: UTC-aware write timestamp. A naive or
                offset-bearing instant is refused: the SQLite column drops
                ``tzinfo``, so it would not recompute the revision it was
                stored under.
            payload: Plaintext envelope bytes. Encrypted at the column boundary.
            write_provenance: Human-readable string identifying the write origin.
            source_event_id: Optional opaque domain-event identifier for audit trails.
            expected_revision_id: Optional optimistic-concurrency guard.
        """
        self._check_session_freshness(namespace)
        self._save_internal(
            namespace=namespace,
            key=object_key,
            classification=classification,
            schema_version=schema_version,
            written_at=written_at,
            payload=payload,
            write_provenance=write_provenance,
            source_event_id=source_event_id,
            expected_revision_id=expected_revision_id,
        )

    def save_many(self, writes: tuple[SecureObjectWrite, ...]) -> None:
        """Encrypt and upsert several payloads in one SQL unit of work."""
        self.apply_batch(writes)

    def namespace_payload_hashes(
        self, namespace: str, *, digests: tuple[bytes, ...] | None = None
    ) -> dict[bytes, str | None]:
        """Return ``{object_key_digest: payload_hash}`` for every row in ``namespace``.

        A decryption-free scan of the ``object_key`` (HMAC digest) and
        ``payload_hash`` columns, for diff-based writers that persist a
        namespace as one row per logical entry: an entry whose freshly-serialised
        ``payload_hash`` matches the stored value is unchanged and need not be
        rewritten. The digest is the same value
        :func:`secure_object_key_digest` produces for the entry's natural key,
        so a caller compares ``secure_object_key_digest(key)`` against these
        keys without decrypting anything. Pass digests to read only addressed
        rows when reconciling one bucket in a shared namespace.
        """
        self._check_session_freshness(namespace)
        columns = secure_objects_table.c
        query = select(columns.object_key, columns.payload_hash).where(columns.namespace == namespace)
        with session_scope(self._engine) as session:
            if digests is None:
                return {key: value for key, value in session.execute(query)}
            result: dict[bytes, str | None] = {}
            for start in range(0, len(digests), OBJECT_KEY_SELECT_CHUNK):
                chunk = digests[start : start + OBJECT_KEY_SELECT_CHUNK]
                result.update(
                    (key, value) for key, value in session.execute(query.where(columns.object_key.in_(chunk)))
                )
            return result

    def content_epoch(self, *, excluding: frozenset[str] = frozenset()) -> str:
        """Return a digest that changes whenever any stored object or ledger index row of this store changes.

        A digest of the namespace write counters in one read transaction: every
        insert, update or deletion of an object advances its namespace's
        counter inside its own transaction, and ledger index rows change only
        in such a transaction, so a reader keyed on the epoch never serves a
        result computed from rows that have since changed. The cost does not
        depend on how many objects are stored. ``excluding`` names namespaces
        the reader provably never reads, whose counters the digest leaves out.
        """
        self._check_session_freshness()
        with session_scope(self._engine) as session:
            return self._content_epoch_in_session(session, excluding)

    @staticmethod
    def _content_epoch_in_session(session: Connection, excluding: frozenset[str]) -> str:
        table = secure_namespace_generation_table
        digest = hashlib.sha256()
        for namespace, generation in session.execute(
            select(table.c.namespace, table.c.generation).order_by(table.c.namespace)
        ):
            if namespace not in excluding:
                digest.update(f"{namespace}\t{generation}\n".encode())
        return digest.hexdigest()

    def namespace_revision(self, namespace: str) -> str:
        """Return a revision id that changes whenever any row of ``namespace`` is written or deleted.

        One indexed read of the namespace's write counter, whatever the number
        of rows. Assert it inside a batch with a ``whole_namespace``
        :class:`~core.secure_object_write.SecureObjectRevisionAssertion`.
        """
        self._check_session_freshness(namespace)
        with session_scope(self._engine) as session:
            return namespace_revision_id(namespace, read_namespace_generation(session, namespace))

    def routed_values(self, namespace: str, lookup_key: str) -> tuple[str, ...]:
        """Return, in order, the values of the objects of ``namespace`` found by ``lookup_key``.

        One indexed read, whatever the number of objects stored. The lookup
        text is digested under the store's lookup key before it is compared.
        """
        self._check_session_freshness(namespace)
        with session_scope(self._engine) as session:
            statement = (
                select(secure_object_route_table.c.value)
                .where(
                    secure_object_route_table.c.namespace == namespace,
                    secure_object_route_table.c.lookup_key == lookup_key,
                )
                .order_by(secure_object_route_table.c.value)
            )
            return tuple(dict.fromkeys(str(value) for value in session.execute(statement).scalars()))

    def routed_values_many(self, namespace: str, lookup_keys: Sequence[str]) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``lookup_keys``, the ordered values :meth:`routed_values` returns for it.

        One indexed ``IN (...)`` read per key slice answers every lookup, where
        a :meth:`routed_values` call per key costs one session and one
        statement each. Each lookup text is digested as the ``lookup_key``
        column stores it, and a row is handed back to the text whose digest it
        carries. A lookup nothing is found by maps to an empty tuple.
        """
        self._check_session_freshness(namespace)
        digest_to_lookup = _lookup_by_digest(lookup_keys)
        found: dict[str, list[str]] = {lookup_key: [] for lookup_key in digest_to_lookup.values()}
        if not digest_to_lookup:
            return dict[str, tuple[str, ...]]()
        digests = tuple(digest_to_lookup)
        with session_scope(self._engine) as session:
            for start in range(0, len(digests), OBJECT_KEY_SELECT_CHUNK):
                statement = (
                    select(secure_object_route_table.c.lookup_key, secure_object_route_table.c.value)
                    .where(
                        secure_object_route_table.c.namespace == namespace,
                        secure_object_route_table.c.lookup_key.in_(digests[start : start + OBJECT_KEY_SELECT_CHUNK]),
                    )
                    .order_by(secure_object_route_table.c.value)
                )
                for digest, value in session.execute(statement):
                    found[digest_to_lookup[bytes(digest)]].append(str(value))
        return {lookup_key: tuple(dict.fromkeys(values)) for lookup_key, values in found.items()}

    def apply_batch(
        self,
        writes: tuple[SecureObjectWrite, ...],
        deletions: tuple[SecureObjectDeletion, ...] = (),
        *,
        assertions: tuple[SecureObjectRevisionAssertion, ...] = (),
        expected_content_epoch: str | None = None,
        content_epoch_excluding: frozenset[str] = frozenset(),
        update_routing: Callable[[Connection], None] | None = None,
        precondition: Callable[[Connection], None] | None = None,
    ) -> None:
        """Atomically upsert ``writes`` and remove ``deletions`` in one unit of work.

        The single ``session_scope`` transaction commits every upsert and every
        digest-addressed deletion together, so a diff-based per-row writer (e.g.
        the transaction catalogue) keeps the all-or-nothing guarantee the
        whole-blob ``save`` had — including when the same call must also commit
        sibling-catalogue writes (bucket-event history, invoices) passed in
        ``writes``. A crash mid-batch rolls the whole unit back.

        Deletions are addressed by raw HMAC digest (see
        :class:`SecureObjectDeletion`); the digest passes straight through the
        ``HashedLookup`` column comparison without re-hashing.
        Source assertions are checked under serializable isolation before any
        mutations and remain protected through commit. They never rewrite the
        authoritative source or advance its revision lineage.
        A content epoch also guards changes to row membership and the date index.
        A supplied routing update commits or rolls back with the encrypted rows.
        A ``precondition`` reads sibling tables under the same write reservation
        before any mutation and refuses the batch by raising.
        """
        mutates = bool(writes or deletions)
        guarded = bool(assertions) or expected_content_epoch is not None or precondition is not None
        if update_routing is not None and not mutates:
            raise ValueError("routing updates require a secure object mutation")
        if not (mutates or guarded):
            return
        for write in writes:
            self._enforce_registered_write_policy(
                namespace=write.namespace,
                classification=write.classification,
                schema_version=write.schema_version,
                object_key=write.object_key,
            )
        for removal in deletions:
            self._registered_namespace_definition(removal.namespace)
        for assertion in assertions:
            self._registered_namespace_definition(assertion.namespace)
        self._check_session_freshness()
        # A batch with no writes seals nothing, so it resolves no keys.
        call_keys = SecureObjectCallKeys() if writes else None
        pending = (
            ()
            if call_keys is None
            else tuple(
                self._pending_write(
                    call_keys,
                    namespace=write.namespace,
                    key=write.object_key,
                    classification=write.classification,
                    schema_version=write.schema_version,
                    written_at=write.written_at,
                    payload=write.payload,
                    write_provenance=write.write_provenance,
                    source_event_id=write.source_event_id,
                    expected_revision_id=write.expected_revision_id,
                    routes=write.routes,
                )
                for write in writes
            )
        )

        def commit() -> None:
            self._check_session_freshness()
            with session_scope(self._engine, serializable=guarded) as session:
                self._assert_batch_revisions(session, assertions)
                self._assert_content_epoch(session, expected_content_epoch, content_epoch_excluding)
                if precondition is not None:
                    precondition(session)
                self._write_pending_in_session(session, pending)
                self._delete_batch_rows(session, deletions)
                if update_routing is not None:
                    update_routing(session)

        if mutates:
            self._commit_prepared_mutation(commit)
        else:
            commit()

    def rebuild_routing(self, namespace: str, rebuild: Callable[[Connection], None]) -> None:
        """Write the routing rows derived from ``namespace``'s stored objects, with no object written.

        For a store whose objects arrived without their routing rows. The
        rebuild is admitted like any other commit, runs under the write
        reservation so two rebuilds cannot interleave, and counts as a change
        of the namespace: a reader keyed on its revision or on the content
        epoch sees the rows appear.
        """
        self._registered_namespace_definition(namespace)
        self._check_session_freshness()

        def commit() -> None:
            self._check_session_freshness()
            with session_scope(self._engine, serializable=True) as session:
                rebuild(session)
                advance_namespace_generations(session, {namespace})

        self._commit_prepared_mutation(commit)

    def _assert_content_epoch(self, session: Connection, expected: str | None, excluding: frozenset[str]) -> None:
        if expected is not None and self._content_epoch_in_session(session, excluding) != expected:
            raise SecureObjectRevisionConflictError(
                translated_message="errors.fail.fail_storage_secure_object_revision_conflict",
            )

    def _assert_batch_revisions(
        self, session: Connection, assertions: tuple[SecureObjectRevisionAssertion, ...]
    ) -> None:
        """Check all source assertions inside the original serializable transaction before mutations."""
        by_namespace: dict[str, list[tuple[bytes, str]]] = {}
        for assertion in assertions:
            if assertion.whole_namespace:
                current = namespace_revision_id(
                    assertion.namespace, read_namespace_generation(session, assertion.namespace)
                )
                if current != assertion.expected_revision_id:
                    raise self._revision_conflict(
                        namespace=assertion.namespace,
                        expected_revision_id=assertion.expected_revision_id,
                        current_revision_id=current,
                    )
                continue
            by_namespace.setdefault(assertion.namespace, []).append(
                (secure_object_key_digest(assertion.object_key), assertion.expected_revision_id)
            )
        for namespace, checks in by_namespace.items():
            for start in range(0, len(checks), OBJECT_KEY_SELECT_CHUNK):
                chunk = checks[start : start + OBJECT_KEY_SELECT_CHUNK]
                rows = session.execute(
                    select(secure_objects_table.c.object_key, secure_objects_table.c.revision_id).where(
                        secure_objects_table.c.namespace == namespace,
                        secure_objects_table.c.object_key.in_([key for key, _ in chunk]),
                    )
                )
                revisions = {bytes(key): revision for key, revision in rows}
                for key, expected in chunk:
                    if expected == ABSENT_SECURE_OBJECT_REVISION_ID:
                        matches = key not in revisions
                    else:
                        matches = revisions.get(key) == expected
                    if not matches:
                        raise self._revision_conflict(
                            namespace=namespace, expected_revision_id=expected, current_revision_id=revisions.get(key)
                        )

    def _delete_batch_rows(self, session: Connection, deletions: tuple[SecureObjectDeletion, ...]) -> None:
        """Apply every digest-addressed CAS deletion in the same pending-write transaction."""
        advance_namespace_generations(session, {removal.namespace for removal in deletions})
        for removal in deletions:
            replace_object_routes(
                session, namespace=removal.namespace, object_key_digest=removal.hashed_object_key, routes=()
            )
            statement = delete(secure_objects_table).where(
                secure_objects_table.c.namespace == removal.namespace,
                secure_objects_table.c.object_key == removal.hashed_object_key,
            )
            if removal.expected_revision_id is not None:
                statement = statement.where(secure_objects_table.c.revision_id == removal.expected_revision_id)
            result = cast(CursorResult[Any], session.execute(statement))
            if removal.expected_revision_id is not None and result.rowcount != 1:
                raise self._revision_conflict(
                    namespace=removal.namespace,
                    expected_revision_id=removal.expected_revision_id,
                    current_revision_id=None,
                )

    def _save_internal(
        self,
        *,
        namespace: str,
        key: str | bytes,
        classification: SensitivityClass,
        schema_version: int,
        written_at: datetime,
        payload: bytes,
        write_provenance: str,
        source_event_id: str | None,
        expected_revision_id: str | None,
    ) -> None:
        """Shared secure-object upsert implementation.

        Backs
        :meth:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository.save`
        and
        :meth:`~adapters.persistence.storage.sql.secure_object_writes.SecureObjectWriteOperations._save_internal`.
        """
        self._enforce_registered_write_policy(
            namespace=namespace,
            classification=classification,
            schema_version=schema_version,
            # ``save`` passes the natural string key; raw-key fixtures
            # passes an already-digested ``bytes`` key with no natural form
            # left to check against the namespace's declared grammar.
            object_key=key if isinstance(key, str) else None,
        )
        pending = self._pending_write(
            SecureObjectCallKeys(),
            namespace=namespace,
            key=key,
            classification=classification,
            schema_version=schema_version,
            written_at=written_at,
            payload=payload,
            write_provenance=write_provenance,
            source_event_id=source_event_id,
            expected_revision_id=expected_revision_id,
        )

        def commit() -> None:
            self._check_session_freshness(namespace)
            with session_scope(self._engine) as session:
                self._write_pending_in_session(session, (pending,))

        self._commit_prepared_mutation(commit)

    def _commit_prepared_mutation(self, write: Callable[[], None]) -> None:
        """Admit one complete prepared transaction, including its actual commit."""
        if self._mutation_writer is None:
            write()
        else:
            self._mutation_writer(write)

    def _pending_write(
        self,
        call_keys: SecureObjectCallKeys,
        *,
        namespace: str,
        key: str | bytes,
        classification: SensitivityClass,
        schema_version: int,
        written_at: datetime,
        payload: bytes,
        write_provenance: str,
        source_event_id: str | None,
        expected_revision_id: str | None,
        routes: tuple[SecureObjectRoute, ...] | None = None,
    ) -> _PendingSecureObjectWrite:
        """Normalise one write for the shared funnel.

        ``written_at`` is gated here rather than only on the
        ``SecureObjectWrite`` DTO because the direct ``save`` and
        raw-key fixtures boundaries take a bare ``datetime`` and never
        construct that model. An offset-bearing instant loses its ``tzinfo``
        in the SQLite column while the revision id was derived from the UTC
        instant, so the row would commit and then fail its own read-time
        self-consistency gate for good; refusing it keeps write and read
        deriving one revision from one spelling.

        The natural key is digested once here; the digest is what the
        ``object_key`` HashedLookup column persists, what the previous-row
        read matches on, and what the AEAD associated data binds, so all
        three surfaces provably share one spelling of the row identity.
        ``call_keys`` are the keys the storage call resolved once for all its
        writes, so the session is not resolved again per digest and payload.
        """
        object_key_digest = secure_object_key_digest(key, lookup_key=call_keys.lookup_key)
        instant = validate_utc_aware(written_at)
        payload_wire = encrypt_secure_object_payload(
            payload,
            associated_data=secure_object_payload_aad(namespace, object_key_digest, schema_version),
            key=call_keys.payload_key,
        )
        return _PendingSecureObjectWrite(
            namespace=namespace,
            object_key_digest=object_key_digest,
            classification=classification,
            schema_version=schema_version,
            written_at=instant,
            payload=payload_wire,
            payload_hash=sha256_hex(payload),
            ciphertext_hash=sha256_hex(payload_wire),
            write_provenance=write_provenance,
            source_event_id=source_event_id,
            expected_revision_id=expected_revision_id,
            routes=routes,
        )

    def _write_pending_in_session(
        self,
        session: Connection,
        pending: Sequence[_PendingSecureObjectWrite],
    ) -> None:
        """Single write funnel for save, save_many, apply_batch, and raw-key fixtures.

        Writes execute in caller order with set-based SQL: one previous-
        metadata read per namespace slice, then one ``INSERT`` executemany for
        rows the read proved absent and one lineage-guarded ``UPDATE``
        executemany for rows it proved present. Revision lineage is derived in
        Python from the plaintext and ciphertext this funnel already holds,
        so no per-row round-trip remains.

        A batch that writes the same ``(namespace, object_key)`` twice is
        split at the repeat, so the later write's previous-metadata read runs
        after the earlier write flushed inside the same transaction and the
        revision chain links write to write exactly as sequential saves would.
        """
        chunk: list[_PendingSecureObjectWrite] = []
        seen: set[tuple[str, bytes]] = set()
        for write in pending:
            identity = (write.namespace, write.object_key_digest)
            if identity in seen:
                self._flush_pending_chunk(session, chunk)
                chunk = []
                seen = set()
            chunk.append(write)
            seen.add(identity)
        self._flush_pending_chunk(session, chunk)
        replace_routes_of_objects(
            session,
            {(write.namespace, write.object_key_digest): write.routes for write in pending if write.routes is not None},
        )
        # Counted after the rows: a refused row write then leaves the counter untouched in the same rollback.
        advance_namespace_generations(session, {write.namespace for write in pending})

    def _flush_pending_chunk(
        self,
        session: Connection,
        chunk: Sequence[_PendingSecureObjectWrite],
    ) -> None:
        """Resolve lineage for one duplicate-free chunk and execute its DML."""
        if not chunk:
            return
        previous = self._load_previous_metadata_for_chunk(session, chunk)
        insert_rows: list[dict[str, object]] = []
        update_rows: list[dict[str, object]] = []
        for write in chunk:
            prior = previous.get((write.namespace, write.object_key_digest))
            self._assert_expected_revision(write, prior)
            # Payload encryption and hashes are prepared before admission;
            # only current lineage/CAS facts are resolved under this transaction.
            payload_hash = write.payload_hash
            payload_wire = write.payload
            ciphertext_hash = write.ciphertext_hash
            previous_revision_id = prior.revision_id if prior is not None else None
            previous_payload_hash = prior.payload_hash if prior is not None else None
            revision_id = derive_revision_id(
                namespace=write.namespace,
                object_key=write.object_key_digest,
                schema_version=write.schema_version,
                written_at=write.written_at,
                payload_hash=payload_hash,
                ciphertext_hash=ciphertext_hash,
                previous_revision_id=previous_revision_id,
                previous_payload_hash=previous_payload_hash,
            )
            revision_ancestor_ids = build_revision_ancestor_ids(
                previous_revision_id,
                prior.revision_ancestor_ids if prior is not None else (),
            )
            values: dict[str, object] = {
                "namespace": write.namespace,
                "classification": write.classification.value,
                "schema_version": write.schema_version,
                "written_at": write.written_at,
                "payload": payload_wire,
                "revision_id": revision_id,
                "previous_revision_id": previous_revision_id,
                "revision_ancestor_ids": json.dumps(revision_ancestor_ids),
                "previous_payload_hash": previous_payload_hash,
                "payload_hash": payload_hash,
                "ciphertext_hash": ciphertext_hash,
                "revision_written_at": write.written_at,
                "write_provenance": write.write_provenance,
                "source_event_id": write.source_event_id,
                "conflict_policy": (
                    _CAS_CONFLICT_POLICY if write.expected_revision_id is not None else _DEFAULT_CONFLICT_POLICY
                ),
            }
            if prior is None:
                insert_rows.append({**values, "object_key": write.object_key_digest})
            else:
                update_rows.append(
                    {
                        "b_id": prior.row_id,
                        "b_guard_revision_id": previous_revision_id,
                        **{f"v_{name}": value for name, value in values.items()},
                    },
                )
        self._execute_insert_rows(session, insert_rows)
        self._execute_update_rows(session, update_rows)

    def _load_previous_metadata_for_chunk(
        self,
        session: Connection,
        chunk: Sequence[_PendingSecureObjectWrite],
    ) -> dict[tuple[str, bytes], _PreviousRowMetadata]:
        """Read the revision lineage of every row this chunk supersedes.

        One indexed ``IN (...)`` read per namespace slice replaces the two
        SELECTs the retired per-row funnel issued per write. The stored
        plaintext hash is always present from birth; the payload column is
        AEAD wire bytes, so there is no plaintext to fall back on (and
        hashing the ciphertext would be meaningless).
        """
        by_namespace: dict[str, list[bytes]] = {}
        for write in chunk:
            by_namespace.setdefault(write.namespace, []).append(write.object_key_digest)
        previous: dict[tuple[str, bytes], _PreviousRowMetadata] = {}
        for namespace, digests in by_namespace.items():
            for start in range(0, len(digests), OBJECT_KEY_SELECT_CHUNK):
                rows = session.execute(
                    select(
                        secure_objects_table.c.id,
                        secure_objects_table.c.object_key,
                        secure_objects_table.c.revision_id,
                        secure_objects_table.c.revision_ancestor_ids,
                        secure_objects_table.c.payload_hash,
                    ).where(
                        secure_objects_table.c.namespace == namespace,
                        secure_objects_table.c.object_key.in_(
                            digests[start : start + OBJECT_KEY_SELECT_CHUNK],
                        ),
                    ),
                ).all()
                for row_id, object_key, revision_id, revision_ancestor_ids, payload_hash in rows:
                    digest = bytes(object_key)
                    previous[(namespace, digest)] = _PreviousRowMetadata(
                        row_id=int(row_id),
                        revision_id=revision_id,
                        revision_ancestor_ids=parse_revision_ancestor_ids(revision_ancestor_ids),
                        payload_hash=payload_hash,
                    )
        return previous

    def _assert_expected_revision(
        self,
        write: _PendingSecureObjectWrite,
        prior: _PreviousRowMetadata | None,
    ) -> None:
        """Refuse a compare-and-swap write whose expectation the stored row breaks."""
        expected = write.expected_revision_id
        if expected is None:
            return
        if prior is None:
            if expected != ABSENT_SECURE_OBJECT_REVISION_ID:
                raise self._revision_conflict(
                    namespace=write.namespace,
                    expected_revision_id=expected,
                    current_revision_id=None,
                )
            return
        if expected == ABSENT_SECURE_OBJECT_REVISION_ID or expected != prior.revision_id:
            raise self._revision_conflict(
                namespace=write.namespace,
                expected_revision_id=expected,
                current_revision_id=prior.revision_id,
            )

    def _execute_insert_rows(
        self,
        session: Connection,
        insert_rows: Sequence[dict[str, object]],
    ) -> None:
        """Insert every row the previous-metadata read proved absent.

        A UNIQUE violation here means the row appeared after that read — a
        concurrent writer on the same bucket. A single-row batch attributes
        it exactly as the retired per-row funnel did (a compare-and-swap
        insert becomes a revision conflict); a multi-row batch cannot name
        the colliding row after the failed statement poisons the session, so
        it reports every namespace the batch touched and the whole unit rolls
        back re-runnable.
        """
        if not insert_rows:
            return
        try:
            stored = session.execute(insert(secure_objects_table), list(insert_rows)).rowcount
        except IntegrityError as exc:
            if len(insert_rows) == 1:
                # CAST-RATIONALE-SECURE-OBJECTS-INSERT-ROW-SHAPE: this funnel
                # built the row dicts above; the two fields read back here are
                # always present with these types.
                namespace = cast(str, insert_rows[0]["namespace"])
                conflict_policy = insert_rows[0]["conflict_policy"]
                if conflict_policy == _CAS_CONFLICT_POLICY:
                    raise self._revision_conflict(
                        namespace=namespace,
                        expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID,
                        current_revision_id=None,
                    ) from exc
                namespaces = namespace
            else:
                # CAST-RATIONALE-SECURE-OBJECTS-NAMESPACE-STR: insert_rows is this
                # method's own batch-constructed dict[str, object]; "namespace" is
                # always written as str by the caller that built the row.
                namespaces = ", ".join(sorted({cast(str, row["namespace"]) for row in insert_rows}))
            raise RepositoryError(
                context={
                    "namespace": namespaces,
                    "error_type": type(exc.orig).__name__,
                },
                translated_message="errors.fail.fail_storage_secure_object_upsert",
            ) from exc
        if stored != len(insert_rows):
            # A row the store did not take must not pass as written: the rest of
            # the unit would commit without it. A row written only while absent
            # that did not land lost that guard, as a guarded update that misses does.
            # CAST-RATIONALE-SECURE-OBJECTS-NAMESPACE-STR: as above.
            guarded = sorted(
                cast(str, row["namespace"]) for row in insert_rows if row["conflict_policy"] == _CAS_CONFLICT_POLICY
            )
            if guarded:
                raise self._revision_conflict(
                    namespace=guarded[0],
                    expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID,
                    current_revision_id=None,
                )
            raise RepositoryError(
                context={
                    "namespace": ", ".join(sorted({cast(str, row["namespace"]) for row in insert_rows})),
                    "rows_offered": len(insert_rows),
                    "rows_stored": stored,
                },
                translated_message="errors.fail.fail_storage_secure_object_upsert",
            )

    def _execute_update_rows(
        self,
        session: Connection,
        update_rows: Sequence[dict[str, object]],
    ) -> None:
        """Update every superseded row, guarded on the lineage the batch read.

        Each update matches only while the stored ``revision_id`` still equals
        the one this batch derived its lineage from, so a concurrent writer
        landing between the read and this statement can never be silently
        orphaned from the revision chain — the guarded update misses, the
        shortfall is detected, and the whole unit rolls back with a revision
        conflict naming the row that moved. This is strictly stronger than
        the retired per-row funnel, which only guarded compare-and-swap
        writes and stamped last-write-wins lineage from a potentially stale
        read.
        """
        if not update_rows:
            return
        guarded = [row for row in update_rows if row["b_guard_revision_id"] is not None]
        # A stored row without a revision id cannot be lineage-guarded; the
        # write path has stamped every row from birth, so such a row is
        # pre-existing corruption the read path refuses. Overwriting it keyed
        # on id alone matches the retired funnel's behaviour.
        unguarded = [row for row in update_rows if row["b_guard_revision_id"] is None]
        if guarded:
            self._execute_guarded_update_rows(session, guarded, update_rows)
        if unguarded:
            self._execute_unguarded_update_rows(session, unguarded, update_rows)

    @staticmethod
    def _update_row_values(rows: Sequence[dict[str, object]]) -> dict[str, Any]:
        value_names = [name.removeprefix("v_") for name in rows[0] if name.startswith("v_")]
        return {name: bindparam(f"v_{name}") for name in value_names}

    def _execute_guarded_update_rows(
        self,
        session: Connection,
        guarded: Sequence[dict[str, object]],
        all_rows: Sequence[dict[str, object]],
    ) -> None:
        table = secure_objects_table
        stmt = (
            update(table)
            .where(
                table.c.id == bindparam("b_id"),
                table.c.revision_id == bindparam("b_guard_revision_id"),
            )
            .values(**self._update_row_values(all_rows))
        )
        try:
            # CAST-RATIONALE-SECURE-OBJECTS-SQLALCHEMY-CURSOR-UPDATE:
            # SQLAlchemy types ``Connection.execute()`` as ``Result[Any]``; a DML
            # UPDATE always yields a rowcount-bearing result, and pysqlite
            # accumulates executemany rowcounts across parameter sets.
            result = cast(RowcountResult, session.execute(stmt, guarded))
        except IntegrityError as exc:
            raise self._update_integrity_error(guarded, exc) from exc
        if result.rowcount != len(guarded):
            self._raise_stale_guarded_update(session, guarded)

    def _execute_unguarded_update_rows(
        self,
        session: Connection,
        unguarded: Sequence[dict[str, object]],
        all_rows: Sequence[dict[str, object]],
    ) -> None:
        table = secure_objects_table
        stmt = update(table).where(table.c.id == bindparam("b_id")).values(**self._update_row_values(all_rows))
        try:
            session.execute(stmt, unguarded)
        except IntegrityError as exc:
            raise self._update_integrity_error(unguarded, exc) from exc

    def _update_integrity_error(
        self,
        rows: Sequence[dict[str, object]],
        exc: IntegrityError,
    ) -> RepositoryError:
        """Translate an UPDATE-path IntegrityError into the shared repository error.

        Mirrors :meth:`_execute_insert_rows`'s translation so both DML halves
        of the batch funnel uphold the same ``RepositoryError`` contract on a
        SQL integrity failure, rather than leaking a raw
        :exc:`~sqlalchemy.exc.IntegrityError` to the caller.
        """
        # CAST-RATIONALE-SECURE-OBJECTS-UPDATE-NAMESPACE-STR: rows is this
        # method's own batch-constructed dict[str, object]; "v_namespace" is
        # always written as str by the caller that built the row.
        namespaces = ", ".join(sorted({cast(str, row["v_namespace"]) for row in rows}))
        return RepositoryError(
            context={
                "namespace": namespaces,
                "error_type": type(exc.orig).__name__,
            },
            translated_message="errors.fail.fail_storage_secure_object_upsert",
        )

    def _raise_stale_guarded_update(
        self,
        session: Connection,
        guarded: Sequence[dict[str, object]],
    ) -> None:
        """Name the row whose stored revision moved under a guarded update."""
        # CAST-RATIONALE-SECURE-OBJECTS-ROW-ID-INT: guarded is this method's own
        # batch-constructed dict[str, object]; "b_id" is always the row's int
        # primary key, stamped by the same funnel that built the row.
        row_ids = [cast(int, row["b_id"]) for row in guarded]
        stored: dict[int, str | None] = {}
        for stored_id, stored_revision_id in session.execute(
            select(secure_objects_table.c.id, secure_objects_table.c.revision_id).where(
                secure_objects_table.c.id.in_(row_ids),
            ),
        ):
            stored[int(stored_id)] = stored_revision_id
        for row in guarded:
            # CAST-RATIONALE-SECURE-OBJECTS-ROW-ID-INT: see the identical cast above.
            row_id = cast(int, row["b_id"])
            current = stored.get(row_id)
            if current != row["v_revision_id"]:
                # CAST-RATIONALE-SECURE-OBJECTS-ROW-STR-FIELD: guarded rows are this
                # method's own batch-constructed dict[str, object]; "v_namespace" and
                # "b_guard_revision_id" are always written as str by the caller.
                raise self._revision_conflict(
                    namespace=cast(str, row["v_namespace"]),  # CAST-RATIONALE-SECURE-OBJECTS-ROW-STR-FIELD
                    expected_revision_id=cast(
                        str, row["b_guard_revision_id"]
                    ),  # CAST-RATIONALE-SECURE-OBJECTS-ROW-STR-FIELD
                    current_revision_id=current,
                )
        # The rowcount disagreed but every row now carries the revision this
        # batch wrote — an inconsistency this funnel cannot attribute.
        raise RepositoryError(
            context={
                # CAST-RATIONALE-SECURE-OBJECTS-ROW-STR-FIELD: see the identical cast above.
                "namespace": ", ".join(sorted({cast(str, row["v_namespace"]) for row in guarded})),
                "error_type": "GuardedUpdateRowcountMismatch",
            },
            translated_message="errors.fail.fail_storage_secure_object_upsert",
        )

    def _revision_conflict(
        self,
        *,
        namespace: str,
        expected_revision_id: str,
        current_revision_id: str | None,
    ) -> SecureObjectRevisionConflictError:
        return SecureObjectRevisionConflictError(
            tr("errors.fail.fail_storage_secure_object_revision_conflict"),
            context={
                "namespace": namespace,
                "expected_revision_id": expected_revision_id,
                "current_revision_id": current_revision_id or "",
            },
            translated_message="errors.fail.fail_storage_secure_object_revision_conflict",
        )
