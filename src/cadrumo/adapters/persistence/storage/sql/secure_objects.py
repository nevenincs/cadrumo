"""Encrypted SQL byte-object repository for sensitive application payloads."""

from __future__ import annotations

from collections.abc import Buffer, Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import NamedTuple, cast, override
from weakref import WeakSet

from sqlalchemy import Connection, Engine, String, bindparam, delete, select, text, type_coerce
from sqlalchemy.engine import Result, Row

from .....core.classification.policies import SensitivityClass
from .....core.errors.hierarchy import InternalInvariantError
from .....core.external_constants import UTF_8_ENCODING
from .....core.logging import get_logger
from .....core.secure_object_write import SecureObjectWrite
from .....core.time.clock import now as clock_utc_now
from .....core.time.clock import wall_now
from .....core.time.utc import coerce_utc_aware
from ..crypto.encrypted_columns import SecureObjectCallKeys, secure_object_key_digest
from ..errors import (
    ClassificationError,
    EnvelopeVersionError,
    NamespaceRegistryError,
    SecureObjectUnreadableError,
    StorageValidationError,
)
from ..runtime_readiness import StorageRuntimeReadinessCode, runtime_not_ready_error
from ..schema_lineage import ensure_schema_version_readable, inner_envelope_classification_is_expected
from ..secure_object_namespaces import SecureObjectNamespaceDefinition, is_former_product_namespace
from ..storage_hierarchy_registry import StorageHierarchyRegistry
from .engine import get_engine
from .secure_object_integrity import (
    iter_namespace_decryptability,
    probe_namespace_integrity,
    quarantine_unreadable_rows,
)
from .secure_object_records import (
    SecureObjectBatchLoadItem,
    SecureObjectDecryptabilityRow,
    SecureObjectMetadata,
    SecureObjectNamespaceIntegrity,
    SecureObjectRawRow,
    SecureObjectRecord,
    SecureObjectUnreadable,  # deliberate re-export: consumers import it from this module
)
from .secure_object_row_codec import (
    secure_object_list_item_from_raw_row,
    secure_object_record_from_row,
)
from .secure_object_schema import (
    install_namespace_row_counts,
    install_route_row_counts,
    namespace_row_count_triggers_installed,
    parse_revision_ancestor_ids,
    route_row_count_triggers_installed,
)
from .secure_object_writes import (
    OBJECT_KEY_SELECT_CHUNK,
    RowcountResult,
    SecureObjectWriteOperations,
    advance_namespace_generations,
    replace_object_routes,
)
from .session import session_scope
from .tables import (
    SECURE_OBJECTS_NAMESPACE_ROW_INDEX,
    secure_namespace_generation_table,
    secure_namespace_row_count_table,
    secure_object_route_table,
    secure_objects_table,
    secure_route_row_count_table,
)

__all__ = ["SecureObjectUnreadable"]

_log = get_logger(__name__)

_ROW_ID_CEILING = 2**63 - 1
"""Above every row id SQLite can store, so a first page starts at the newest row."""


type _ArchiveColumns = tuple[
    int,  # id
    str,  # namespace
    Buffer | str,  # object_key, without the HashedLookup result processor
    str,  # classification
    int,  # schema_version
    datetime | str,  # written_at, without a SQL datetime processor
    Buffer | str,  # ciphertext payload
    str | None,  # revision_id
    str | None,  # previous_revision_id
    Buffer | str | None,  # revision_ancestor_ids
    str | None,  # previous_payload_hash
    str | None,  # payload_hash
    str | None,  # ciphertext_hash
    datetime | str | None,  # revision_written_at
    str | None,  # write_provenance
    str | None,  # source_event_id
]
type _ListColumns = tuple[
    int, Buffer, str, int, datetime, Buffer, str | None, str | None, str | None, str | None, str | None
]


class SecureObjectMigrationTarget(NamedTuple):
    """One explicitly governed row participating in an atomic schema cutover."""

    namespace: str
    object_key: str
    expected_class: SensitivityClass
    current_version: int


_ENGINES_WITH_TABLES: WeakSet[Engine] = WeakSet()
"""The engines whose store tables this process has already seen or created."""


_ENGINES_WITH_ROW_COUNTS: WeakSet[Engine] = WeakSet()
_ENGINES_WITH_ROUTE_COUNTS: WeakSet[Engine] = WeakSet()
"""The engines whose store this process has seen keep maintained row counts."""


def _ensure_tables(engine: Engine) -> None:
    """Create the store's tables on ``engine`` unless this process already did.

    A repository is constructed for every operation, and asking the database
    whether its tables exist costs more than most reads it then serves.
    """
    if engine in _ENGINES_WITH_TABLES:
        return
    secure_objects_table.create(engine, checkfirst=True)
    # Every row write advances its namespace counter, so the two tables exist together.
    secure_namespace_generation_table.create(engine, checkfirst=True)
    secure_namespace_row_count_table.create(engine, checkfirst=True)
    # A write may carry lookups in any store, a profile's first database included.
    secure_object_route_table.create(engine, checkfirst=True)
    secure_route_row_count_table.create(engine, checkfirst=True)
    _ENGINES_WITH_TABLES.add(engine)


class SecureObjectRepository(SecureObjectWriteOperations):
    """Repository over encrypted byte objects stored in the primary database."""

    def __init__(
        self,
        *,
        engine: Engine | None = None,
        namespace_registry: StorageHierarchyRegistry | None = None,
        active_session_bucket_id: str | None = None,
        require_secure_active_session: bool = False,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """Bind the repository to ``engine`` and ensure the secure_objects table exists."""
        self._engine = engine or get_engine()
        self._namespace_registry = namespace_registry
        self._active_session_bucket_id = active_session_bucket_id
        self._require_secure_active_session = require_secure_active_session
        self._mutation_writer = mutation_writer
        _ensure_tables(self._engine)

    def with_mutation_writer(self, mutation_writer: Callable[[Callable[[], None]], None]) -> SecureObjectRepository:
        """Return this repository's twin whose every commit ``mutation_writer`` admits.

        Raises:
            InternalInvariantError: When this repository already has a writer;
                one admission owns each commit.
        """
        if self._mutation_writer is not None:
            raise InternalInvariantError("a secure object repository is already fenced by a writer")
        return SecureObjectRepository(
            engine=self._engine,
            namespace_registry=self._namespace_registry,
            active_session_bucket_id=self._active_session_bucket_id,
            require_secure_active_session=self._require_secure_active_session,
            mutation_writer=mutation_writer,
        )

    def for_derived_content(self) -> SecureObjectRepository:
        """Return this repository's twin whose commits no writer admits, for content derived from the records.

        A writer admits the commits that may change a profile's records. What
        a read keeps of its own derivations changes none, so it is written
        beside the admission rather than through it.
        """
        if self._mutation_writer is None:
            return self
        return SecureObjectRepository(
            engine=self._engine,
            namespace_registry=self._namespace_registry,
            active_session_bucket_id=self._active_session_bucket_id,
            require_secure_active_session=self._require_secure_active_session,
        )

    @staticmethod
    def object_key_digest(object_key: str | bytes) -> bytes:
        """Derive the stored lookup digest for one natural object key."""
        return secure_object_key_digest(object_key)

    @property
    def namespace_registry(self) -> StorageHierarchyRegistry | None:
        """Return the bound hierarchy registry, if any.

        The registry is a
        :class:`~adapters.persistence.storage.storage_hierarchy_registry.StorageHierarchyRegistry`.
        """
        return self._namespace_registry

    @property
    def engine(self) -> Engine:
        """Return the bound SQLAlchemy :class:`~sqlalchemy.engine.Engine`.

        Exposed so a sibling plaintext table (e.g. a derived, non-sensitive
        routing index) can be written in the SAME database file and, where the
        driver supports it, the same transaction as this repository's encrypted
        rows -- without duplicating the bucket-to-engine routing this repository
        already resolved at construction.
        """
        return self._engine

    @contextmanager
    def guarded_session_scope(self) -> Generator[Connection]:
        """Yield a transactional connection over this repository's engine, session-checked first.

        The counterpart to :attr:`engine` for a sibling plaintext table. Taking
        the engine directly is the one route into this database that skips
        :meth:`_check_session_freshness`, which every operation on this
        repository otherwise applies -- so a caller reading a routing index
        through a raw scope reads after a session seal, an idle expiry, or a
        move to another bucket, with nothing to stop it.

        The existing callers are safe only because each happens to perform a
        guarded load first. That is protection by call ORDER: it holds until
        someone adds an entry point that reaches the raw read first, and
        nothing states the ordering or would notice it changing. This method
        makes the check structural rather than incidental.

        No namespace is passed: a sibling table is not a secure-object
        namespace, so only the session half of the check applies.
        """
        self._check_session_freshness()
        with session_scope(self._engine) as session:
            yield session

    def write_transaction(self, write: Callable[[Connection], None]) -> None:
        """Admit and finish one prepared sibling-table mutation transaction.

        The caller prepares its diff before admission and checks its baseline
        inside ``write`` before any DML. Assertion-only work belongs in the
        read scope; a successful call here confirms an actual mutation.
        """

        def commit() -> None:
            self._check_session_freshness()
            with session_scope(self._engine, serializable=True) as session:
                write(session)

        self._commit_prepared_mutation(commit)

    @override
    def _registered_namespace_definition(self, namespace: str) -> SecureObjectNamespaceDefinition | None:
        """Return the registry contract for ``namespace`` when policy is bound."""
        if is_former_product_namespace(namespace):
            raise StorageValidationError(
                translated_message="errors.storage.namespace.unregistered",
                context={"namespace": namespace, "reason": "former_product_namespace"},
            )
        if self._namespace_registry is None:
            return None
        try:
            return self._namespace_registry.namespace_by_value(namespace)
        except KeyError as exc:
            raise StorageValidationError(
                translated_message="errors.storage.namespace.unregistered",
                context={"namespace": namespace},
            ) from exc

    @override
    def _enforce_registered_write_policy(
        self,
        *,
        namespace: str,
        classification: SensitivityClass,
        schema_version: int,
        object_key: str | None = None,
    ) -> None:
        definition = self._registered_namespace_definition(namespace)
        if definition is None:
            return
        if object_key is not None:
            # raw-key fixtures passes ``None``: it addresses a row by a
            # pre-computed HMAC digest whose natural key was already lost, so
            # there is no key left to check against the declared grammar.
            self._enforce_registered_object_key(definition, object_key)
        if not inner_envelope_classification_is_expected(classification, definition.sensitivity):
            raise ClassificationError(
                translated_message="errors.storage.namespace.classification_mismatch",
                context={
                    "namespace": namespace,
                    "classification": classification.value,
                    "expected": definition.sensitivity.value,
                },
            )
        if schema_version != definition.schema_version:
            raise EnvelopeVersionError(
                translated_message="errors.storage.namespace.schema_mismatch",
                context={
                    "namespace": namespace,
                    "schema_version": schema_version,
                    "expected": definition.schema_version,
                },
            )

    @staticmethod
    def _enforce_registered_object_key(
        definition: SecureObjectNamespaceDefinition,
        object_key: str,
    ) -> None:
        """Refuse an object key the namespace's declared grammar does not admit.

        The registry declares a natural-key grammar per namespace. Until this
        gate existed the declaration was documentation: a singleton namespace
        such as the invoice catalogue accepted any key, so a valid envelope
        written under a mistyped key round-tripped through raw storage while
        the owning repository -- which addresses the singleton by its canonical
        key -- reported the record absent. The row was orphaned, not refused.
        """
        try:
            definition.validate_object_key(object_key)
        except NamespaceRegistryError as exc:
            raise StorageValidationError(
                translated_message="errors.storage.namespace.object_key_grammar_mismatch",
                context={
                    "namespace": definition.namespace,
                    "object_key_grammar": definition.object_key_grammar,
                    "reason": str(exc),
                },
            ) from exc

    def _enforce_registered_read_policy(
        self,
        *,
        namespace: str,
        expected_class: SensitivityClass,
    ) -> SecureObjectNamespaceDefinition | None:
        definition = self._registered_namespace_definition(namespace)
        if definition is None:
            return None
        if not inner_envelope_classification_is_expected(expected_class, definition.sensitivity):
            raise ClassificationError(
                translated_message="errors.storage.namespace.classification_mismatch",
                context={
                    "namespace": namespace,
                    "classification": expected_class.value,
                    "expected": definition.sensitivity.value,
                },
            )
        return definition

    def _enforce_registered_row_schema(
        self,
        *,
        namespace: str,
        schema_version: int,
        definition: SecureObjectNamespaceDefinition | None,
    ) -> None:
        if definition is None or schema_version == definition.schema_version:
            return
        ensure_schema_version_readable(
            namespace=namespace,
            schema_version=schema_version,
            current_version=definition.schema_version,
        )

    @override
    def _check_session_freshness(self, namespace: str | None = None, *, touch: bool = True) -> None:
        """Refuse the operation when the active profile session is no longer valid.

        Polls :func:`evaluate_idle` against the live
        :class:`BucketSession` registered in the active-session
        ContextVar. When the session is sealed or past its deadline,
        raises :class:`SessionExpiredError`. The CLI boundary resolves a
        recovery action only when it can prove a public profile target. On a
        fresh session,
        calls :meth:`~adapters.persistence.storage.master_key.bucket_session.BucketSession` to roll the deadline
        forward by the configured idle window — the operator's
        active session remains usable for the next window's
        duration without re-authentication.

        Runtime-bound repositories also refuse stale handles whose active
        session changed bucket after
        construction. No-op when no session is bound and this repository is
        not runtime-bound; bootstrap-exempt verbs rely on that direct mode.
        """
        if namespace is not None:
            self._registered_namespace_definition(namespace)

        from ..errors import SessionExpiredError
        from ..master_key.active_session import current_active_bucket_session, session_serves_bucket
        from ..master_key.idle_timeout import evaluate_idle

        session = current_active_bucket_session()
        if session is None:
            if self._require_secure_active_session:
                raise runtime_not_ready_error(StorageRuntimeReadinessCode.NO_ACTIVE_SESSION)
            return
        now = wall_now()
        outcome = evaluate_idle(session=session, now=now)
        if outcome.expired:
            raise SessionExpiredError(
                context={
                    "active_session_fresh": False,
                    "session_expired": True,
                },
            )
        if self._active_session_bucket_id is not None and not session_serves_bucket(
            session, self._active_session_bucket_id
        ):
            raise runtime_not_ready_error(StorageRuntimeReadinessCode.SESSION_CHANGED)
        if touch:
            session.touch(now)

    def observe_revision_ids(self, namespace: str) -> tuple[str | None, ...]:
        """Return every row revision in ``namespace``, sorted, without extending the session.

        The same freshness and bucket checks as every other read apply, so a
        sealed, expired or replaced session still refuses. What differs is that
        a fresh session's idle deadline is left where it was: a background
        observer polling for change must never keep a sign-in alive. Nothing is
        decrypted.
        """
        self._check_session_freshness(namespace, touch=False)
        with session_scope(self._engine) as session:
            rows = session.execute(
                select(secure_objects_table.c.revision_id).where(secure_objects_table.c.namespace == namespace),
            ).all()
        return tuple(sorted((row[0] for row in rows), key=lambda revision: revision or ""))

    def exists(self, namespace: str, object_key: str) -> bool:
        """Return whether ``namespace`` / ``object_key`` is present."""
        return object_key in self.exists_many(namespace, (object_key,))

    def exists_many(self, namespace: str, object_keys: Iterable[str]) -> frozenset[str]:
        """Return the subset of ``object_keys`` present in ``namespace``.

        The set-based companion of :meth:`exists`, and the implementation
        behind it: one indexed ``IN (...)`` read per key slice answers the
        whole membership question, where per-key :meth:`exists` calls cost
        one session and one statement each — the dominant cost of a bulk
        content-addressed ingest that deduplicates against what is already
        stored. Natural keys are HMAC-digested exactly as the ``object_key``
        column stores them, so membership is decided on the digest and
        reported back as the caller's natural keys. Nothing is decrypted.
        """
        self._check_session_freshness(namespace)
        digest_to_key = {secure_object_key_digest(key): key for key in object_keys}
        if not digest_to_key:
            return frozenset[str]()
        present: set[str] = set()
        digests = tuple(digest_to_key)
        with session_scope(self._engine) as session:
            for start in range(0, len(digests), OBJECT_KEY_SELECT_CHUNK):
                rows = session.execute(
                    select(secure_objects_table.c.object_key).where(
                        secure_objects_table.c.namespace == namespace,
                        secure_objects_table.c.object_key.in_(
                            digests[start : start + OBJECT_KEY_SELECT_CHUNK],
                        ),
                    ),
                ).scalars()
                for stored in rows:
                    key = digest_to_key.get(stored)
                    if key is not None:
                        present.add(key)
        return frozenset(present)

    def exists_by_raw_key(self, namespace: str, hashed_object_key: bytes) -> bool:
        """Return whether ``namespace`` carries a row with this raw HMAC digest.

        Used by the archive restore pipeline when the natural key was
        not present in the source bundle. Same
        master-key constraint as
        :meth:`~adapters.persistence.storage.sql.secure_object_writes.SecureObjectWriteOperations._save_internal`.
        """
        self._check_session_freshness(namespace)
        if len(hashed_object_key) != 32:
            raise StorageValidationError(
                context={"length": len(hashed_object_key)},
                translated_message="errors.integrity.integrity_storage_secure_object_hashed_key_length",
            )
        with session_scope(self._engine) as session:
            row_id = session.execute(
                select(secure_objects_table.c.id).where(
                    secure_objects_table.c.namespace == namespace,
                    secure_objects_table.c.object_key == hashed_object_key,
                ),
            ).scalar_one_or_none()
            return row_id is not None

    def iter_all_records_raw(
        self,
        *,
        namespace: str | None = None,
        batch_size: int = 256,
    ) -> Iterator[SecureObjectRawRow]:
        """Yield every stored row as a :class:`SecureObjectRawRow` without decryption.

        Walks every row in `secure_objects` ordered by `(namespace, object_key)`
        without attempting to decrypt the payload. The query bypasses
        the encrypted-column type decorators so rows sealed under a
        rotated master key still surface verbatim — this is what the
        outbound sync coordinator's ciphertext-layer mirror
        consumes, mirroring on-wire ciphertext to a remote storage
        provider without ever decrypting domain data.

        Args:
            namespace: Optional exact namespace filter applied by SQL before
                iteration. ``None`` preserves the archive-wide traversal.
            batch_size: SQLAlchemy `yield_per` chunk size. The default
                keeps memory bounded for very large substrates while
                still amortising session overhead across multiple rows.

        Yields:
            One `SecureObjectRawRow` per persisted row. The order is
            `(namespace ASC, object_key ASC)` so consumers can
            checkpoint progress deterministically.
        """
        self._check_session_freshness()
        with session_scope(self._engine) as session:
            projection = (
                "SELECT id, namespace, object_key, classification, schema_version, "
                "written_at, payload, revision_id, previous_revision_id, revision_ancestor_ids, previous_payload_hash, "
                "payload_hash, ciphertext_hash, revision_written_at, write_provenance, source_event_id "
                "FROM secure_objects "
            )
            if namespace is None:
                stmt = text(projection + "ORDER BY namespace, object_key")
            else:
                stmt = text(projection + "WHERE namespace = :namespace ORDER BY namespace, object_key")
            stmt = stmt.execution_options(yield_per=batch_size)
            parameters = {"namespace": namespace} if namespace is not None else {}
            # text() bypasses the typed column processors. Bind the exact SELECT
            # shape at the SQL API boundary; physical rows already support unpacking.
            # Defer the variadic type subscription for the SQLAlchemy 2.0 runtime floor.
            rows = cast("Result[*_ArchiveColumns]", session.execute(stmt, parameters))
            for (
                row_id,
                stored_namespace,
                object_key_raw,
                classification,
                schema_version,
                written_at_raw,
                payload_raw,
                revision_id,
                previous_revision_id,
                revision_ancestor_ids,
                previous_payload_hash,
                payload_hash,
                ciphertext_hash,
                revision_written_at_raw,
                write_provenance,
                source_event_id,
            ) in rows:
                if isinstance(written_at_raw, str):
                    written_at_value = datetime.fromisoformat(written_at_raw)
                else:
                    written_at_value = written_at_raw
                # Re-attach UTC, matching the record and metadata read paths.
                # The raw surface exists to be fed back through
                # raw-key fixtures when restoring an archive bundle, and
                # that write boundary admits only UTC-aware instants -- a
                # naive value here would make a bundle unrestorable.
                written_at_value = coerce_utc_aware(written_at_value)
                # SQLite returns BLOB columns as bytes when the stored
                # value contains non-text bytes, but as str when the
                # bytes happen to be valid UTF-8. Normalise both into
                # bytes so downstream consumers see a consistent type.
                if isinstance(object_key_raw, bytes):
                    object_key_value = object_key_raw
                elif isinstance(object_key_raw, str):
                    object_key_value = object_key_raw.encode(UTF_8_ENCODING)
                else:
                    object_key_value = bytes(object_key_raw)
                if isinstance(payload_raw, bytes):
                    payload_value = payload_raw
                elif isinstance(payload_raw, str):
                    payload_value = payload_raw.encode(UTF_8_ENCODING)
                else:
                    payload_value = bytes(payload_raw)
                if isinstance(revision_written_at_raw, str):
                    revision_written_at_value = datetime.fromisoformat(revision_written_at_raw)
                else:
                    revision_written_at_value = revision_written_at_raw
                yield SecureObjectRawRow(
                    row_id=int(row_id),
                    namespace=str(stored_namespace),
                    object_key=object_key_value,
                    classification=str(classification),
                    schema_version=int(schema_version),
                    written_at=written_at_value,
                    payload=payload_value,
                    revision_id=revision_id,
                    previous_revision_id=previous_revision_id,
                    revision_ancestor_ids=parse_revision_ancestor_ids(revision_ancestor_ids),
                    previous_payload_hash=previous_payload_hash,
                    payload_hash=payload_hash,
                    ciphertext_hash=ciphertext_hash,
                    revision_written_at=revision_written_at_value,
                    write_provenance=write_provenance,
                    source_event_id=source_event_id,
                )

    def list_namespaces(self) -> tuple[str, ...]:
        """Return the distinct namespaces present in ``secure_objects`` sorted.

        Used by the integrity diagnostic so consumers do not have to
        hardcode the namespace list (which drifts as new domain
        repositories register their own namespaces).
        """
        self._check_session_freshness()
        with session_scope(self._engine) as session:
            rows = (
                session.execute(
                    select(type_coerce(secure_objects_table.c.namespace, String()))
                    .distinct()
                    .order_by(secure_objects_table.c.namespace),
                )
                .scalars()
                .all()
            )
        return tuple(rows)

    def quarantine_unreadable_rows(self) -> tuple[SecureObjectNamespaceIntegrity, ...]:
        """Move every undecryptable row into ``secure_objects_quarantine``.

        Iterates every populated namespace, probes each row's payload
        through the row-identity-bound secure-object decryptor, and for rows that
        fail tag verification copies the original (encrypted) payload
        plus all metadata into the quarantine table, then deletes the
        row from ``secure_objects``. The quarantine table mirrors
        ``secure_objects`` with the addition of a ``quarantined_at``
        timestamp so the archive is auditable.

        Decryptable rows are NOT touched; the quarantine table is created
        on first use; nothing is auto-deleted from the user's data even
        after quarantine. The operator can recover the quarantined rows
        manually from the table if a missing master key is later
        recovered (for example, restored from a recovery key backup).

        Returns:
            A tuple of :class:`SecureObjectNamespaceIntegrity` records describing
            how many rows were quarantined per namespace.
        """
        self._check_session_freshness()
        return quarantine_unreadable_rows(self._engine, logger=_log)

    def probe_namespace_integrity(self, namespace: str) -> SecureObjectNamespaceIntegrity:
        """Count decryptable and undecryptable rows in ``namespace``.

        Returns a :class:`SecureObjectNamespaceIntegrity` for the namespace.

        This method answers a strictly crypto-layer question -- can the
        ``payload`` ciphertext be unwrapped under the current master key
        -- and intentionally bypasses the classification, schema-version,
        and namespace-registration contracts that consumer reads enforce.
        It probes over whatever namespaces are physically present in the
        table (as surfaced by :meth:`list_namespaces`), including orphan,
        legacy, and unregistered ones -- those are precisely the rows a
        repair diagnostic exists to find -- so it runs the session /
        route freshness check but not the namespace-registration check.
        Used by ``aeat config repair`` to surface namespaces holding rows
        from a prior keychain master-key generation.
        """
        self._check_session_freshness()
        return probe_namespace_integrity(self._engine, namespace, logger=_log)

    def iter_namespace_decryptability(self, namespace: str) -> Iterator[SecureObjectDecryptabilityRow]:
        """Yield :class:`SecureObjectDecryptabilityRow` metadata for one namespace.

        This is the row-level companion to :meth:`probe_namespace_integrity`.
        It decrypts only to validate the AEAD tag, never returns plaintext, and
        exposes the HMAC lookup digest plus storage metadata needed by repair
        diagnostics. Like its namespace-level companion it is a crypto-layer
        probe over whatever namespaces are physically present, so it runs the
        session / route freshness check but not the namespace-registration
        check.
        """
        self._check_session_freshness()
        yield from iter_namespace_decryptability(self._engine, namespace)

    def list_keys(self, namespace: str) -> tuple[str, ...]:
        """Return stored lookup digests under ``namespace`` as hex strings.

        Natural object keys are HMAC digested before storage and cannot be
        recovered from the index. Domain repositories that need natural IDs
        should iterate
        :meth:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository.list_records`
        and read IDs from decrypted payloads.
        """
        self._check_session_freshness(namespace)
        with session_scope(self._engine) as session:
            rows = session.execute(
                select(secure_objects_table.c.object_key)
                .where(secure_objects_table.c.namespace == namespace)
                .order_by(secure_objects_table.c.object_key),
            ).scalars()
            return tuple(bytes(row).hex() for row in rows)

    def list_records(
        self,
        namespace: str,
        *,
        expected_class: SensitivityClass,
        max_supported_version: int,
    ) -> Iterator[SecureObjectRecord]:
        """Yield secure-object rows under ``namespace`` or fail on unreadable rows.

        The default listing path is fail-closed: it walks the namespace through
        :meth:`iter_records_with_failures` and raises
        :class:`~adapters.persistence.storage.errors.SecureObjectUnreadableError` before
        yielding a partial readable subset. Use ``iter_records_with_failures`` for
        explicit mixed readable/unreadable diagnostics.

        Args:
            namespace: The storage namespace whose rows are listed.
            expected_class: The
                :class:`~core.classification.policies.SensitivityClass`
                all rows in this namespace must carry.
            max_supported_version: The consumer's current ``schema_version``
                ceiling; a row above it, or below it without a complete
                registered upgrade chain, is treated as unreadable.
        """
        records: list[SecureObjectRecord] = []
        for item in self.iter_records_with_failures(
            namespace,
            expected_class=expected_class,
            max_supported_version=max_supported_version,
        ):
            if isinstance(item, SecureObjectRecord):
                records.append(item)
                continue
            _log.debug(
                "secure_objects: refusing default list for namespace=%s because row id=%s is unreadable (%s)",
                namespace,
                item.row_id,
                item.reason,
            )
            raise SecureObjectUnreadableError(namespace, item.row_id)
        yield from records

    def load_many_current(
        self,
        namespace: str,
        object_keys: Iterable[str],
        *,
        expected_class: SensitivityClass,
        current_version: int,
        refuse_legacy: Callable[[tuple[str, ...]], None],
    ) -> Iterator[SecureObjectRecord]:
        """Load exact current-version rows in one addressed snapshot.

        Every selected outer row is checked before any payload is decrypted or
        yielded.  A legacy row therefore reaches the owning repository's
        explicit-cutover refusal without an implicit upgrade or partial read.

        The call is one storage access under one active session. The session is
        checked and its keys resolved once, every row is decoded under those
        keys, and the session is checked again before the first record is
        released. A session that lapsed, was sealed or was replaced while the
        rows were decoded refuses the whole call; no record is yielded.

        Core types:
        :class:`~cadrumo.core.classification.policies.SensitivityClass`.
        """
        self._check_session_freshness(namespace)
        namespace_definition = self._enforce_registered_read_policy(
            namespace=namespace,
            expected_class=expected_class,
        )
        keys = tuple(dict.fromkeys(object_keys))
        if not keys:
            return
        call_keys = SecureObjectCallKeys()
        lookup_key = call_keys.lookup_key
        key_by_digest = {secure_object_key_digest(key, lookup_key=lookup_key): key for key in keys}
        digests = tuple(key_by_digest)
        with session_scope(self._engine) as session:
            rows: list[Row[*_ListColumns]] = []
            # One read transaction; the keys are bound in slices below SQLite's variable limit.
            for start in range(0, len(digests), OBJECT_KEY_SELECT_CHUNK):
                rows.extend(
                    cast(
                        "Result[*_ListColumns]",
                        session.execute(
                            text(
                                "SELECT id, object_key, classification, schema_version, "
                                "written_at, payload, revision_id, previous_revision_id, "
                                "payload_hash, ciphertext_hash, previous_payload_hash "
                                "FROM secure_objects WHERE namespace = :namespace "
                                "AND object_key IN :object_keys ORDER BY object_key",
                            )
                            .bindparams(
                                bindparam("namespace", value=namespace),
                                bindparam(
                                    "object_keys",
                                    value=digests[start : start + OBJECT_KEY_SELECT_CHUNK],
                                    expanding=True,
                                ),
                            )
                            .columns(
                                id=secure_objects_table.c.id.type,
                                object_key=secure_objects_table.c.object_key.type,
                                classification=secure_objects_table.c.classification.type,
                                schema_version=secure_objects_table.c.schema_version.type,
                                written_at=secure_objects_table.c.written_at.type,
                            ),
                        ),
                    ).all()
                )
            if len(digests) > OBJECT_KEY_SELECT_CHUNK:
                rows.sort(key=lambda row: bytes(row[1]))
            legacy_keys: list[str] = []
            for row in rows:
                try:
                    is_legacy = int(row[3]) != current_version
                except (TypeError, ValueError):
                    is_legacy = False
                if is_legacy:
                    legacy_keys.append(key_by_digest[bytes(row[1])])
            if legacy_keys:
                refuse_legacy(tuple(legacy_keys))
            payload_key = call_keys.payload_key
            items = tuple(
                self._list_item_from_raw_row(
                    row,
                    namespace=namespace,
                    expected_class=expected_class,
                    max_supported_version=current_version,
                    namespace_definition=namespace_definition,
                    payload_key=payload_key,
                )
                for row in rows
            )
        # This generator's frame stays alive while the caller consumes the
        # records, so the call's keys are dropped before the first release.
        del payload_key, lookup_key
        self._require_call_session_current(namespace, call_keys)
        del call_keys
        for item in items:
            if isinstance(item, SecureObjectRecord):
                yield item
                continue
            raise SecureObjectUnreadableError(namespace, item.row_id)

    def page_records(
        self,
        namespace: str,
        *,
        before_row_id: int | None,
        limit: int,
        expected_class: SensitivityClass,
        max_supported_version: int,
    ) -> tuple[tuple[int, SecureObjectRecord], ...]:
        """Return at most ``limit`` rows of ``namespace``, newest first, each with its row id.

        Each row must be of the :class:`~cadrumo.core.classification.policies.SensitivityClass` ``expected_class``.

        The rows are those stored before ``before_row_id``, or the newest when
        it is ``None``. A row keeps its id when it is rewritten, so the order is
        the order the rows were first stored in: a caller that pages by the id
        of the last row it was served never meets a row twice. One indexed
        query reads only the rows returned, so the cost does not grow with the
        namespace. Like :meth:`list_records` it is fail-closed: an unreadable
        row refuses the whole page.

        Raises:
            StorageValidationError: ``limit`` is less than 1.
            SecureObjectUnreadableError: A row of the page cannot be read.
        """
        if limit < 1:
            raise StorageValidationError(
                context={"batch_size": limit},
                translated_message="errors.integrity.integrity_storage_secure_object_batch_size",
            )
        self._check_session_freshness(namespace)
        namespace_definition = self._enforce_registered_read_policy(
            namespace=namespace,
            expected_class=expected_class,
        )
        call_keys = SecureObjectCallKeys()
        statement = text(
            "SELECT id, object_key, classification, schema_version, "
            "written_at, payload, revision_id, previous_revision_id, "
            "payload_hash, ciphertext_hash, previous_payload_hash "
            "FROM secure_objects WHERE namespace = :namespace AND id < :before_row_id "
            "ORDER BY id DESC LIMIT :limit",
        ).bindparams(
            bindparam("namespace", value=namespace),
            bindparam("before_row_id", value=_ROW_ID_CEILING if before_row_id is None else before_row_id),
            bindparam("limit", value=limit),
        )
        with session_scope(self._engine) as session:
            rows = (
                cast(
                    "Result[*_ListColumns]",
                    session.execute(
                        statement.columns(
                            id=secure_objects_table.c.id.type,
                            object_key=secure_objects_table.c.object_key.type,
                            classification=secure_objects_table.c.classification.type,
                            schema_version=secure_objects_table.c.schema_version.type,
                            written_at=secure_objects_table.c.written_at.type,
                        ),
                    ),
                )
            ).all()
            payload_key = call_keys.payload_key
            items = tuple(
                (
                    int(row[0]),
                    self._list_item_from_raw_row(
                        row,
                        namespace=namespace,
                        expected_class=expected_class,
                        max_supported_version=max_supported_version,
                        namespace_definition=namespace_definition,
                        payload_key=payload_key,
                    ),
                )
                for row in rows
            )
        del payload_key
        self._require_call_session_current(namespace, call_keys)
        del call_keys
        records: list[tuple[int, SecureObjectRecord]] = []
        for row_id, item in items:
            if not isinstance(item, SecureObjectRecord):
                raise SecureObjectUnreadableError(namespace, item.row_id)
            records.append((row_id, item))
        return tuple(records)

    def page_routed_records(
        self,
        namespace: str,
        lookup_key: str,
        *,
        before_route_id: int | None,
        limit: int,
        expected_class: SensitivityClass,
        max_supported_version: int,
    ) -> tuple[tuple[int, SecureObjectRecord], ...]:
        """Return at most ``limit`` rows of ``namespace`` that ``lookup_key`` finds, newest route first, with route ids.

        Each row must be of the :class:`~cadrumo.core.classification.policies.SensitivityClass` ``expected_class``.

        The rows are those whose route was stored before ``before_route_id``,
        or the newest when it is ``None``. A row keeps a route it is written
        with again, so a caller that pages by the route id of the last row it
        was served never meets a row twice. The query reads the lookup's routes
        from their index and only the rows returned, so its cost depends on the
        page size alone, never on how many rows the namespace holds that the
        lookup does not find. Like :meth:`page_records` it is fail-closed.

        Raises:
            StorageValidationError: ``limit`` is less than 1.
            SecureObjectUnreadableError: A row of the page cannot be read.
        """
        if limit < 1:
            raise StorageValidationError(
                context={"batch_size": limit},
                translated_message="errors.integrity.integrity_storage_secure_object_batch_size",
            )
        self._check_session_freshness(namespace)
        namespace_definition = self._enforce_registered_read_policy(
            namespace=namespace,
            expected_class=expected_class,
        )
        call_keys = SecureObjectCallKeys()
        statement = text(
            "SELECT o.id, o.object_key, o.classification, o.schema_version, "
            "o.written_at, o.payload, o.revision_id, o.previous_revision_id, "
            "o.payload_hash, o.ciphertext_hash, o.previous_payload_hash, r.id AS route_id "
            "FROM secure_object_route AS r JOIN secure_objects AS o "
            "ON o.namespace = r.namespace AND o.object_key = r.object_key "
            "WHERE r.namespace = :namespace AND r.lookup_key = :lookup_key AND r.id < :before_route_id "
            "ORDER BY r.id DESC LIMIT :limit",
        ).bindparams(
            bindparam("namespace", value=namespace),
            bindparam("lookup_key", value=lookup_key, type_=secure_object_route_table.c.lookup_key.type),
            bindparam("before_route_id", value=_ROW_ID_CEILING if before_route_id is None else before_route_id),
            bindparam("limit", value=limit),
        )
        with session_scope(self._engine) as session:
            rows = session.execute(
                statement.columns(
                    id=secure_objects_table.c.id.type,
                    object_key=secure_objects_table.c.object_key.type,
                    classification=secure_objects_table.c.classification.type,
                    schema_version=secure_objects_table.c.schema_version.type,
                    written_at=secure_objects_table.c.written_at.type,
                ),
            ).all()
            payload_key = call_keys.payload_key
            items = tuple(
                (
                    int(row[11]),
                    self._list_item_from_raw_row(
                        row,
                        namespace=namespace,
                        expected_class=expected_class,
                        max_supported_version=max_supported_version,
                        namespace_definition=namespace_definition,
                        payload_key=payload_key,
                    ),
                )
                for row in rows
            )
        del payload_key
        self._require_call_session_current(namespace, call_keys)
        del call_keys
        records: list[tuple[int, SecureObjectRecord]] = []
        for route_id, item in items:
            if not isinstance(item, SecureObjectRecord):
                raise SecureObjectUnreadableError(namespace, item.row_id)
            records.append((route_id, item))
        return tuple(records)

    def page_route_values(
        self,
        namespace: str,
        lookup_keys: Sequence[str],
        *,
        before_route_id: int | None,
        limit: int,
    ) -> tuple[tuple[int, str], ...]:
        """Return at most ``limit`` values any of ``lookup_keys`` finds in ``namespace``, newest first, with route ids.

        A value found by several of the lookups is served once, at the id of
        the first route that names it, so a caller paging by the route id of
        the last value it was served meets every value exactly once while
        others write. Only the routes of the given lookups are read, from
        their index; nothing is decrypted, so the cost depends on what those
        lookups find, never on how many rows the namespace holds.

        Raises:
            StorageValidationError: ``limit`` is less than 1, or no lookup is given.
        """
        if limit < 1 or not lookup_keys:
            raise StorageValidationError(
                context={"batch_size": limit, "lookups": len(lookup_keys)},
                translated_message="errors.integrity.integrity_storage_secure_object_batch_size",
            )
        self._check_session_freshness(namespace)
        statement = text(
            "SELECT first_id, value FROM ("
            "SELECT MIN(id) AS first_id, value FROM secure_object_route "
            "WHERE namespace = :namespace AND lookup_key IN :lookup_keys GROUP BY value"
            ") WHERE first_id < :before_route_id ORDER BY first_id DESC LIMIT :limit",
        ).bindparams(
            bindparam("namespace", value=namespace),
            bindparam(
                "lookup_keys",
                value=list(dict.fromkeys(lookup_keys)),
                expanding=True,
                type_=secure_object_route_table.c.lookup_key.type,
            ),
            bindparam("before_route_id", value=_ROW_ID_CEILING if before_route_id is None else before_route_id),
            bindparam("limit", value=limit),
        )
        with session_scope(self._engine) as session:
            rows = session.execute(statement).all()
        return tuple((int(route_id), str(value)) for route_id, value in rows)

    def routed_row_count(self, namespace: str, lookup_key: str) -> int | None:
        """Return how many rows of ``namespace`` ``lookup_key`` finds, or ``None`` while the store keeps no count.

        One keyed read of the counter the route triggers keep in the
        transaction of every route change; a store not yet adopted keeps none.
        """
        self._check_session_freshness(namespace)
        with session_scope(self._engine) as session:
            if self._engine not in _ENGINES_WITH_ROUTE_COUNTS:
                if not route_row_count_triggers_installed(session):
                    return None
                _ENGINES_WITH_ROUTE_COUNTS.add(self._engine)
            counted = session.execute(
                select(secure_route_row_count_table.c.row_count).where(
                    secure_route_row_count_table.c.namespace == namespace,
                    secure_route_row_count_table.c.lookup_key == lookup_key,
                )
            ).scalar_one_or_none()
        return 0 if counted is None else int(counted)

    def namespace_row_count(self, namespace: str) -> int | None:
        """Return how many rows ``namespace`` stores, or ``None`` while its store keeps no count.

        The count is one keyed read of the counter the store's triggers keep in
        the transaction of every row change; nothing is decrypted or scanned.
        A store not yet adopted keeps no count, and a caller then shows none.
        """
        self._check_session_freshness(namespace)
        with session_scope(self._engine) as session:
            if self._engine not in _ENGINES_WITH_ROW_COUNTS:
                if not namespace_row_count_triggers_installed(session):
                    return None
                _ENGINES_WITH_ROW_COUNTS.add(self._engine)
            counted = session.execute(
                select(secure_namespace_row_count_table.c.row_count).where(
                    secure_namespace_row_count_table.c.namespace == namespace
                )
            ).scalar_one_or_none()
        return 0 if counted is None else int(counted)

    def adopt_row_layout(self) -> None:
        """Give a store its row index and its maintained row and route counts.

        A store already holding them costs a few probes.

        The counts and the triggers that keep them are installed in one
        transaction holding the write reservation, so no row is written
        between the count and the first trigger.
        """
        index = next(
            index for index in secure_objects_table.indexes if index.name == SECURE_OBJECTS_NAMESPACE_ROW_INDEX
        )
        index.create(self._engine, checkfirst=True)
        secure_route_row_count_table.create(self._engine, checkfirst=True)
        with session_scope(self._engine, serializable=True) as session:
            install_namespace_row_counts(session)
            install_route_row_counts(session)

    def migrate_targets_atomically(
        self,
        targets: Sequence[SecureObjectMigrationTarget],
        *,
        validate_upgraded_payloads: Callable[[Mapping[tuple[str, str], bytes]], None],
        write_provenance: str,
    ) -> Mapping[tuple[str, str], SecureObjectRecord]:
        """Validate and CAS-replace an explicit cross-namespace target set once."""
        unique_targets = tuple(dict.fromkeys(targets))
        target_by_stored_key = self._migration_targets_by_stored_key(unique_targets)
        stored_versions = self._migration_stored_versions(target_by_stored_key)
        records = self._load_migration_records(unique_targets)
        old_targets = self._old_migration_targets(unique_targets, records, stored_versions)
        if not old_targets:
            return records
        validate_upgraded_payloads({key: record.payload for key, record in records.items()})
        self._apply_migration_targets(old_targets, records, write_provenance)
        return records

    @staticmethod
    def _migration_targets_by_stored_key(
        targets: Sequence[SecureObjectMigrationTarget],
    ) -> dict[tuple[str, bytes], SecureObjectMigrationTarget]:
        return {(target.namespace, secure_object_key_digest(target.object_key)): target for target in targets}

    def _migration_stored_versions(
        self,
        target_by_stored_key: Mapping[tuple[str, bytes], SecureObjectMigrationTarget],
    ) -> dict[tuple[str, bytes], int]:
        targets_by_namespace: dict[str, list[SecureObjectMigrationTarget]] = {}
        for target in target_by_stored_key.values():
            targets_by_namespace.setdefault(target.namespace, []).append(target)
        versions: dict[tuple[str, bytes], int] = {}
        for namespace, targets in targets_by_namespace.items():
            versions_by_key = self.peek_many_schema_versions(namespace, (target.object_key for target in targets))
            versions.update(
                ((namespace, secure_object_key_digest(object_key)), schema_version)
                for object_key, schema_version in versions_by_key.items()
            )
        return versions

    def _load_migration_records(
        self,
        targets: Sequence[SecureObjectMigrationTarget],
    ) -> dict[tuple[str, str], SecureObjectRecord]:
        records: dict[tuple[str, str], SecureObjectRecord] = {}
        targets_by_contract: dict[tuple[str, SensitivityClass, int], list[SecureObjectMigrationTarget]] = {}
        for target in targets:
            contract = (target.namespace, target.expected_class, target.current_version)
            targets_by_contract.setdefault(contract, []).append(target)
        for (namespace, expected_class, current_version), contract_targets in targets_by_contract.items():
            object_key_by_digest = {
                secure_object_key_digest(target.object_key): target.object_key for target in contract_targets
            }
            for record in self._load_many_for_migration(
                namespace,
                (target.object_key for target in contract_targets),
                expected_class=expected_class,
                max_supported_version=current_version,
            ):
                object_key = object_key_by_digest[bytes(record.object_key)]
                records[(namespace, object_key)] = record
        return records

    def _load_many_for_migration(
        self,
        namespace: str,
        object_keys: Iterable[str],
        *,
        expected_class: SensitivityClass,
        max_supported_version: int,
    ) -> Iterator[SecureObjectRecord]:
        """Batch exact migration targets while preserving validation exceptions."""
        self._check_session_freshness(namespace)
        namespace_definition = self._enforce_registered_read_policy(
            namespace=namespace,
            expected_class=expected_class,
        )
        object_key_digests = tuple(dict.fromkeys(secure_object_key_digest(key) for key in object_keys))
        if not object_key_digests:
            return
        with session_scope(self._engine) as session:
            rows = [
                row
                # One read transaction; the keys are bound in slices below SQLite's variable limit.
                for start in range(0, len(object_key_digests), OBJECT_KEY_SELECT_CHUNK)
                for row in session.execute(
                    select(secure_objects_table)
                    .where(
                        secure_objects_table.c.namespace == namespace,
                        secure_objects_table.c.object_key.in_(
                            object_key_digests[start : start + OBJECT_KEY_SELECT_CHUNK]
                        ),
                    )
                    .order_by(secure_objects_table.c.object_key),
                )
            ]
            if len(object_key_digests) > OBJECT_KEY_SELECT_CHUNK:
                rows.sort(key=lambda row: bytes(row.object_key))
            for row in rows:
                yield self._record_from_row(
                    row,
                    expected_class=expected_class,
                    max_supported_version=max_supported_version,
                    namespace_definition=namespace_definition,
                )

    @staticmethod
    def _old_migration_targets(
        targets: Sequence[SecureObjectMigrationTarget],
        records: Mapping[tuple[str, str], SecureObjectRecord],
        stored_versions: Mapping[tuple[str, bytes], int],
    ) -> tuple[SecureObjectMigrationTarget, ...]:
        return tuple(
            target
            for target in targets
            if (record := records.get((target.namespace, target.object_key))) is not None
            and stored_versions.get((target.namespace, record.object_key), target.current_version)
            < target.current_version
        )

    def _apply_migration_targets(
        self,
        targets: Sequence[SecureObjectMigrationTarget],
        records: Mapping[tuple[str, str], SecureObjectRecord],
        write_provenance: str,
    ) -> None:
        self.apply_batch(
            tuple(
                SecureObjectWrite(
                    namespace=target.namespace,
                    object_key=target.object_key,
                    classification=target.expected_class,
                    schema_version=target.current_version,
                    written_at=clock_utc_now(),
                    payload=records[(target.namespace, target.object_key)].payload,
                    write_provenance=write_provenance,
                    expected_revision_id=records[(target.namespace, target.object_key)].revision_id,
                )
                for target in targets
            )
        )

    def iter_records_with_failures(
        self,
        namespace: str,
        *,
        expected_class: SensitivityClass,
        max_supported_version: int,
        batch_size: int = 256,
    ) -> Iterator[SecureObjectBatchLoadItem]:
        """Yield a typed outcome per stored row under ``namespace``.

        Each row is represented by either a
        :class:`~adapters.persistence.storage.sql.secure_object_records.SecureObjectRecord` (the
        row decrypts cleanly and matches the consumer's classification and
        schema-version contract) or a
        :class:`~adapters.persistence.storage.sql.secure_object_records.SecureObjectUnreadable` (the
        on-wire ciphertext exists but cannot be decrypted under the current
        master key, or its metadata fails the consumer's contract).

        The iterator is fault-isolated: a failure on row ``N`` does not
        prevent rows ``> N`` from being inspected. Consumers count the
        failures and decide how to report them; nothing is auto-deleted.

        Args:
            namespace: The storage namespace whose rows are scanned.
            expected_class: The
                :class:`~core.classification.policies.SensitivityClass`
                all rows in this namespace must carry; rows with a differing
                classification are yielded as
                :class:`~adapters.persistence.storage.sql.secure_object_records.SecureObjectUnreadable`.
            max_supported_version: The consumer's current ``schema_version``
                ceiling. Rows above it, or below it without a complete
                registered upgrade chain, are yielded
                as :class:`~adapters.persistence.storage.sql.secure_object_records.SecureObjectUnreadable`.
            batch_size: SQLAlchemy ``yield_per`` chunk size for the raw row
                scan. The default keeps memory bounded for large namespaces
                while preserving deterministic ``(object_key ASC)`` order.

        Yields:
            One ``SecureObjectBatchLoadItem`` per stored row — either a
            :class:`~adapters.persistence.storage.sql.secure_object_records.SecureObjectRecord` or
            a :class:`~adapters.persistence.storage.sql.secure_object_records.SecureObjectUnreadable`.

        Raises:
            StorageValidationError: When ``batch_size`` is less than 1.
        """
        self._check_session_freshness(namespace)
        if batch_size < 1:
            raise StorageValidationError(
                context={"batch_size": batch_size},
                translated_message="errors.integrity.integrity_storage_secure_object_batch_size",
            )
        namespace_definition = self._enforce_registered_read_policy(
            namespace=namespace,
            expected_class=expected_class,
        )
        with session_scope(self._engine) as session:
            stmt = (
                text(
                    "SELECT id, object_key, classification, schema_version, "
                    "written_at, payload, revision_id, previous_revision_id, "
                    "payload_hash, ciphertext_hash, previous_payload_hash "
                    "FROM secure_objects WHERE namespace = :namespace "
                    "ORDER BY object_key",
                )
                .bindparams(bindparam("namespace", value=namespace))
                .columns(
                    id=secure_objects_table.c.id.type,
                    object_key=secure_objects_table.c.object_key.type,
                    classification=secure_objects_table.c.classification.type,
                    schema_version=secure_objects_table.c.schema_version.type,
                    written_at=secure_objects_table.c.written_at.type,
                )
                .execution_options(stream_results=True, yield_per=batch_size)
            )
            for raw in session.execute(stmt):
                yield self._list_item_from_raw_row(
                    raw,
                    namespace=namespace,
                    expected_class=expected_class,
                    max_supported_version=max_supported_version,
                    namespace_definition=namespace_definition,
                )

    def _list_item_from_raw_row(
        self,
        raw: object,
        *,
        namespace: str,
        expected_class: SensitivityClass,
        max_supported_version: int,
        namespace_definition: SecureObjectNamespaceDefinition | None,
        payload_key: bytes | None = None,
    ) -> SecureObjectBatchLoadItem:
        return secure_object_list_item_from_raw_row(
            raw,
            namespace=namespace,
            expected_class=expected_class,
            max_supported_version=max_supported_version,
            namespace_definition=namespace_definition,
            enforce_registered_row_schema=self._enforce_registered_row_schema,
            payload_key=payload_key,
        )

    def _require_call_session_current(self, namespace: str, call_keys: SecureObjectCallKeys) -> None:
        """Refuse to release a call's decoded rows unless its session is still in force.

        Runs after the rows were decoded under ``call_keys`` and before any is
        released. The first check is the one every repository call opens
        with, minus the idle touch the call already made: a sealed, expired or
        rebucketed session refuses here exactly as it would at the start of a
        call. The second repeats the per-key resolution's own refusals and
        adds identity: a different session, even a fresh one for the same
        bucket, did not authorize this read.
        """
        self._check_session_freshness(namespace, touch=False)
        if not call_keys.still_active():
            raise runtime_not_ready_error(StorageRuntimeReadinessCode.SESSION_CHANGED)

    def load(
        self,
        namespace: str,
        object_key: str,
        *,
        expected_class: SensitivityClass,
        max_supported_version: int,
    ) -> SecureObjectRecord | None:
        """Load and decrypt one secure-object row, returning ``None`` when absent.

        Returns a :class:`~adapters.persistence.storage.sql.secure_object_records.SecureObjectRecord`
        when the row is present and decrypts under the expected class/version.

        Args:
            namespace: The storage namespace to look in.
            object_key: The natural string key identifying the record.
            expected_class: The
                :class:`~core.classification.policies.SensitivityClass`
                the consumer expects.
            max_supported_version: Highest ``schema_version`` the consumer supports.
        """
        self._check_session_freshness(namespace)
        namespace_definition = self._enforce_registered_read_policy(
            namespace=namespace,
            expected_class=expected_class,
        )
        with session_scope(self._engine) as session:
            row = session.execute(
                select(secure_objects_table).where(
                    secure_objects_table.c.namespace == namespace,
                    secure_objects_table.c.object_key == object_key,
                ),
            ).one_or_none()
            if row is None:
                return None
            return self._record_from_row(
                row,
                expected_class=expected_class,
                max_supported_version=max_supported_version,
                namespace_definition=namespace_definition,
            )

    def peek_metadata(self, namespace: str, object_key: str) -> SecureObjectMetadata | None:
        """Return :class:`SecureObjectMetadata` for one object without decrypting it.

        Returns ``None`` when no row matches. Never decrypts the payload
        column; callers use this to fingerprint an envelope they intend
        to discard (e.g. the workflow-state reset recovery path).
        """
        self._check_session_freshness(namespace)
        # Resolve the row id through the typed column so the HashedLookup
        # binding hashes ``object_key`` consistently with the rest of
        # the repository, then read the raw row through ``text()`` so
        # the encrypted payload column is not auto-decrypted.
        with session_scope(self._engine) as session:
            row_id = session.execute(
                select(secure_objects_table.c.id).where(
                    secure_objects_table.c.namespace == namespace,
                    secure_objects_table.c.object_key == object_key,
                ),
            ).scalar_one_or_none()
            if row_id is None:
                return None
            stmt = (
                text(
                    "SELECT classification, schema_version, written_at, payload FROM secure_objects WHERE id = :row_id",
                )
                .bindparams(bindparam("row_id", value=int(row_id)))
                .columns(
                    classification=secure_objects_table.c.classification.type,
                    schema_version=secure_objects_table.c.schema_version.type,
                    written_at=secure_objects_table.c.written_at.type,
                )
            )
            classification, schema_version, written_at, payload = cast(
                "Result[str, int, datetime, Buffer]",
                session.execute(stmt),
            ).one()
        return SecureObjectMetadata(
            namespace=namespace,
            classification=str(classification),
            schema_version=int(schema_version),
            # Re-attach UTC exactly as the record read path does, so peeking a
            # row and loading it report the same instant rather than an aware
            # and a naive spelling of it.
            written_at=coerce_utc_aware(written_at),
            byte_length=len(bytes(payload)),
        )

    def peek_many_schema_versions(self, namespace: str, object_keys: Iterable[str]) -> Mapping[str, int]:
        """Return schema versions for exact natural keys without loading ciphertext."""
        self._check_session_freshness(namespace)
        keys = tuple(dict.fromkeys(object_keys))
        if not keys:
            return dict[str, int]()
        key_by_digest = {secure_object_key_digest(key): key for key in keys}
        digests = tuple(key_by_digest)
        rows: list[tuple[Buffer, int]] = []
        # One read transaction; the keys are bound in slices below SQLite's variable limit.
        with session_scope(self._engine) as session:
            for start in range(0, len(digests), OBJECT_KEY_SELECT_CHUNK):
                stmt = (
                    text(
                        "SELECT object_key, schema_version "
                        "FROM secure_objects WHERE namespace = :namespace AND object_key IN :object_keys",
                    )
                    .bindparams(
                        bindparam("namespace", value=namespace),
                        bindparam(
                            "object_keys", value=digests[start : start + OBJECT_KEY_SELECT_CHUNK], expanding=True
                        ),
                    )
                    .columns(
                        object_key=secure_objects_table.c.object_key.type,
                        schema_version=secure_objects_table.c.schema_version.type,
                    )
                )
                rows.extend(cast("Result[Buffer, int]", session.execute(stmt)).all())
        return {key_by_digest[bytes(object_key)]: int(schema_version) for object_key, schema_version in rows}

    def holds_rows_below_schema_version(self, namespace: str, schema_version: int) -> bool:
        """Return whether any row of ``namespace`` is stored under a schema version below ``schema_version``.

        One statement over the stored version column; no key is digested and no payload is read.
        """
        self._check_session_freshness(namespace)
        with session_scope(self._engine) as session:
            found = session.execute(
                select(secure_objects_table.c.id)
                .where(
                    secure_objects_table.c.namespace == namespace,
                    secure_objects_table.c.schema_version < schema_version,
                )
                .limit(1),
            ).first()
        return found is not None

    def peek_many_revision_ids(self, namespace: str, object_keys: Iterable[str]) -> Mapping[str, str | None]:
        """Return the stored revision id of each present natural key without loading ciphertext.

        A key with no row is absent from the result; a present row written
        before revisions were recorded maps to ``None``.
        """
        self._check_session_freshness(namespace)
        keys = tuple(dict.fromkeys(object_keys))
        if not keys:
            return dict[str, str | None]()
        key_by_digest = {secure_object_key_digest(key): key for key in keys}
        digests = tuple(key_by_digest)
        rows: list[tuple[Buffer, str | None]] = []
        # One read transaction; the keys are bound in slices below SQLite's variable limit.
        with session_scope(self._engine) as session:
            for start in range(0, len(digests), OBJECT_KEY_SELECT_CHUNK):
                stmt = (
                    text(
                        "SELECT object_key, revision_id "
                        "FROM secure_objects WHERE namespace = :namespace AND object_key IN :object_keys",
                    )
                    .bindparams(
                        bindparam("namespace", value=namespace),
                        bindparam(
                            "object_keys", value=digests[start : start + OBJECT_KEY_SELECT_CHUNK], expanding=True
                        ),
                    )
                    .columns(
                        object_key=secure_objects_table.c.object_key.type,
                        revision_id=secure_objects_table.c.revision_id.type,
                    )
                )
                rows.extend(cast("Result[Buffer, str | None]", session.execute(stmt)).all())
        return {
            key_by_digest[bytes(object_key)]: (None if revision_id is None else str(revision_id))
            for object_key, revision_id in rows
        }

    def delete(self, namespace: str, object_key: str) -> bool:
        """Delete one object if it exists, admitted like every other mutation."""
        self._check_session_freshness(namespace)
        deleted = False

        def commit() -> None:
            nonlocal deleted
            with session_scope(self._engine) as session:
                # CAST-RATIONALE-SECURE-OBJECTS-SQLALCHEMY-CURSOR-DELETE:
                # SQLAlchemy types ``Connection.execute()`` as ``Result[Any]``; a
                # DML DELETE always yields a rowcount-bearing result.
                result = cast(
                    RowcountResult,
                    session.execute(
                        delete(secure_objects_table).where(
                            secure_objects_table.c.namespace == namespace,
                            secure_objects_table.c.object_key == object_key,
                        ),
                    ),
                )
                deleted = bool(result.rowcount and result.rowcount > 0)
                replace_object_routes(
                    session, namespace=namespace, object_key_digest=secure_object_key_digest(object_key), routes=()
                )
                if deleted:
                    advance_namespace_generations(session, {namespace})

        self._commit_prepared_mutation(commit)
        return deleted

    def _record_from_row(
        self,
        row: object,
        *,
        expected_class: SensitivityClass,
        max_supported_version: int,
        namespace_definition: SecureObjectNamespaceDefinition | None = None,
    ) -> SecureObjectRecord:
        return secure_object_record_from_row(
            row,
            expected_class=expected_class,
            max_supported_version=max_supported_version,
            namespace_definition=namespace_definition,
            enforce_registered_row_schema=self._enforce_registered_row_schema,
        )
