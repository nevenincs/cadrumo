"""Encrypted SQL repository with atomic per-bucket transaction reads and writes."""

from __future__ import annotations

import weakref
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from pydantic_core import InitErrorDetails
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ....application.ledger.business_money import MonthTotals
from ....core.config import load_settings
from ....core.errors.hierarchy import CoreValidationError, InternalInvariantError
from ....core.hashing import sha256_hex
from ....core.logging import get_logger
from ....core.time.clock import now
from ....domain.bienes_inversion.register import (
    BienesInversionIvaRegister,
)
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.transactions.date_partition import (
    LedgerDatePartition,
    OutOfWindowTransactionSummary,
)
from ....domain.transactions.dates import TransactionDateKind, transaction_filing_date
from ....domain.transactions.enums import TransactionLifecycleState
from ....domain.transactions.errors import (
    LedgerStorageError,
    StoredTransactionDriftError,
    TransactionValidationError,
)
from ....domain.transactions.facets import TransactionFacet, transaction_facets
from ....domain.transactions.import_fingerprints import StoredImportKeys
from ....domain.transactions.ledger_links import LedgerLinkSubject
from ....domain.transactions.loaded_catalogue import catalogue_from_loaded_transactions
from ....domain.transactions.models import (
    Transaction,
    TransactionCatalogue,
    require_no_figures_without_business,
    validate_authenticated_stored_transaction_json,
    validate_stored_transaction_json,
)
from ....domain.transactions.repository import transaction_index_object_key, transaction_object_key
from ....domain.transactions.state_tally import TransactionStateTally
from ....domain.transactions.withheld_figures import figures_held_without_business, withhold_figures_without_business
from ..storage.envelope.governed_fact_codec import encode_governed_envelope_payload
from ..storage.errors import (
    ClassificationError,
    EnvelopeVersionError,
    SecureObjectRowIdentityError,
)
from ..storage.secure_object_namespaces import (
    LEDGER_MONTH_TOTALS_NAMESPACE,
    PROFILE_BIENES_INVERSION_IVA_REGISTER_NAMESPACE,
    TRANSACTION_CATALOGUE_NAMESPACE,
)
from ..storage.sql.secure_object_writes import OBJECT_KEY_SELECT_CHUNK
from ..storage.sql.secure_objects import SecureObjectMigrationTarget
from ..storage.sql.tables import ledger_transaction_index_table, secure_objects_table
from .bienes_inversion import BienesInversionIvaRegisterRepository
from .ledger_month_totals import LedgerMonthTotalsStore, MonthDelta, month_of
from .ledger_readiness import record_ledger_change
from .store_upgrade import ProfileStoreNeedsUpgradeError
from .stored_row_text import stored_row_may_mention
from .transaction_authority_validation import validate_iva_authority_migration
from .transaction_date_projection import (
    OUT_OF_WINDOW_ROW_PROJECTION_LIMIT,
    project_out_of_window_index_entries,
)
from .transaction_revision_guards import require_transaction_edit_link_identity
from .transaction_row_contracts import (
    TransactionMembershipIndex,
    require_persisted_transaction_timestamps,
)
from .transaction_row_index import (
    bucket_holds_transactions,
    build_dated_fact_index,
    build_facet_index,
    build_lineage_index,
    build_tally_index,
    dated_fact_index_built,
    dated_facts,
    day_counted_transaction_count,
    delete_index_rows,
    facet_date_page,
    facet_index_built,
    filed_day_counts,
    filing_date_page,
    filing_dates_of,
    heirs_of_superseded_prefix,
    identified_date_page,
    index_rows_unchanged,
    indexed_among,
    indexed_ids_in_filing_window,
    indexed_ids_with_prefix,
    indexed_transaction_count,
    indexed_transaction_ids,
    insert_index_rows,
    lineage_index_built,
    mark_dated_facts_built_while_unindexed,
    mark_facets_built_while_unindexed,
    mark_lineage_built_while_unindexed,
    mark_tally_built_while_unindexed,
    membership_digest,
    replace_index_rows,
    rewrite_bucket_index,
    tallied_filing_years,
    tallied_row_count,
    tally_counts,
    tally_index_built,
    transaction_ids_for_provider_id,
)
from .transaction_row_writes import (
    FigureDrop,
    evidence_reference_lookup,
    evidence_references_built_lookup,
    import_fingerprint_lookup,
    import_keys_built_lookup,
    invoice_citation_lookup,
    invoice_citations_built_lookup,
    ledger_link_lookup,
    ledger_links_built_lookup,
    movement_amount_lookup,
    movement_amounts_built_lookup,
    movement_day_lookup,
    split_group_lookup,
    stored_rows_holding_figures,
    transaction_row_deletion,
    transaction_row_routes,
    transaction_row_write,
    with_withheld_figure_trace,
)
from .transaction_storage_failures import translating_transaction_storage_failures

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    from sqlalchemy import Connection

    from ....core.secure_object_write import SecureObjectRevisionAssertion, SecureObjectWrite
    from ....domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..storage.envelope.contract import Envelope
    from ..storage.sql.secure_object_records import SecureObjectDeletion
    from ..storage.sql.secure_objects import SecureObjectRepository
    from .ledger_month_results import LedgerMonthResultStore


_MONTH_TOTALS_ATTEMPTS = 8
_log = get_logger(__name__)
_NAMESPACE = TRANSACTION_CATALOGUE_NAMESPACE.namespace


def _secure_objects_for_bucket(bucket_id: str) -> SecureObjectRepository:
    """Return the runtime-created secure-object repository for ``bucket_id``."""
    from ..storage.runtime_repository import secure_object_repository_for_bucket

    return secure_object_repository_for_bucket(bucket_id, load_settings())


class TransactionCatalogueRepository:
    """Repository over the encrypted SQL-backed transaction catalogue.

    Every instance is bound to one profile bucket via ``bucket_id``. The
    catalogue is stored as one secure-object row per transaction (keyed
    ``transaction:{bucket_id}:{transaction_id}``) inside the
    :data:`~adapters.persistence.storage.secure_object_namespaces.TRANSACTION_CATALOGUE_NAMESPACE`
    namespace, so two operator profiles never share transaction storage and a
    single-transaction mutation touches a single row. Each
    :class:`~domain.transactions.models.Transaction` payload is wrapped in
    :class:`~adapters.persistence.storage.envelope.contract.Envelope` before
    :class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
    persists it.

    Which transactions the bucket holds is the bucket's rows of
    ``ledger_transaction_index``, written in the transaction that writes each
    encrypted row together with a keyed digest of the row's provider id. An
    add, a lookup by id or provider id, a date window and a page are therefore
    index reads followed by the decryption of exactly the rows they return,
    whatever the size of the ledger. A whole-catalogue reader states the
    catalogue's revision as the namespace write counter, one integer the
    storage funnel advances with every row it writes or deletes. A bucket
    written before this layout carried its membership as one encrypted list;
    the first read or write of its rows moves that list into the index in one
    transaction.

    The class exposes the concrete load/save implementation
    behind
    :class:`~domain.transactions.protocols.TransactionCatalogueRepositoryProtocol`.

    ``_serialized_hash_cache`` is a write-path optimization: it memoizes the
    stored-envelope SHA-256 of each loaded frozen
    :class:`~domain.transactions.models.Transaction`
    instance, populated once per row at :meth:`load` and consulted by
    :meth:`_reconcile` before re-serializing an untouched row.

    Keying is identity-based (``id(transaction)``), not value-based:
    ``Transaction``'s pydantic-generated ``__hash__`` is unusable as a dict key
    because :attr:`~domain.transactions.raw_transaction.RawTransaction.raw_fields` is stored as
    a ``mappingproxy`` (unhashable), which rules out a plain
    :class:`~weakref.WeakKeyDictionary` (it hashes the key object itself). A
    bare ``id()`` integer key alone would risk a GC-recycle hazard -- a
    collected instance's address could be reused by an
    unrelated object -- so each cache entry is paired with a
    :class:`~weakref.finalize` callback that evicts the ``id()`` entry the
    INSTANT its ``Transaction`` is garbage-collected, before the address could
    be recycled for a different object. ``Transaction`` is strict-frozen, so a
    content edit always produces a NEW instance rather than mutating the
    loaded one; the edited instance's ``id()`` is simply absent from the cache
    (a miss, correctly falling through to fresh serialize-and-hash). The cache
    never substitutes for the save-time ``namespace_payload_hashes`` store-side
    scan; it only skips re-deriving the FRESH-SERIALIZATION side of that
    comparison for rows the same process already loaded unchanged.

    ``_transaction_revision_cache`` is the corresponding read-path cache for
    immutable transaction rows. Targeted reads first query the stored revision
    ids without loading ciphertext and reuse a validated ``Transaction`` only
    while that exact revision remains current. A changed, deleted, or
    revision-less row is loaded and validated again, so the cache cannot hide
    an external writer or legacy payload.
    """

    def __init__(
        self,
        *,
        bucket_id: str,
        objects: SecureObjectRepository | None = None,
    ) -> None:
        """Bind the repository to ``bucket_id``, resolving the bucket store when ``objects`` is omitted."""
        self._bucket_id = bucket_id.strip()
        if not self._bucket_id:
            raise LedgerStorageError(
                "bucket_id must not be blank",
                context={"repository": "transaction_catalogue", "operation": "object_key"},
            )
        self._objects = objects or _secure_objects_for_bucket(self._bucket_id)
        self._month_totals = LedgerMonthTotalsStore(self._objects, self._bucket_id)
        self._serialized_hash_cache: dict[int, str] = {}
        self._transaction_revision_cache: dict[str, tuple[str, Transaction]] = {}
        self._row_layout_ready = False
        self._row_layout_required = False
        self._seen_unindexed = False

    @property
    def bucket_id(self) -> str:
        """Return the profile bucket id this repository is bound to."""
        return self._bucket_id

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        """Return whether this bucket holds any persisted transactions."""
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            return bucket_holds_transactions(session, self._bucket_id)

    def load_revision(self) -> str:
        """Return a revision that changes whenever any transaction row is added, rewritten or removed.

        The revision is derived from the namespace write counter the storage
        funnel advances inside every transaction that writes or deletes a row,
        so reading it costs one indexed read whatever the size of the ledger.
        Where several buckets share one store a write to another bucket also
        advances it: a guarded writer may then be refused and retry, and is
        never admitted over a change it did not see.
        """
        return self._objects.namespace_revision(_NAMESPACE)

    def revision_assertions(self, *, expected_revision_id: str) -> tuple[SecureObjectRevisionAssertion, ...]:
        """Prepare the in-batch assertion that a previously read catalogue is unchanged."""
        from ....application.ledger.persistence_ports import LedgerPersistenceConflictError

        if self.load_revision() != expected_revision_id:
            raise LedgerPersistenceConflictError("transaction catalogue changed since its source read")
        return (self._catalogue_revision_assertion(expected_revision_id),)

    @staticmethod
    def _catalogue_revision_assertion(expected_revision_id: str) -> SecureObjectRevisionAssertion:
        from ....core.secure_object_write import SecureObjectRevisionAssertion

        return SecureObjectRevisionAssertion(
            namespace=_NAMESPACE,
            object_key="transaction-catalogue",
            expected_revision_id=expected_revision_id,
            whole_namespace=True,
        )

    def _load_catalogue(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        """Assemble this bucket's catalogue, validating every row in full.

        Only the stored-layout upgrade reads every row, because it rebuilds the
        indexes every other read names its rows through.
        """
        from ..storage.crypto.encrypted_columns import secure_object_key_digest

        index_ids = self._load_index_ids(operation=operation)
        if not index_ids:
            return TransactionCatalogue.from_transactions([], authority=operation)
        transaction_keys = {
            transaction_id: transaction_object_key(self._bucket_id, transaction_id)
            for transaction_id in sorted(index_ids)
        }
        # An ordinary read never upgrades: a row below the current schema is
        # refused before any payload is decrypted, and the explicit IVA
        # authority cutover is the only path that migrates. Reading through the
        # migration machinery here re-scanned every row's version and could
        # never find one to migrate.
        records_by_digest = {
            bytes(record.object_key): record
            for record in self._objects.load_many_current(
                TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                transaction_keys.values(),
                expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
                current_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
                refuse_legacy=self._refuse_targeted_implicit_migration,
            )
        }
        transactions: list[Transaction] = []
        for transaction_id, object_key in transaction_keys.items():
            record = records_by_digest.get(secure_object_key_digest(object_key))
            if record is None:
                continue
            transaction = self._validated_catalogue_row(
                record.payload,
                transaction_id,
                authenticated=False,
                authority=operation,
            )
            self._assert_transaction_row_identity(transaction, expected_transaction_id=transaction_id)
            # Write-path cache: memoize the stored envelope's payload hash against this exact
            # loaded instance. An untouched row at save time is the SAME
            # object (frozen models never mutate in place), so ``_reconcile``
            # can reuse this hash instead of re-serializing the row.
            self._cache_serialized_hash(transaction, sha256_hex(record.payload))
            transactions.append(transaction)
        _log.debug(
            "loaded transaction catalogue bucket_id=%s entries=%d",
            self._bucket_id,
            len(transactions),
        )
        return catalogue_from_loaded_transactions(transactions)

    def _validated_catalogue_row(
        self,
        payload: bytes,
        transaction_id: str,
        *,
        authenticated: bool,
        authority: GovernedFactSource,
    ) -> Transaction:
        """Decode a current transaction row with all schema and classification refusals."""
        from ..storage.schema_lineage import (
            inner_envelope_classification_is_expected,
            inner_envelope_version_is_current,
        )

        # The row is parsed once, in JSON mode, which the envelope's
        # ``strict=True`` config needs for string -> datetime and string -> enum
        # coercion. The store decrypted it under its AEAD binding in the same
        # call, so an ordinary read decodes it as an authenticated stored row.
        envelope = self._decode_catalogue_row(payload, authenticated=authenticated, authority=authority)
        if not inner_envelope_classification_is_expected(
            envelope.classification, TRANSACTION_CATALOGUE_NAMESPACE.sensitivity
        ):
            # errors.integrity.integrity_storage_classification is this
            # adapters/persistence/profile layer's own classification-mismatch
            # key (shared with buckets.py at this same layer). It is
            # deliberately NOT merged with
            # application.user_profile.errors.repository_classification_mismatch
            # (see application/user_profile/repository.py) even though both
            # report the same abstract condition: that key belongs to a
            # different architectural layer (the application-layer profile
            # repository, not this raw secure-object storage adapter), and
            # unifying across the adapter/application boundary would blur
            # which layer owns the message.
            raise ClassificationError(
                context={
                    "namespace": TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                    "object_key": transaction_object_key(self._bucket_id, transaction_id),
                    "bucket_id": self._bucket_id,
                    "classification": envelope.classification.value,
                    "expected": TRANSACTION_CATALOGUE_NAMESPACE.sensitivity.value,
                },
                translated_message="errors.integrity.integrity_storage_classification",
            )
        if not inner_envelope_version_is_current(
            envelope.schema_version, TRANSACTION_CATALOGUE_NAMESPACE.schema_version
        ):
            # The authenticated-row exemption covers only the current schema, so
            # a row of any other version is validated in full before it is refused.
            self._decode_catalogue_row(payload, authenticated=False, authority=authority)
            raise EnvelopeVersionError(
                context={
                    "namespace": TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                    "object_key": transaction_object_key(self._bucket_id, transaction_id),
                    "bucket_id": self._bucket_id,
                    "schema_version": envelope.schema_version,
                    "expected": TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
                },
                translated_message="errors.integrity.integrity_storage_envelope_version",
            )
        # A row stored before personal rows were refused business figures is
        # read without them; its bytes stay as stored until its next write.
        return withhold_figures_without_business(envelope.payload, authority=authority)

    def _decode_catalogue_row(
        self, payload: bytes, *, authenticated: bool, authority: GovernedFactSource
    ) -> Envelope[Transaction]:
        """Decode one stored row, translating a validation failure into drift.

        ``authenticated`` selects the authenticated stored-row decode, which only
        a row the store decrypted in this call and written under the current
        schema version may use; every other row is validated in full.
        """
        from ..storage.envelope.contract import Envelope

        try:
            if authenticated:
                envelope = validate_authenticated_stored_transaction_json(
                    Envelope[Transaction],
                    payload,
                    authority=authority,
                )
            else:
                envelope = validate_stored_transaction_json(
                    Envelope[Transaction],
                    payload,
                    authority=authority,
                )
            # A row that lost its D6 lifecycle timestamps is refused rather than
            # returned with the defaults the decode stamped on it.
            require_persisted_transaction_timestamps(envelope.payload)
        except (
            ValidationError,
            TransactionValidationError,
            RegistryValidationError,
            CoreValidationError,
        ) as exc:
            _log.error(
                "transaction row schema drift bucket_id=%s",
                self._bucket_id,
                exc_info=True,
            )
            raise StoredTransactionDriftError(self._bucket_id, _wrap_drift_validation_error(exc)) from exc
        return envelope

    def migrate_iva_deduction_authority(
        self,
        *,
        asset_profile_id: str,
        operation: PinnedAuthorityOperation,
    ) -> BienesInversionIvaRegister:
        """Migrate the catalogue and return its reciprocal Bienes authority."""
        if asset_profile_id != self._bucket_id:
            raise LedgerStorageError("transaction and bienes-inversion profiles must be identical")
        # Only a row stored below its namespace's current schema is migrated. The stored version column
        # answers that for the whole ledger at once, so a migrated store has no row read or keyed here.
        if not any(
            self._objects.holds_rows_below_schema_version(definition.namespace, definition.schema_version)
            for definition in (TRANSACTION_CATALOGUE_NAMESPACE, PROFILE_BIENES_INVERSION_IVA_REGISTER_NAMESPACE)
        ):
            return BienesInversionIvaRegisterRepository(bucket_id=asset_profile_id).load()
        listed_ids = self._membership_list_ids(require_current=False)
        if listed_ids is None:
            with self._objects.guarded_session_scope() as session:
                index_ids = indexed_transaction_ids(session, self._bucket_id)
        else:
            index_ids = listed_ids
        if not index_ids:
            return BienesInversionIvaRegisterRepository(bucket_id=asset_profile_id).load()
        membership_keys = () if listed_ids is None else (transaction_index_object_key(self._bucket_id),)
        transaction_keys = {
            transaction_id: transaction_object_key(self._bucket_id, transaction_id) for transaction_id in index_ids
        }

        bienes_definition = PROFILE_BIENES_INVERSION_IVA_REGISTER_NAMESPACE
        bienes_key = bienes_definition.require_default_object_key()

        self._objects.migrate_targets_atomically(
            (
                *(
                    SecureObjectMigrationTarget(
                        TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                        key,
                        TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
                        TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
                    )
                    for key in (*membership_keys, *transaction_keys.values())
                ),
                SecureObjectMigrationTarget(
                    bienes_definition.namespace,
                    bienes_key,
                    bienes_definition.sensitivity,
                    bienes_definition.schema_version,
                ),
            ),
            validate_upgraded_payloads=lambda payloads: validate_iva_authority_migration(
                self._bucket_id,
                payloads,
                bienes_definition=bienes_definition,
                bienes_key=bienes_key,
                asset_profile_id=asset_profile_id,
                operation=operation,
            ),
            write_provenance="transaction-catalogue:iva-deduction-migration",
        )
        return BienesInversionIvaRegisterRepository(bucket_id=asset_profile_id).load()

    def save(
        self,
        catalogue: TransactionCatalogue,
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Persist ``catalogue`` as per-transaction encrypted rows.

        Only rows whose content changed are rewritten; transactions removed from
        the catalogue are deleted. The whole diff commits atomically.

        Args:
            catalogue: The :class:`TransactionCatalogue` to persist.
            operation: The pinned authority the rows are validated and encoded under.
        """
        self._commit_catalogue(catalogue, (), operation=operation)

    def save_with_secure_object_writes(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Persist ``catalogue`` plus related secure objects in one unit of work.

        The per-transaction diff (changed rows + deletions), its index rows and
        ``extra_writes`` (e.g. bucket-event history, invoice catalogue) commit
        atomically, so a ledger mutation and its co-emitted records remain
        all-or-nothing.

        Args:
            catalogue: The :class:`TransactionCatalogue` to persist.
            extra_writes: Additional secure object writes to commit atomically.
            operation: The pinned authority the rows are validated and encoded under.
        """
        self._commit_catalogue(catalogue, extra_writes, operation=operation)

    def _commit_catalogue(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Commit the catalogue diff, its index rows and ``extra_writes`` in one transaction."""
        self._ensure_row_layout(operation=operation)
        writes, deletions, drops, update_index, written, removed_ids = self._reconcile(
            catalogue,
            operation=operation,
        )
        self._apply_keeping_month_totals(
            (*writes, *self._with_withheld_figure_trace(extra_writes, drops)),
            deletions,
            written=written,
            removed=removed_ids,
            assertions=(),
            update_routing=update_index,
        )
        _log.info(
            "saved transaction catalogue bucket_id=%s entries=%d rewritten=%d deleted=%d extra_writes=%d",
            self._bucket_id,
            len(catalogue.transactions),
            len(writes),
            len(deletions),
            len(extra_writes),
        )

    @translating_transaction_storage_failures
    def find_by_provider_transaction_id(
        self, provider_transaction_id: str, *, operation: PinnedAuthorityOperation
    ) -> Transaction | None:
        """Return the stored transaction carrying ``provider_transaction_id``, by one index probe.

        The probe reads the keyed provider-id digest and decrypts only the rows
        it names; the decrypted row's own provider id decides the match.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            candidate_ids = transaction_ids_for_provider_id(session, self._bucket_id, provider_transaction_id)
        for transaction in self._load_transactions_by_ids(
            candidate_ids, read_context="provider id read", operation=operation
        ):
            if transaction.raw.provider_transaction_id == provider_transaction_id:
                return transaction
        return None

    @translating_transaction_storage_failures
    def insert_with_secure_object_writes(
        self,
        transactions: tuple[Transaction, ...],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        absent_provider_transaction_ids: tuple[str, ...] = (),
        absent_import_fingerprints: tuple[str, ...] = (),
        derived_import_fingerprints: Mapping[str, str] | None = None,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Add new transactions and related secure objects in one transaction, without reading the ledger.

        Every row is written under an absent-row guard and indexed in the same
        transaction, so the cost is that of the rows added. A transaction id
        the bucket already holds, a stored row carrying one of
        ``absent_provider_transaction_ids``, or a stored row a re-import would
        recognise by one of ``absent_import_fingerprints`` refuses the whole
        batch as a conflict before anything is written.
        ``derived_import_fingerprints`` names, by transaction id, the re-import
        fingerprint the caller derived from a row's raw movement, direction and
        own account; a row it does not name has its fingerprint derived here.

        Raises:
            LedgerPersistenceConflictError: When a row, a named provider id or
                a named import fingerprint is already stored.
        """
        from ....application.ledger.persistence_ports import LedgerPersistenceConflictError
        from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID
        from ..storage.sql.secure_object_writes import routed_lookups_held

        if not transactions:
            raise LedgerStorageError("a ledger insert requires at least one transaction")
        self._ensure_row_layout(operation=operation)
        transaction_ids = [transaction.transaction_id for transaction in transactions]
        if len(set(transaction_ids)) != len(transaction_ids):
            raise LedgerPersistenceConflictError("a ledger insert names one transaction twice")
        writes = tuple(
            transaction_row_write(
                bucket_id=self._bucket_id,
                transaction=transaction,
                written_at=transaction.modified_at,
                payload=self._serialise_transaction(transaction, operation=operation, validate=True),
                expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID,
                derived_import_fingerprint=(
                    None
                    if derived_import_fingerprints is None
                    else derived_import_fingerprints.get(transaction.transaction_id)
                ),
            )
            for transaction in transactions
        )

        def require_absent(session: Connection) -> None:
            # The rows themselves are refused by their absent-row guard and the index identity.
            for provider_transaction_id in absent_provider_transaction_ids:
                if transaction_ids_for_provider_id(session, self._bucket_id, provider_transaction_id):
                    raise LedgerPersistenceConflictError("a transaction with this provider id is already stored")
            fingerprint_lookups = [
                import_fingerprint_lookup(self._bucket_id, fingerprint) for fingerprint in absent_import_fingerprints
            ]
            if routed_lookups_held(session, _NAMESPACE, fingerprint_lookups):
                raise LedgerPersistenceConflictError("a movement of this ledger insert is already stored")

        def index_rows(session: Connection) -> None:
            self._mark_lineage_of_first_rows(session)
            insert_index_rows(session, self._bucket_id, transactions, authority=operation)

        try:
            self._apply_keeping_month_totals(
                (*writes, *extra_writes),
                written=transactions,
                precondition=require_absent,
                update_routing=index_rows,
            )
        except IntegrityError as exc:
            raise LedgerPersistenceConflictError("a transaction of this ledger insert is already stored") from exc
        _log.debug(
            "inserted transactions bucket_id=%s rows=%d extra_writes=%d",
            self._bucket_id,
            len(transactions),
            len(extra_writes),
        )

    def replace_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        replacement: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Atomically replace one opened row without rewriting other catalogue members.

        The opened value is compared with the encrypted row and its revision is
        carried into the batch. A concurrent change to that row, a collision
        with the new identity, or a concurrent membership-index write therefore
        rolls the whole transaction and its audit event back.
        """
        require_transaction_edit_link_identity(current, replacement)
        self._replace_opened_row(current, replacement, extra_writes, operation=operation)

    def replace_link_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        replacement: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Atomically replace one opened row whose invoice association changes.

        For the owner of the reciprocal link alone: ``extra_writes`` carries the
        invoice side, so both sides land or neither does. The row keeps its
        identity; the guards are those of an ordinary one-row replacement.
        """
        if replacement.transaction_id != current.transaction_id:
            raise TransactionValidationError("an invoice association change cannot change the transaction identity")
        self._replace_opened_row(current, replacement, extra_writes, operation=operation)

    def _replace_opened_row(
        self,
        current: Transaction,
        replacement: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        from ....application.ledger.persistence_ports import LedgerPersistenceConflictError
        from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID

        self._ensure_row_layout(operation=operation)
        stored_row, old_revision = self._opened_stored_row(current, operation=operation)
        old_id = current.transaction_id
        new_id = replacement.transaction_id
        writes: list[SecureObjectWrite] = [
            transaction_row_write(
                bucket_id=self._bucket_id,
                transaction=replacement,
                written_at=replacement.modified_at,
                payload=self._serialise_transaction(replacement, operation=operation, validate=True),
                expected_revision_id=(old_revision if old_id == new_id else ABSENT_SECURE_OBJECT_REVISION_ID),
            )
        ]
        deletions: tuple[SecureObjectDeletion, ...] = ()
        if old_id != new_id:
            deletions = (
                transaction_row_deletion(
                    bucket_id=self._bucket_id, transaction_id=old_id, expected_revision_id=old_revision
                ),
            )
        held = figures_held_without_business(stored_row, authority=operation)
        drops = {new_id: (held, replacement.modified_at)} if held else {}
        batch = (*writes, *self._with_withheld_figure_trace(extra_writes, drops))
        moved = () if old_id == new_id else (old_id,)
        if index_rows_unchanged(current, replacement, authority=operation):
            self._apply_keeping_month_totals(batch, deletions, written=(replacement,), removed=moved)
            return

        def reindex(session: Connection) -> None:
            if delete_index_rows(session, self._bucket_id, [old_id]) != 1:
                raise LedgerPersistenceConflictError("transaction membership changed during edit")
            insert_index_rows(session, self._bucket_id, (replacement,), authority=operation)

        try:
            self._apply_keeping_month_totals(
                batch, deletions, written=(replacement,), removed=moved, update_routing=reindex
            )
        except IntegrityError as exc:
            raise LedgerPersistenceConflictError("transaction membership changed during edit") from exc

    def transaction_ids_with_prefix(self, prefix: str, *, operation: PinnedAuthorityOperation) -> tuple[str, ...]:
        """Return, in order, the stored transaction ids that start with ``prefix``, read from the id index."""
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            return indexed_ids_with_prefix(session, self._bucket_id, prefix)

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``invoice_ids``, the ordered stored ids of the transactions that cite it.

        Answered by keyed lookup, the same number of reads whatever the number
        of invoices up to one key slice: one for whether the bucket's rows
        carry the lookup, one for every invoice asked about. A bucket whose
        rows were written before rows carried the lookup is refused until its
        store is upgraded.
        """
        self._require_lookups_built(invoice_citations_built_lookup(self._bucket_id), operation=operation)
        lookups = {invoice_citation_lookup(self._bucket_id, invoice_id): invoice_id for invoice_id in invoice_ids}
        found = self._objects.routed_values_many(_NAMESPACE, tuple(lookups))
        return {invoice_id: found[lookup] for lookup, invoice_id in lookups.items()}

    def evidence_references_held(
        self, references: Collection[str], *, operation: PinnedAuthorityOperation
    ) -> frozenset[str]:
        """Return the ones among ``references`` that a stored movement holds as its evidence or an attachment.

        Answered by keyed lookup, one read for whether the bucket's rows carry
        the lookup and one for every reference asked about, up to one key
        slice. A bucket whose rows were written before rows carried the lookup
        is refused until its store is upgraded.
        """
        self._require_lookups_built(evidence_references_built_lookup(self._bucket_id), operation=operation)
        lookups = {evidence_reference_lookup(self._bucket_id, reference): reference for reference in references}
        found = self._objects.routed_values_many(_NAMESPACE, tuple(lookups))
        held = [reference for lookup, reference in lookups.items() if found[lookup]]
        return frozenset[str](held)

    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``references``, the stored ids of the movements holding it as evidence or attachment.

        Answered by keyed lookup as :meth:`evidence_references_held` is.
        """
        self._require_lookups_built(evidence_references_built_lookup(self._bucket_id), operation=operation)
        lookups = {evidence_reference_lookup(self._bucket_id, reference): reference for reference in references}
        found = self._objects.routed_values_many(_NAMESPACE, tuple(lookups))
        return {reference: found[lookup] for lookup, reference in lookups.items()}

    def transaction_ids_moving_amounts(
        self, amount_keys: Collection[str], *, operation: PinnedAuthorityOperation
    ) -> frozenset[str]:
        """Return the stored ids of the movements that carry one of ``amount_keys``.

        The keys are those of :mod:`~cadrumo.domain.transactions.amount_keys`.
        Answered by keyed lookup, one read for whether the bucket's rows carry
        the lookup and one for every key asked about per key slice, whatever
        the number of stored rows. A bucket whose rows were written before
        rows carried it is refused until its store is upgraded.
        """
        self._require_lookups_built(movement_amounts_built_lookup(self._bucket_id), operation=operation)
        lookups = tuple(dict.fromkeys(movement_amount_lookup(self._bucket_id, key) for key in amount_keys))
        found = self._objects.routed_values_many(_NAMESPACE, lookups)
        return frozenset[str](transaction_id for lookup in lookups for transaction_id in found[lookup])

    def transaction_ids_in_split_groups(
        self, split_group_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``split_group_ids``, the stored ids of the rows a split or merge put in that group.

        Answered by keyed lookup as :meth:`transaction_ids_moving_amounts` is,
        under the same record that every stored row carries it.
        """
        self._require_lookups_built(movement_amounts_built_lookup(self._bucket_id), operation=operation)
        lookups = {split_group_lookup(self._bucket_id, group): group for group in split_group_ids}
        found = self._objects.routed_values_many(_NAMESPACE, tuple(lookups))
        return {group: found[lookup] for lookup, group in lookups.items()}

    def transaction_ids_linked_to(
        self, subject: LedgerLinkSubject, refs: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``refs``, the stored ids of the rows, in any lifecycle state, linked to that ``subject``.

        Answered by keyed lookup as :meth:`transaction_ids_in_split_groups` is,
        under its own record that every stored row carries the lookup.
        """
        self._require_lookups_built(ledger_links_built_lookup(self._bucket_id), operation=operation)
        lookups = {ledger_link_lookup(self._bucket_id, subject, ref): ref for ref in refs}
        found = self._objects.routed_values_many(_NAMESPACE, tuple(lookups))
        return {ref: found[lookup] for lookup, ref in lookups.items()}

    def dated_transaction_ids(
        self,
        kind: TransactionDateKind,
        start: date | None = None,
        end: date | None = None,
        *,
        operation: PinnedAuthorityOperation,
    ) -> Mapping[str, date]:
        """Return the ``kind`` date of each stored row stating one, within ``[start, end]`` when given.

        Read from the plain dated-fact rows; nothing is decrypted. A bucket
        whose rows were written before rows recorded these dates is refused
        until its store is upgraded.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            if not dated_fact_index_built(session, self._bucket_id) and bucket_holds_transactions(
                session, self._bucket_id
            ):
                raise ProfileStoreNeedsUpgradeError(store="ledger")
            return dated_facts(session, self._bucket_id, kind, start, end)

    @translating_transaction_storage_failures
    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the rows any of whose dates lies in ``[start, end]`` inclusive, decrypting no other row.

        The candidates are the rows whose eligible span overlaps the window,
        which always holds the filing date, and the rows whose dated facts name
        a booked or accrual date in it. A reader with its own date rule applies
        it to these rows: none that rule could place in the window is missing.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            if not dated_fact_index_built(session, self._bucket_id) and bucket_holds_transactions(
                session, self._bucket_id
            ):
                raise ProfileStoreNeedsUpgradeError(store="ledger")
            candidate_ids = set(
                session.execute(
                    select(ledger_transaction_index_table.c.transaction_id).where(
                        ledger_transaction_index_table.c.bucket_id == self._bucket_id,
                        ledger_transaction_index_table.c.eligible_from <= end,
                        ledger_transaction_index_table.c.eligible_to >= start,
                    ),
                ).scalars(),
            )
            for kind in TransactionDateKind:
                candidate_ids.update(dated_facts(session, self._bucket_id, kind, start, end))
        return catalogue_from_loaded_transactions(
            self._load_transactions_by_ids(candidate_ids, read_context="dated-range read", operation=operation)
        )

    def filed_day_counts(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> Mapping[date, int]:
        """Return how many stored rows are filed on each day of ``[start, end]``, decrypting none."""
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            return filed_day_counts(session, self._bucket_id, start, end)

    def filing_dates_of(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, date]:
        """Return the filing date of each of ``transaction_ids`` the bucket holds, decrypting none."""
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            return filing_dates_of(session, self._bucket_id, tuple(transaction_ids))

    def transaction_count(self, *, operation: PinnedAuthorityOperation) -> int:
        """Return how many transactions this bucket holds, from its per-day counts."""
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            return day_counted_transaction_count(session, self._bucket_id)

    def iter_filed_pages(
        self,
        *,
        page_size: int,
        start: date = date.min,
        end: date = date.max,
        descending: bool = False,
        fully_validated: bool = False,
        operation: PinnedAuthorityOperation,
    ) -> Iterator[tuple[Transaction, ...]]:
        """Yield the rows filed in ``[start, end]`` in filing-date then id order, ``page_size`` at a time.

        The work of an operation that concerns every row: each page is one
        range read of the index and the decryption of its rows, so a consumer
        that keeps nothing between pages never holds the ledger. A row removed
        while the pages are read is left out and one added behind the position
        already read is not seen; a caller that needs one unchanged ledger
        brackets the walk with :meth:`load_revision`. ``fully_validated``
        re-runs every admission check on every row, as the explicit
        re-validation read does.
        """
        self.require_row_layout(operation=operation)
        after: tuple[date, str] | None = None
        while True:
            with self._objects.guarded_session_scope() as session:
                selected, _total = filing_date_page(
                    session, self._bucket_id, start, end, descending=descending, after=after, limit=page_size
                )
            if not selected:
                return
            identities = [identity for identity, _ in selected]
            # A walk decodes each row as the whole-catalogue read does, so a stored
            # row that read refuses is refused here by the same check.
            rows = self._load_walk_page(identities, authenticated=not fully_validated, operation=operation)
            found = {row.transaction_id: row for row in rows}
            page = tuple(found[identity] for identity in identities if identity in found)
            if page:
                yield page
            if len(selected) < page_size:
                return
            last_identity, last_filed = selected[-1]
            after = (last_filed, last_identity)

    def _load_walk_page(
        self, transaction_ids: Sequence[str], *, authenticated: bool, operation: PinnedAuthorityOperation
    ) -> list[Transaction]:
        """Decode the named rows as authenticated stored rows or in full, bypassing rows decoded before."""
        from ..storage.crypto.encrypted_columns import secure_object_key_digest

        keys = {
            transaction_id: transaction_object_key(self._bucket_id, transaction_id)
            for transaction_id in transaction_ids
        }
        by_digest = {secure_object_key_digest(key): transaction_id for transaction_id, key in keys.items()}
        rows: list[Transaction] = []
        for record in self._objects.load_many_current(
            TRANSACTION_CATALOGUE_NAMESPACE.namespace,
            keys.values(),
            expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
            current_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
            refuse_legacy=self._refuse_targeted_implicit_migration,
        ):
            transaction_id = by_digest.get(bytes(record.object_key))
            if transaction_id is None:
                continue
            transaction = self._validated_catalogue_row(
                record.payload, transaction_id, authenticated=authenticated, authority=operation
            )
            self._assert_transaction_row_identity(transaction, expected_transaction_id=transaction_id)
            self._cache_serialized_hash(transaction, sha256_hex(record.payload))
            rows.append(transaction)
        return rows

    def stored_import_keys(
        self,
        transaction_ids: Collection[str],
        fingerprints: Collection[str],
        day_keys: Collection[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> StoredImportKeys:
        """Return the ones among an import batch's keys that a stored movement carries.

        ``transaction_ids`` are the batch's derived ids, read from the id index;
        ``fingerprints`` are re-import fingerprints and ``day_keys`` the day and
        amount keys of :func:`~cadrumo.domain.transactions.import_fingerprints.derive_movement_day_key`.
        Answered by keyed lookup, one read for whether the bucket's rows carry
        the lookups and one for every key asked about per key slice, whatever
        the number of stored rows. A bucket whose rows were written before rows
        carried them is refused until its store is upgraded.
        """
        self._require_lookups_built(import_keys_built_lookup(self._bucket_id), operation=operation)
        by_fingerprint = {import_fingerprint_lookup(self._bucket_id, key): key for key in fingerprints}
        by_day = {movement_day_lookup(self._bucket_id, key): key for key in day_keys}
        found = self._objects.routed_values_many(_NAMESPACE, (*by_fingerprint, *by_day))
        with self._objects.guarded_session_scope() as session:
            held = indexed_among(session, self._bucket_id, tuple(dict.fromkeys(transaction_ids)))
        return StoredImportKeys(
            transaction_ids=frozenset(held),
            fingerprints=frozenset(key for lookup, key in by_fingerprint.items() if found[lookup]),
            day_keys={key: found[lookup][0] for lookup, key in by_day.items() if found[lookup]},
        )

    def _require_lookups_built(self, built: str, *, operation: PinnedAuthorityOperation) -> None:
        """Refuse a bucket holding rows written before rows carried the lookup ``built`` records."""
        self.require_row_layout(operation=operation)
        if not self._objects.routed_values(_NAMESPACE, built):
            with self._objects.guarded_session_scope() as session:
                if bucket_holds_transactions(session, self._bucket_id):
                    raise ProfileStoreNeedsUpgradeError(store="ledger")

    def transaction_ids_superseding_prefix(
        self, prefix: str, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Return, in order, the stored ids that carry a superseded id starting with ``prefix``.

        Answered from the lineage table. A bucket whose rows were written
        before that table existed has them read into it once, here.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            built = lineage_index_built(session, self._bucket_id)
            if not built and bucket_holds_transactions(session, self._bucket_id):
                raise ProfileStoreNeedsUpgradeError(store="ledger")
            return heirs_of_superseded_prefix(session, self._bucket_id, prefix)

    @translating_transaction_storage_failures
    def remove_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Atomically remove one opened row and commit its related objects, touching no other row.

        The opened value is compared with the encrypted row and its revision
        is carried into the deletion, so a row another writer changed or
        removed since it was opened refuses the whole batch as a conflict.
        """
        from ....application.ledger.persistence_ports import LedgerPersistenceConflictError

        self._ensure_row_layout(operation=operation)
        _stored_row, revision = self._opened_stored_row(current, operation=operation)
        transaction_id = current.transaction_id

        def unindex(session: Connection) -> None:
            if delete_index_rows(session, self._bucket_id, [transaction_id]) != 1:
                raise LedgerPersistenceConflictError("transaction membership changed during removal")

        self._apply_keeping_month_totals(
            extra_writes,
            (
                transaction_row_deletion(
                    bucket_id=self._bucket_id, transaction_id=transaction_id, expected_revision_id=revision
                ),
            ),
            removed=(transaction_id,),
            update_routing=unindex,
        )
        _log.debug("removed transaction bucket_id=%s extra_writes=%d", self._bucket_id, len(extra_writes))

    @translating_transaction_storage_failures
    def replace_rows_if_current_with_secure_object_writes(
        self,
        opened: Sequence[Transaction],
        written: Sequence[Transaction],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Atomically make the stored rows of ``opened`` those of ``written``, touching no other row.

        Every opened row must still be the stored row. A written row under an
        opened id replaces it under the revision it was opened at, or only
        holds that revision when it is unchanged; a written row under another
        id is written only while that id is absent; an opened row that is not
        written is deleted under its revision. A concurrent change to any
        opened row, or a row appearing under a new id, refuses the whole unit.
        """
        from ....application.ledger.persistence_ports import LedgerPersistenceConflictError
        from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, SecureObjectRevisionAssertion

        self._ensure_row_layout(operation=operation)
        opened_rows = {row.transaction_id: row for row in opened}
        written_rows = {row.transaction_id: row for row in written}
        if len(opened_rows) != len(opened) or len(written_rows) != len(written):
            raise ValueError("a row may be opened or written once in one unit")
        stored = self._opened_stored_rows(opened_rows, operation=operation)
        writes: list[SecureObjectWrite] = []
        assertions: list[SecureObjectRevisionAssertion] = []
        drops: dict[str, FigureDrop] = {}
        unindexed: list[str] = []
        indexed: list[Transaction] = []
        rewritten: list[Transaction] = []
        for transaction_id, row in written_rows.items():
            before = opened_rows.get(transaction_id)
            if before is None:
                expected_revision = ABSENT_SECURE_OBJECT_REVISION_ID
                indexed.append(row)
            else:
                stored_row, expected_revision = stored[transaction_id]
                if row == before:
                    assertions.append(
                        SecureObjectRevisionAssertion(
                            namespace=_NAMESPACE,
                            object_key=transaction_object_key(self._bucket_id, transaction_id),
                            expected_revision_id=expected_revision,
                        )
                    )
                    continue
                require_transaction_edit_link_identity(before, row)
                held = figures_held_without_business(stored_row, authority=operation)
                if held:
                    drops[transaction_id] = (held, row.modified_at)
                if not index_rows_unchanged(before, row, authority=operation):
                    unindexed.append(transaction_id)
                    indexed.append(row)
            rewritten.append(row)
            writes.append(
                transaction_row_write(
                    bucket_id=self._bucket_id,
                    transaction=row,
                    written_at=row.modified_at,
                    payload=self._serialise_transaction(row, operation=operation, validate=True),
                    expected_revision_id=expected_revision,
                )
            )
        removed = sorted(opened_rows.keys() - written_rows.keys())
        deletions = tuple(
            transaction_row_deletion(
                bucket_id=self._bucket_id, transaction_id=transaction_id, expected_revision_id=stored[transaction_id][1]
            )
            for transaction_id in removed
        )
        unindexed.extend(removed)

        def reindex(session: Connection) -> None:
            if delete_index_rows(session, self._bucket_id, sorted(unindexed)) != len(unindexed):
                raise LedgerPersistenceConflictError("transaction membership changed during edit")
            insert_index_rows(session, self._bucket_id, indexed, authority=operation)

        try:
            self._apply_keeping_month_totals(
                (*writes, *self._with_withheld_figure_trace(extra_writes, drops)),
                deletions,
                written=rewritten,
                removed=removed,
                assertions=tuple(assertions),
                update_routing=reindex if (unindexed or indexed) else None,
            )
        except IntegrityError as exc:
            raise LedgerPersistenceConflictError("transaction membership changed during edit") from exc
        _log.info(
            "wrote opened transaction rows bucket_id=%s opened=%d written=%d removed=%d held=%d extra_writes=%d",
            self._bucket_id,
            len(opened_rows),
            len(writes),
            len(removed),
            len(assertions),
            len(extra_writes),
        )

    def _opened_stored_rows(
        self,
        opened: Mapping[str, Transaction],
        *,
        operation: PinnedAuthorityOperation,
    ) -> dict[str, tuple[Transaction, str]]:
        """Return, by id, the stored row and revision of each opened row, refusing any changed or absent."""
        from ....application.ledger.persistence_ports import LedgerPersistenceConflictError
        from ..storage.envelope.contract import Envelope

        stored: dict[str, tuple[Transaction, str]] = {}
        transaction_ids = sorted(opened)
        for start in range(0, len(transaction_ids), OBJECT_KEY_SELECT_CHUNK):
            for record in self._objects.load_many_current(
                TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                tuple(
                    transaction_object_key(self._bucket_id, transaction_id)
                    for transaction_id in transaction_ids[start : start + OBJECT_KEY_SELECT_CHUNK]
                ),
                expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
                current_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
                refuse_legacy=self._refuse_targeted_implicit_migration,
            ):
                stored_row = validate_stored_transaction_json(
                    Envelope[Transaction],
                    record.payload,
                    authority=operation,
                ).payload
                stored[stored_row.transaction_id] = (stored_row, str(record.revision_id))
        for transaction_id, row in opened.items():
            held = stored.get(transaction_id)
            if held is None:
                raise LedgerPersistenceConflictError("opened transaction no longer exists")
            if withhold_figures_without_business(held[0], authority=operation) != row:
                raise LedgerPersistenceConflictError("transaction changed since it was opened")
        return stored

    def _opened_stored_row(
        self,
        current: Transaction,
        *,
        operation: PinnedAuthorityOperation,
    ) -> tuple[Transaction, str]:
        """Return the stored row ``current`` was opened from and its revision, refusing a changed or absent row."""
        from ....application.ledger.persistence_ports import LedgerPersistenceConflictError
        from ..storage.envelope.contract import Envelope

        records = tuple(
            self._objects.load_many_current(
                TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                (transaction_object_key(self._bucket_id, current.transaction_id),),
                expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
                current_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
                refuse_legacy=self._refuse_targeted_implicit_migration,
            )
        )
        if len(records) != 1:
            raise LedgerPersistenceConflictError("opened transaction no longer exists")
        stored_row = validate_stored_transaction_json(
            Envelope[Transaction],
            records[0].payload,
            authority=operation,
        ).payload
        stored = withhold_figures_without_business(stored_row, authority=operation)
        if stored != current:
            raise LedgerPersistenceConflictError("transaction changed since it was opened")
        return stored_row, str(records[0].revision_id)

    def prepare_invoice_correction(
        self,
        current: Transaction,
        *,
        corrected_invoice_id: str,
        occurred_at: datetime,
        operation: PinnedAuthorityOperation,
    ) -> SecureObjectWrite:
        """Prepare an exact movement pointer change without touching membership or date routing."""
        stored, revision = self._opened_stored_row(current, operation=operation)
        corrected = stored.model_copy(update={"invoice_id": corrected_invoice_id, "modified_at": occurred_at})
        return transaction_row_write(
            bucket_id=self._bucket_id,
            transaction=corrected,
            written_at=occurred_at,
            payload=self._serialise_transaction(corrected, operation=operation, validate=True),
            expected_revision_id=revision,
        )

    @translating_transaction_storage_failures
    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the persisted catalogue filtered to ``[start, end]`` inclusive.

        Selects the transaction ids whose filing date (``value_date`` or
        ``booked_date``) falls in the window from the bucket's index rows, then
        decrypts only those rows -- never every row in the bucket.

        Args:
            start: Inclusive lower bound of the filing-date window.
            end: Inclusive upper bound of the filing-date window.
            operation: The pinned authority the rows are decoded under.

        Returns:
            The :class:`TransactionCatalogue` containing only transactions
            whose filing date falls within ``[start, end]``.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            candidate_ids = indexed_ids_in_filing_window(session, self._bucket_id, start, end)
        transactions = self._load_transactions_by_ids(
            candidate_ids, read_context="date-range read", operation=operation
        )
        _log.debug(
            "loaded transaction catalogue via date index bucket_id=%s window=%s..%s entries=%d",
            self._bucket_id,
            start.isoformat(),
            end.isoformat(),
            len(transactions),
        )
        return catalogue_from_loaded_transactions(transactions)

    @translating_transaction_storage_failures
    def load_date_page(
        self,
        start: date,
        end: date,
        *,
        descending: bool,
        after: tuple[date, str] | None,
        limit: int,
        operation: PinnedAuthorityOperation,
    ) -> tuple[tuple[Transaction, ...], int] | None:
        """Read up to ``limit`` rows of a filing-date window after ``after``, and the window's row count.

        The index names the page and only its rows are decrypted. ``None``
        when a row read differs from what the index holds for it, so the
        caller reads the catalogue instead of serving a page the index
        misplaced.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            selected, total = filing_date_page(
                session, self._bucket_id, start, end, descending=descending, after=after, limit=limit
            )
        found = {
            row.transaction_id: row
            for row in self._load_transactions_by_ids(
                (identity for identity, _ in selected), read_context="ledger page", operation=operation
            )
        }
        if any(
            identity not in found or transaction_filing_date(found[identity]) != filing_date
            for identity, filing_date in selected
        ):
            return None
        return tuple(found[identity] for identity, _ in selected), total

    @translating_transaction_storage_failures
    def load_facet_page(
        self,
        start: date,
        end: date,
        *,
        facets: Sequence[tuple[TransactionFacet, str | None]],
        descending: bool,
        after: tuple[date, str] | None,
        limit: int,
        among: frozenset[str] | None = None,
        operation: PinnedAuthorityOperation,
    ) -> tuple[tuple[Transaction, ...], int] | None:
        """Read up to ``limit`` rows of a filing-date window that carry every one of ``facets``, and their count.

        The keyed facet rows name the page and only its rows are decrypted.
        With ``among``, only the transactions it names are kept, found in the
        identity index, and ``facets`` may be empty. ``None`` when a row read
        no longer carries what the index rows hold for it, so the caller reads
        the catalogue instead of serving a page the index misplaced.

        Raises:
            ProfileStoreNeedsUpgradeError: The bucket's rows have not been read into the facet rows.
            ValueError: Neither a facet nor ``among`` narrows the page.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            if (
                facets
                and not facet_index_built(session, self._bucket_id)
                and bucket_holds_transactions(session, self._bucket_id)
            ):
                raise ProfileStoreNeedsUpgradeError(store="ledger")
            if among is None:
                selected, total = facet_date_page(
                    session, self._bucket_id, start, end, facets=facets, descending=descending, after=after, limit=limit
                )
            else:
                selected, total = identified_date_page(
                    session,
                    self._bucket_id,
                    start,
                    end,
                    transaction_ids=among,
                    facets=facets,
                    descending=descending,
                    after=after,
                    limit=limit,
                )
        found = {
            row.transaction_id: row
            for row in self._load_transactions_by_ids(
                (identity for identity, _ in selected), read_context="ledger page", operation=operation
            )
        }
        for identity, filing_date in selected:
            row = found.get(identity)
            if row is None or transaction_filing_date(row) != filing_date:
                return None
            held = transaction_facets(row)
            if any(held[facet] != value for facet, value in facets):
                return None
        return tuple(found[identity] for identity, _ in selected), total

    @translating_transaction_storage_failures
    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return only the securely addressed transaction rows.

        This is the targeted counterpart to :meth:`load`: callers that already
        possess authoritative contributor ids need not decrypt and validate an
        unrelated full bucket merely to fingerprint those contributors. The
        same row-schema and addressed-identity checks run in
        :meth:`_load_transactions_by_ids`; nonexistent ids are omitted exactly
        as they would be from a full-catalogue lookup.
        """
        selected_ids = tuple(sorted(set(transaction_ids)))
        transactions = self._load_transactions_by_ids(
            selected_ids, read_context="targeted id read", operation=operation
        )
        _log.debug(
            "loaded transaction catalogue via targeted ids bucket_id=%s entries=%d",
            self._bucket_id,
            len(transactions),
        )
        return catalogue_from_loaded_transactions(transactions)

    @translating_transaction_storage_failures
    def load_fully_validated_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the named rows with every admission check re-run on each, as the fully validated walk does.

        The explicit check of a period re-validates only that period's rows, so
        it decodes them exactly as :meth:`iter_filed_pages` does with
        ``fully_validated`` and refuses a stored row the ordinary read accepts
        by the same error. Rows decoded before are bypassed; an id the bucket
        does not hold is omitted.
        """
        self.require_row_layout(operation=operation)
        selected_ids = tuple(sorted(set(transaction_ids)))
        if not selected_ids:
            return TransactionCatalogue()
        return catalogue_from_loaded_transactions(
            self._load_walk_page(selected_ids, authenticated=False, operation=operation)
        )

    def _partition_from_complete_index(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Partition through the bucket's index rows and a targeted decrypt.

        The index rows are the bucket's membership, so the partition query only
        needs to materialise the candidate rows that overlap this window and a
        compact aggregate for the out-of-window remainder. Constructing a
        Python date projection for every row on every cumulative M130 quarter
        was an avoidable O(n) CPU cost even though only the in-window ids need
        decryption and large remainders are represented by a summary.
        """
        outside_condition = (ledger_transaction_index_table.c.eligible_from > end) | (
            ledger_transaction_index_table.c.eligible_to < start
        )
        with self._objects.guarded_session_scope() as session:
            in_window_ids = self._in_window_ids(session, start, end)
            out_of_window_summary = self._out_of_window_summary(session, start, end)
            out_count = 0 if out_of_window_summary is None else out_of_window_summary.count
            out_of_window_rows: tuple[tuple[str, date], ...] = ()
            if out_count <= OUT_OF_WINDOW_ROW_PROJECTION_LIMIT:
                projected_rows: list[tuple[str, date]] = []
                for transaction_id, filing_date in session.execute(
                    select(
                        ledger_transaction_index_table.c.transaction_id,
                        ledger_transaction_index_table.c.filing_date,
                    ).where(
                        ledger_transaction_index_table.c.bucket_id == self._bucket_id,
                        outside_condition,
                    ),
                ).all():
                    if not isinstance(filing_date, date):
                        raise InternalInvariantError("transaction date index filing_date is not a date")
                    projected_rows.append((str(transaction_id), filing_date))
                out_of_window_rows = tuple(projected_rows)

        transactions = self._load_transactions_by_ids(in_window_ids, read_context="partition read", operation=operation)
        out_of_window_index_entries = project_out_of_window_index_entries(out_of_window_rows)
        _log.debug(
            "partitioned transaction catalogue via date index bucket_id=%s window=%s..%s in_window=%d out_of_window=%d",
            self._bucket_id,
            start.isoformat(),
            end.isoformat(),
            len(transactions),
            int(out_count),
        )
        return LedgerDatePartition(
            in_window=catalogue_from_loaded_transactions(transactions),
            out_of_window=out_of_window_index_entries,
            out_of_window_summary=out_of_window_summary,
            index_complete=True,
        )

    @translating_transaction_storage_failures
    def state_tally(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> TransactionStateTally | None:
        """Count the stored rows by their plain states, filed in ``[start, end]`` when given, decrypting none.

        Each key is a row's lifecycle, review status, classification and
        direction tokens. A store whose plain tally does not hold every stored
        row is refused as needing its upgrade: counting decoded rows instead
        would cost a read of the whole ledger.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            if not self._tally_is_whole(session):
                raise ProfileStoreNeedsUpgradeError(store="ledger")
            return tally_counts(session, self._bucket_id, start, end)

    @translating_transaction_storage_failures
    def tallied_filing_years(
        self, lifecycle_state: TransactionLifecycleState, *, operation: PinnedAuthorityOperation
    ) -> tuple[int, ...] | None:
        """Return the filing years of the stored rows in ``lifecycle_state``, ascending, decrypting none.

        A store whose plain tally does not hold every stored row is refused,
        as :meth:`state_tally` refuses it.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            if not self._tally_is_whole(session):
                raise ProfileStoreNeedsUpgradeError(store="ledger")
            return tallied_filing_years(session, self._bucket_id, lifecycle_state=lifecycle_state.value)

    def _tally_is_whole(self, session: Connection) -> bool:
        """Whether the plain tally holds one row for every stored row of this bucket."""
        if not bucket_holds_transactions(session, self._bucket_id):
            return True
        if not tally_index_built(session, self._bucket_id):
            return False
        return tallied_row_count(session, self._bucket_id) == indexed_transaction_count(session, self._bucket_id)

    @translating_transaction_storage_failures
    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Split this bucket's catalogue into an in-window half and an out-of-window remainder.

        Only the in-window transactions are decrypted; out-of-window ids are
        reported as plaintext
        :class:`~domain.transactions.date_partition.OutOfWindowTransactionIndexEntry` rows (id +
        filing date only, never decrypted) or as a compact summary.

        Membership in the in-window half is decided by OVERLAP against each
        row's :func:`~domain.transactions.dates.transaction_eligible_date_span`, not
        by its filing date. A consuming aggregator applies its own tax-timing
        gate to the decrypted rows, so this half is a candidate superset: a row
        booked in one quarter that carries an IVA criterio-de-caja devengo or
        collection date in another is decrypted and offered to the aggregator
        rather than reported out-of-window undecrypted, which would drop its
        observation with no diagnostic. Both halves stay disjoint and total.

        Args:
            start: Inclusive lower bound of the observation-date window.
            end: Inclusive upper bound of the observation-date window.
            operation: The pinned authority the in-window rows are decoded under.

        Returns:
            The :class:`~domain.transactions.date_partition.LedgerDatePartition` for ``[start, end]``.
        """
        self.require_row_layout(operation=operation)
        return self._partition_from_complete_index(start, end, operation=operation)

    @translating_transaction_storage_failures
    def transaction_ids_in_window(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Return, in order, the ids :meth:`partition_by_date_range` puts in the window, decrypting none.

        The selection is the partition's own: the rows whose eligible date span
        overlaps ``[start, end]``, a superset of the rows filed in it. A reader
        that decodes the rows itself, such as the explicit re-validation of a
        period, then decrypts each of them once.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            return tuple(sorted(self._in_window_ids(session, start, end)))

    @translating_transaction_storage_failures
    def out_of_window_summary(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> OutOfWindowTransactionSummary | None:
        """Return the summary :meth:`partition_by_date_range` gives of the rows outside the window, decrypting none."""
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            return self._out_of_window_summary(session, start, end)

    def _out_of_window_summary(
        self, session: Connection, start: date, end: date
    ) -> OutOfWindowTransactionSummary | None:
        """Count, from the plain index, the rows whose eligible date span lies outside ``[start, end]``."""
        out_count, min_filing_date, max_filing_date = session.execute(
            select(
                func.count(ledger_transaction_index_table.c.id),
                func.min(ledger_transaction_index_table.c.filing_date),
                func.max(ledger_transaction_index_table.c.filing_date),
            ).where(
                ledger_transaction_index_table.c.bucket_id == self._bucket_id,
                (ledger_transaction_index_table.c.eligible_from > end)
                | (ledger_transaction_index_table.c.eligible_to < start),
            ),
        ).one()
        if not out_count:
            return None
        return OutOfWindowTransactionSummary(
            count=int(out_count), min_filing_date=min_filing_date, max_filing_date=max_filing_date
        )

    def kept_month_results(self) -> LedgerMonthResultStore:
        """Return where this bucket's kept month results live, over the store its rows are read from.

        Keeping one changes no record, so an operation that reads through this
        repository does not account for it among its writes.
        """
        from .ledger_month_results import LedgerMonthResultStore

        return LedgerMonthResultStore(self._objects.for_derived_content(), self._bucket_id)

    def _in_window_ids(self, session: Connection, start: date, end: date) -> set[str]:
        """Select from the plain index the ids of the rows whose eligible date span overlaps ``[start, end]``."""
        return {
            str(transaction_id)
            for transaction_id in session.execute(
                select(ledger_transaction_index_table.c.transaction_id).where(
                    ledger_transaction_index_table.c.bucket_id == self._bucket_id,
                    ledger_transaction_index_table.c.eligible_from <= end,
                    ledger_transaction_index_table.c.eligible_to >= start,
                ),
            ).scalars()
        }

    @translating_transaction_storage_failures
    def load_window_mentioning(
        self, start: date, end: date, text: str, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the window's rows that could hold ``text``, validating only those.

        The window is :meth:`partition_by_date_range`'s in-window half. Every
        row is decrypted and authenticated as there; a row whose stored JSON
        holds no string that could contain ``text`` once case-folded is left
        unvalidated and out of the result. The result is a superset of the
        window's rows whose description, counterparty or category contains
        ``text``, which the caller's text filter still narrows.
        """
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            in_window_ids = self._in_window_ids(session, start, end)
        needle = text.casefold()
        transactions = self._load_transactions_by_ids(
            in_window_ids,
            read_context="text window read",
            operation=operation,
            admits=lambda payload: stored_row_may_mention(payload, needle),
        )
        return catalogue_from_loaded_transactions(transactions)

    def _load_transactions_by_ids(
        self,
        transaction_ids: Iterable[str],
        *,
        read_context: str,
        operation: PinnedAuthorityOperation,
        admits: Callable[[bytes], bool] | None = None,
    ) -> list[Transaction]:
        """Load selected transaction rows through one targeted secure-object batch.

        ``admits`` sees each decrypted row before validation; a row it refuses
        is neither validated nor returned. A row answered from the revision
        cache is already validated and is returned without it.
        """
        from ..storage.crypto.encrypted_columns import HashedLookup

        selected_ids = tuple(sorted(transaction_ids))
        if not selected_ids:
            return []
        object_key_by_id = {
            transaction_id: transaction_object_key(self._bucket_id, transaction_id) for transaction_id in selected_ids
        }
        transactions_by_id, missing_ids = self._cached_targeted_transactions(selected_ids, object_key_by_id)
        cache = self._transaction_revision_cache
        # One session check and sub-key for the batch, as the store's own batch read resolves them.
        digests = HashedLookup.compute_many(object_key_by_id[transaction_id] for transaction_id in missing_ids)
        transaction_id_by_digest = {
            digests[object_key_by_id[transaction_id]]: transaction_id for transaction_id in missing_ids
        }
        records = self._objects.load_many_current(
            TRANSACTION_CATALOGUE_NAMESPACE.namespace,
            (object_key_by_id[transaction_id] for transaction_id in missing_ids),
            expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
            current_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
            refuse_legacy=self._refuse_targeted_implicit_migration,
        )
        for record in records:
            transaction_id = transaction_id_by_digest.get(bytes(record.object_key))
            if transaction_id is None or (admits is not None and not admits(record.payload)):
                continue
            envelope = self._decode_targeted_row(record.payload, read_context=read_context, operation=operation)
            transaction = withhold_figures_without_business(envelope.payload, authority=operation)
            self._assert_transaction_row_identity(transaction, expected_transaction_id=transaction_id)
            # As for a catalogue read: an untouched row saved back is recognised
            # as the stored row, so withholding a figure never rewrites it.
            self._cache_serialized_hash(transaction, sha256_hex(record.payload))
            transactions_by_id[transaction_id] = transaction
            cache[transaction_id] = (str(record.revision_id), transaction)
        return [
            transactions_by_id[transaction_id]
            for transaction_id in selected_ids
            if transaction_id in transactions_by_id
        ]

    def _decode_targeted_row(
        self,
        payload: bytes,
        *,
        read_context: str,
        operation: PinnedAuthorityOperation,
    ) -> Envelope[Transaction]:
        from ..storage.envelope.contract import Envelope
        from ..storage.schema_lineage import inner_envelope_version_is_current

        try:
            # Validate in full when the authenticated inner envelope names another schema version.
            envelope = validate_authenticated_stored_transaction_json(
                Envelope[Transaction],
                payload,
                authority=operation,
            )
            if not inner_envelope_version_is_current(
                envelope.schema_version, TRANSACTION_CATALOGUE_NAMESPACE.schema_version
            ):
                envelope = validate_stored_transaction_json(
                    Envelope[Transaction],
                    payload,
                    authority=operation,
                )
        except (
            ValidationError,
            TransactionValidationError,
            RegistryValidationError,
            CoreValidationError,
        ) as exc:
            _log.error(
                "transaction row schema drift bucket_id=%s (%s)",
                self._bucket_id,
                read_context,
                exc_info=True,
            )
            raise StoredTransactionDriftError(self._bucket_id, _wrap_drift_validation_error(exc)) from exc
        return envelope

    def _cached_targeted_transactions(
        self,
        selected_ids: tuple[str, ...],
        object_key_by_id: Mapping[str, str],
    ) -> tuple[dict[str, Transaction], list[str]]:
        """Admit decoded rows only while their addressed secure revision matches."""
        transactions_by_id: dict[str, Transaction] = {}
        cache = self._transaction_revision_cache
        current_revisions: Mapping[str, str | None] = dict[str, str | None]()
        if cache:
            current_revisions = self._objects.peek_many_revision_ids(
                TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                object_key_by_id.values(),
            )
            missing_ids: list[str] = []
            for transaction_id, object_key in object_key_by_id.items():
                revision = current_revisions.get(object_key)
                cached = cache.get(transaction_id)
                if revision is not None and cached is not None and cached[0] == revision:
                    transactions_by_id[transaction_id] = cached[1]
                    continue
                cache.pop(transaction_id, None)
                if object_key in current_revisions:
                    missing_ids.append(transaction_id)
        else:
            # Preserve the cold-read contract: schema cutover, outer integrity,
            # decryption, and payload validation share one addressed snapshot.
            # Revision probes exist only to validate already-decoded rows.
            missing_ids = list(selected_ids)

        return transactions_by_id, missing_ids

    @staticmethod
    def _refuse_targeted_implicit_migration(_object_keys: tuple[str, ...]) -> None:
        """Keep exact-ID reads behind the explicit whole-authority cutover."""
        raise LedgerStorageError("transaction catalogue requires explicit IVA authority migration before read")

    def _assert_transaction_row_identity(
        self,
        transaction: Transaction,
        *,
        expected_transaction_id: str,
    ) -> None:
        """Refuse a decrypted transaction whose identity differs from its addressed row.

        The index rows select encrypted rows by
        ``transaction:{bucket_id}:{transaction_id}``.  A valid transaction
        payload re-filed under another transaction's key passes schema
        validation but must never be projected as the indexed transaction.
        """
        if transaction.transaction_id == expected_transaction_id:
            return
        raise SecureObjectRowIdentityError(
            TRANSACTION_CATALOGUE_NAMESPACE.namespace,
            expected_identifier=transaction_object_key(self._bucket_id, expected_transaction_id),
        )

    def _reconcile(
        self,
        catalogue: TransactionCatalogue,
        *,
        operation: PinnedAuthorityOperation,
    ) -> tuple[
        tuple[SecureObjectWrite, ...],
        tuple[SecureObjectDeletion, ...],
        dict[str, FigureDrop],
        Callable[[Connection], None] | None,
        tuple[Transaction, ...],
        frozenset[str],
    ]:
        """Diff ``catalogue`` against this bucket's stored rows.

        Returns ``(changed writes, deletions, figure drops, index update, rows
        written, ids removed)``. Changed-row
        detection is a decryption-free
        :meth:`~adapters.persistence.storage.sql.secure_object_writes.SecureObjectWriteOperations.namespace_payload_hashes`
        lookup keyed by the bucket-qualified HMAC digest (so it is correct even
        when several buckets share one store): an incoming transaction whose
        freshly-serialised payload hash matches the stored one is left
        untouched. Deletions are bounded to *this* bucket by its index rows, so
        a reconciliation can never touch another bucket's rows. The index
        update rewrites the index rows of exactly the written and removed
        transactions inside the batch's transaction.

        An incoming transaction that IS (object identity) an instance this
        same repository loaded reuses the memoized
        ``_serialized_hash_cache`` entry instead of re-serializing and
        re-hashing the row. The store-side
        comparison (``stored_hashes``) is always fresh; only the
        fresh-serialization side of the diff is skipped for a cache hit.

        A changed row whose stored form holds business figures its
        classification refuses is judged against that stored row, whichever
        repository instance read it: when the incoming row is the stored row as
        a reader sees it, the stored bytes are kept; otherwise the write drops
        those figures, and the drop is returned so the batch records it.
        """
        current_ids = self._load_index_ids(operation=operation)
        removed_ids = current_ids - set(catalogue.transactions)
        writes, drops, written = self._changed_row_writes(catalogue, current_ids, operation=operation)
        deletions = tuple(
            transaction_row_deletion(bucket_id=self._bucket_id, transaction_id=transaction_id)
            for transaction_id in sorted(removed_ids)
        )
        if not (written or removed_ids):
            return tuple(writes), deletions, drops, None, (), frozenset()

        def update_index(session: Connection) -> None:
            self._mark_lineage_of_first_rows(session)
            replace_index_rows(
                session, self._bucket_id, removed_ids=removed_ids, transactions=written, authority=operation
            )

        return tuple(writes), deletions, drops, update_index, tuple(written), frozenset(removed_ids)

    def _changed_rows(
        self,
        catalogue: TransactionCatalogue,
        current_ids: set[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> list[tuple[str, Transaction, bytes, bool]]:
        """Return each row new to the bucket or whose serialised payload differs, and whether it is stored."""
        from ..storage.crypto.encrypted_columns import secure_object_key_digest

        digests = {
            transaction_id: secure_object_key_digest(transaction_object_key(self._bucket_id, transaction_id))
            for transaction_id in catalogue.transactions
        }
        stored_hashes = self._objects.namespace_payload_hashes(
            TRANSACTION_CATALOGUE_NAMESPACE.namespace, digests=tuple(digests.values())
        )
        changed: list[tuple[str, Transaction, bytes, bool]] = []
        for transaction_id, transaction in catalogue.transactions.items():
            digest = digests[transaction_id]
            member = transaction_id in current_ids
            cached_hash = self._serialized_hash_cache.get(id(transaction))
            if member and cached_hash is not None and stored_hashes.get(digest) == cached_hash:
                continue
            # Compared only: an unchanged stored row is never revalidated here.
            payload = self._serialise_transaction(transaction, operation=operation, validate=False)
            if member and cached_hash is None and stored_hashes.get(digest) == sha256_hex(payload):
                continue
            changed.append((transaction_id, transaction, payload, digest in stored_hashes))
        return changed

    def _changed_row_writes(
        self,
        catalogue: TransactionCatalogue,
        current_ids: set[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> tuple[list[SecureObjectWrite], dict[str, FigureDrop], list[Transaction]]:
        """Return the row writes of the changed rows, the figures they stop storing, and the rows written."""
        changed = self._changed_rows(catalogue, current_ids, operation=operation)
        holding = stored_rows_holding_figures(
            self._objects,
            bucket_id=self._bucket_id,
            transaction_ids=(
                transaction_id for transaction_id, _transaction, _payload, is_stored in changed if is_stored
            ),
            refuse_legacy=self._refuse_targeted_implicit_migration,
            authority=operation,
        )
        writes: list[SecureObjectWrite] = []
        drops: dict[str, FigureDrop] = {}
        written: list[Transaction] = []
        for transaction_id, transaction, _compared, _is_stored in changed:
            stored_row = holding.get(transaction_id)
            if stored_row is not None:
                if (
                    transaction_id in current_ids
                    and withhold_figures_without_business(stored_row, authority=operation) == transaction
                ):
                    # The row as any reader sees it: saving it back keeps the stored bytes.
                    continue
                drops[transaction_id] = (
                    figures_held_without_business(stored_row, authority=operation),
                    transaction.modified_at,
                )
            writes.append(
                transaction_row_write(
                    bucket_id=self._bucket_id,
                    transaction=transaction,
                    written_at=transaction.modified_at,
                    payload=self._serialise_transaction(transaction, operation=operation, validate=True),
                ),
            )
            written.append(transaction)
        return writes, drops, written

    def _with_withheld_figure_trace(
        self,
        extra_writes: tuple[SecureObjectWrite, ...],
        drops: Mapping[str, FigureDrop],
    ) -> tuple[SecureObjectWrite, ...]:
        """Return ``extra_writes`` with this bucket's event history recording every figure the batch drops."""
        return with_withheld_figure_trace(
            self._objects, bucket_id=self._bucket_id, extra_writes=extra_writes, drops=drops
        )

    def _cache_serialized_hash(self, transaction: Transaction, payload_hash: str) -> None:
        """Memoize ``payload_hash`` against ``transaction``'s identity.

        Keyed by ``id(transaction)`` rather than the object itself (see the
        class docstring for why a plain hash-keyed cache is unsafe here). A
        :class:`~weakref.finalize` callback evicts the entry the instant this
        exact ``transaction`` instance is garbage-collected, so a later,
        unrelated object cannot inherit a stale cache hit at a recycled
        address.
        """
        key = id(transaction)
        cache = self._serialized_hash_cache
        weakref.finalize(transaction, cache.pop, key, None)
        cache[key] = payload_hash

    def _load_index_ids(self, *, operation: PinnedAuthorityOperation) -> set[str]:
        """Return the transaction ids this bucket holds."""
        self.require_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            return indexed_transaction_ids(session, self._bucket_id)

    def _ensure_row_layout(self, *, operation: PinnedAuthorityOperation) -> None:
        """Give a bucket whose stored rows have no index entries its index, once.

        A bucket that already has index rows needs nothing, which one index
        probe settles. An unindexed bucket is either empty, or holds a
        membership list written before the index was the membership, or holds
        rows that arrived without their index (a store restored or mirrored as
        encrypted objects only).
        """
        if self._row_layout_ready:
            return
        with self._objects.guarded_session_scope() as session:
            indexed = bucket_holds_transactions(session, self._bucket_id)
            stored = (
                not indexed
                and session.execute(
                    select(secure_objects_table.c.id).where(secure_objects_table.c.namespace == _NAMESPACE).limit(1)
                ).first()
                is not None
            )
        if stored:
            if self._objects.exists(_NAMESPACE, transaction_index_object_key(self._bucket_id)):
                self._adopt_membership_list(operation=operation)
            else:
                self._index_unlisted_rows(operation=operation)
        self._seen_unindexed = not indexed
        self._row_layout_ready = True

    def _month_writes(self, written: Sequence[Transaction], removed: Iterable[str] = ()) -> MonthDelta | None:
        """Return the month-object writes that keep the encrypted month totals in step with a batch.

        A bucket whose month objects do not hold every stored row gets none:
        its readers decrypt the rows until an upgrade rebuilds the objects. A
        bucket without rows starts them, so a new ledger never needs that.
        ``None`` when the months the batch touches cannot be told, which a
        change record then names as every period.
        """
        removed_ids = tuple(removed)
        if not written and not removed_ids:
            return MonthDelta((), frozenset(), linked=False)
        written_at = now()
        if self._month_totals.is_held():
            with self._objects.guarded_session_scope() as session:
                filed = filing_dates_of(
                    session, self._bucket_id, [*(row.transaction_id for row in written), *removed_ids]
                )
            return self._month_totals.writes_for(
                filed_months={transaction_id: month_of(day) for transaction_id, day in filed.items()},
                written=written,
                removed=removed_ids,
                written_at=written_at,
            )
        with self._objects.guarded_session_scope() as session:
            empty = not bucket_holds_transactions(session, self._bucket_id)
        if not empty:
            return None
        return MonthDelta(
            self._month_totals.rebuild_writes(written, written_at=written_at),
            frozenset(month_of(transaction_filing_date(row)) for row in written),
            linked=any(row.invoice_id is not None for row in written),
        )

    def _apply_keeping_month_totals(
        self,
        writes: Sequence[SecureObjectWrite],
        deletions: Sequence[SecureObjectDeletion] = (),
        *,
        written: Sequence[Transaction] = (),
        removed: Iterable[str] = (),
        update_routing: Callable[[Connection], None] | None = None,
        **batch: Any,
    ) -> None:
        """Commit ``writes`` with the month-object writes that keep the totals in step, in one batch.

        Writers of different rows filed in one month all rewrite that month's
        object, so one of two concurrent writers finds it moved. Only the month
        writes are then derived again and the batch retried; the rows keep the
        revisions they were read at, so a row another writer changed still
        refuses the batch.
        """
        from ..storage.errors import SecureObjectRevisionConflictError

        removed_ids = tuple(removed)
        touched_ids = (*(row.transaction_id for row in written), *removed_ids)
        steps = int(any(write.namespace == _NAMESPACE for write in writes)) + int(
            any(deletion.namespace == _NAMESPACE for deletion in deletions)
        )
        routing = update_routing
        for attempt in range(_MONTH_TOTALS_ATTEMPTS):
            delta = self._month_writes(written, removed_ids)
            months = () if delta is None else delta.writes

            def record(session: Connection, delta: MonthDelta | None = delta) -> None:
                if routing is not None:
                    routing(session)
                if steps:
                    record_ledger_change(session, self._bucket_id, delta, touched_ids, steps=steps)

            try:
                self._objects.apply_batch(
                    (*writes, *months),
                    tuple(deletions),
                    update_routing=record if routing is not None or steps else None,
                    **batch,
                )
            except SecureObjectRevisionConflictError:
                if attempt + 1 == _MONTH_TOTALS_ATTEMPTS or not self._months_moved(months):
                    raise
                continue
            return

    def _months_moved(self, months: Sequence[SecureObjectWrite]) -> bool:
        """Whether a month object these writes expected has since been written by someone else."""
        from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID

        expected = {write.object_key: write.expected_revision_id for write in months}
        if not expected:
            return False
        current = self._objects.peek_many_revision_ids(LEDGER_MONTH_TOTALS_NAMESPACE.namespace, tuple(expected))
        return any(
            current.get(object_key, ABSENT_SECURE_OBJECT_REVISION_ID) != revision
            for object_key, revision in expected.items()
            if revision is not None
        )

    def _hold_months(self, transactions: Sequence[Transaction], rows_revision: str) -> None:
        """Write month objects holding ``transactions``, unless a row was written since they were read.

        A row written meanwhile would be missing from the totals, or held with
        its old amount; the upgrade then leaves the months unheld, so readers
        keep decoding rows until the next upgrade.
        """
        from ....core.secure_object_write import SecureObjectRevisionAssertion
        from ..storage.errors import SecureObjectRevisionConflictError

        try:
            self._objects.apply_batch(
                self._month_totals.rebuild_writes(transactions, written_at=now()),
                assertions=(
                    SecureObjectRevisionAssertion(
                        namespace=_NAMESPACE,
                        object_key="transaction-catalogue",
                        expected_revision_id=rows_revision,
                        whole_namespace=True,
                    ),
                ),
            )
        except SecureObjectRevisionConflictError:
            _log.info(
                "ledger month totals left unheld: a row was written while they were rebuilt bucket_id=%s",
                self._bucket_id,
            )

    @translating_transaction_storage_failures
    def month_totals(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> MonthTotals | None:
        """Return the money totals and fingerprints of the rows filed in ``[start, end]``, decrypting no row.

        Both bounds must fall on month edges, or both be ``None`` for the whole
        ledger. A store whose month objects do not hold exactly the rows the
        index files in those months is refused as needing its upgrade, which
        rebuilds them when the profile is next opened.
        """
        self.require_row_layout(operation=operation)
        if not self._month_totals.is_held():
            raise ProfileStoreNeedsUpgradeError(store="ledger")
        with self._objects.guarded_session_scope() as session:
            days = filed_day_counts(session, self._bucket_id, start, end)
        filed: dict[str, int] = {}
        for day, count in days.items():
            filed[month_of(day)] = filed.get(month_of(day), 0) + count
        totals, held = self._month_totals.totals(filed)
        if any(held[month] != count for month, count in filed.items()):
            raise ProfileStoreNeedsUpgradeError(store="ledger")
        return totals

    def _mark_lineage_of_first_rows(self, session: Connection) -> None:
        """Before the first rows of a bucket seen without any are indexed, record that its lookups are whole."""
        if self._seen_unindexed:
            if not bucket_holds_transactions(session, self._bucket_id):
                self._mark_row_lookups_built(session)
            mark_lineage_built_while_unindexed(session, self._bucket_id)
            mark_facets_built_while_unindexed(session, self._bucket_id)
            mark_tally_built_while_unindexed(session, self._bucket_id)
            mark_dated_facts_built_while_unindexed(session, self._bucket_id)
            self._seen_unindexed = False

    def _mark_row_lookups_built(self, session: Connection) -> None:
        """Record that every stored row of this bucket carries each of its keyed lookups."""
        from ....core.secure_object_write import SecureObjectRoute
        from ..storage.crypto.encrypted_columns import secure_object_key_digest
        from ..storage.sql.secure_object_writes import replace_object_routes

        for built in (
            invoice_citations_built_lookup(self._bucket_id),
            evidence_references_built_lookup(self._bucket_id),
            import_keys_built_lookup(self._bucket_id),
            movement_amounts_built_lookup(self._bucket_id),
            ledger_links_built_lookup(self._bucket_id),
        ):
            replace_object_routes(
                session,
                namespace=_NAMESPACE,
                object_key_digest=secure_object_key_digest(built),
                routes=(SecureObjectRoute(lookup_key=built, value="built"),),
            )

    def adopt_stored_layout(self, *, operation: PinnedAuthorityOperation) -> None:
        """Bring this bucket's stored rows to the current layout: index, lineage, facets, dated facts and keyed lookups.

        Each part is one transaction that commits only when it reproduces the
        stored rows, and each records that it is done, so a store already
        adopted costs a probe per part and a run cut short is resumed by the
        next one.
        """
        self._ensure_row_layout(operation=operation)
        with self._objects.guarded_session_scope() as session:
            lineage_built = lineage_index_built(session, self._bucket_id)
            facets_built = facet_index_built(session, self._bucket_id)
            tally_built = tally_index_built(session, self._bucket_id)
            dated_built = dated_fact_index_built(session, self._bucket_id)
        months_held = self._month_totals.is_held()
        # A row's lookups are stored together, so rows lacking either kind have both written again.
        lookups_built = all(
            self._objects.routed_values_many(
                _NAMESPACE,
                (
                    invoice_citations_built_lookup(self._bucket_id),
                    evidence_references_built_lookup(self._bucket_id),
                    import_keys_built_lookup(self._bucket_id),
                    movement_amounts_built_lookup(self._bucket_id),
                    ledger_links_built_lookup(self._bucket_id),
                ),
            ).values()
        )
        if lineage_built and lookups_built and facets_built and tally_built and dated_built and months_held:
            return
        rows_revision = self._objects.namespace_revision(_NAMESPACE)
        transactions = tuple(self._load_catalogue(operation=operation).values())
        if not months_held:
            self._hold_months(transactions, rows_revision)
        if not facets_built:
            self._objects.rebuild_routing(
                _NAMESPACE,
                lambda session: build_facet_index(session, self._bucket_id, transactions, authority=operation),
            )
        if not tally_built:
            self._objects.rebuild_routing(
                _NAMESPACE,
                lambda session: build_tally_index(session, self._bucket_id, transactions, authority=operation),
            )
        if not dated_built:
            self._objects.rebuild_routing(
                _NAMESPACE,
                lambda session: build_dated_fact_index(session, self._bucket_id, transactions),
            )
        if not lineage_built:
            self._objects.rebuild_routing(
                _NAMESPACE,
                lambda session: build_lineage_index(session, self._bucket_id, transactions),
            )
        if not lookups_built:
            self._objects.rebuild_routing(_NAMESPACE, lambda session: self._write_row_lookups(session, transactions))

    def _write_row_lookups(self, session: Connection, transactions: tuple[Transaction, ...]) -> None:
        """Write the keyed lookups of every listed row still stored, then record the lookups as built."""
        from ..storage.crypto.encrypted_columns import secure_object_key_digest
        from ..storage.sql.secure_object_writes import replace_object_routes

        # The rows were read before this transaction began: one removed since is
        # left out, and one written since already carries its own lookup.
        held = indexed_transaction_ids(session, self._bucket_id)
        for transaction in transactions:
            if transaction.transaction_id not in held:
                continue
            routes = transaction_row_routes(self._bucket_id, transaction)
            replace_object_routes(
                session,
                namespace=_NAMESPACE,
                object_key_digest=secure_object_key_digest(
                    transaction_object_key(self._bucket_id, transaction.transaction_id)
                ),
                routes=routes,
            )
        self._mark_row_lookups_built(session)

    def require_row_layout(self, *, operation: PinnedAuthorityOperation) -> None:
        """Refuse a bucket whose stored rows await adoption; a read never adopts them itself."""
        if self._row_layout_ready or self._row_layout_required:
            return
        with self._objects.guarded_session_scope() as session:
            indexed = bucket_holds_transactions(session, self._bucket_id)
            stored = (
                not indexed
                and session.execute(
                    select(secure_objects_table.c.id).where(secure_objects_table.c.namespace == _NAMESPACE).limit(1)
                ).first()
                is not None
            )
        if stored and (
            self._objects.exists(_NAMESPACE, transaction_index_object_key(self._bucket_id))
            or self._unlisted_rows(operation=operation)
        ):
            raise ProfileStoreNeedsUpgradeError(store="ledger")
        self._row_layout_required = True

    def _unlisted_rows(self, *, operation: PinnedAuthorityOperation) -> list[Transaction]:
        """Return this bucket's stored transaction rows, found by decrypting every row of the namespace."""
        from ..storage.crypto.encrypted_columns import secure_object_key_digest
        from ..storage.sql.secure_object_records import SecureObjectRecord

        transactions: list[Transaction] = []
        for item in self._objects.iter_records_with_failures(
            _NAMESPACE,
            expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
            max_supported_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
        ):
            if not isinstance(item, SecureObjectRecord):
                raise LedgerStorageError(
                    "a stored transaction row cannot be read, so the ledger index cannot be rebuilt",
                    context={"repository": "transaction_catalogue", "operation": "index_unlisted_rows"},
                )
            try:
                transaction = self._decode_targeted_row(
                    item.payload, read_context="index rebuild", operation=operation
                ).payload
            except StoredTransactionDriftError:
                # A membership list of another bucket sharing this store is not a transaction row.
                continue
            own_key = transaction_object_key(self._bucket_id, transaction.transaction_id)
            if bytes(item.object_key) == secure_object_key_digest(own_key):
                transactions.append(transaction)
        return transactions

    def _index_unlisted_rows(self, *, operation: PinnedAuthorityOperation) -> None:
        """Write the index of a bucket whose transaction rows are stored without one.

        Every row of the namespace is decrypted once; a row belongs to this
        bucket when its storage key is the key of the transaction it holds. A
        row that cannot be read stops the rebuild, so a ledger is never
        presented with part of its rows missing. The index is written in one
        transaction that first requires the bucket to be still unindexed.
        """
        transactions = self._unlisted_rows(operation=operation)
        if not transactions:
            return
        expected_digest = membership_digest(transaction.transaction_id for transaction in transactions)

        def write_index(session: Connection) -> None:
            if bucket_holds_transactions(session, self._bucket_id):
                return
            rewrite_bucket_index(session, self._bucket_id, transactions, authority=operation)
            indexed = indexed_transaction_ids(session, self._bucket_id)
            if (
                len(indexed) != len(transactions)
                or day_counted_transaction_count(session, self._bucket_id) != len(transactions)
                or membership_digest(indexed) != expected_digest
            ):
                raise LedgerStorageError(
                    "the rebuilt ledger index did not reproduce the stored transactions",
                    context={"repository": "transaction_catalogue", "operation": "index_unlisted_rows"},
                )

        self._objects.rebuild_routing(_NAMESPACE, write_index)
        _log.info(
            "rebuilt ledger index from stored rows bucket_id=%s entries=%d",
            self._bucket_id,
            len(transactions),
        )

    def _adopt_membership_list(self, *, operation: PinnedAuthorityOperation) -> None:
        """Replace the bucket's encrypted membership list with index rows, in one transaction.

        The rows the list names are decrypted once to derive their index
        entries. The transaction removes the list under its revision, rewrites
        the bucket's index rows, and reads them back: unless their count and
        id digest equal those of the listed rows the whole transaction rolls
        back and the list stays authoritative. A rerun, or a second process
        that finds the list already removed, does nothing.
        """
        from ..storage.crypto.encrypted_columns import secure_object_key_digest
        from ..storage.errors import SecureObjectRevisionConflictError
        from ..storage.sql.secure_object_records import SecureObjectDeletion

        index_key = transaction_index_object_key(self._bucket_id)
        list_revisions = self._objects.peek_many_revision_ids(_NAMESPACE, (index_key,))
        listed_ids = self._membership_list_ids(require_current=True)
        if listed_ids is None:
            return
        transactions = tuple(
            self._load_transactions_by_ids(listed_ids, read_context="membership adoption", operation=operation)
        )
        expected_count = len(transactions)
        expected_digest = membership_digest(transaction.transaction_id for transaction in transactions)

        def rebuild(session: Connection) -> None:
            rewrite_bucket_index(session, self._bucket_id, transactions, authority=operation)
            # The plaintext date rows a bucket wrote before this layout are superseded by the index.
            session.exec_driver_sql("DROP TABLE IF EXISTS transaction_date_index")
            adopted = indexed_transaction_ids(session, self._bucket_id)
            if (
                indexed_transaction_count(session, self._bucket_id) != expected_count
                or day_counted_transaction_count(session, self._bucket_id) != expected_count
                or len(adopted) != expected_count
                or membership_digest(adopted) != expected_digest
            ):
                raise LedgerStorageError(
                    "transaction membership adoption did not reproduce the listed transactions",
                    context={"repository": "transaction_catalogue", "operation": "adopt_membership_list"},
                )

        try:
            self._objects.apply_batch(
                (),
                (
                    SecureObjectDeletion(
                        namespace=_NAMESPACE,
                        hashed_object_key=secure_object_key_digest(index_key),
                        expected_revision_id=list_revisions.get(index_key),
                    ),
                ),
                update_routing=rebuild,
            )
        except SecureObjectRevisionConflictError:
            if self._objects.exists(_NAMESPACE, index_key):
                raise
        _log.info(
            "adopted transaction membership list into index rows bucket_id=%s entries=%d listed_without_row=%d",
            self._bucket_id,
            expected_count,
            len(listed_ids) - expected_count,
        )

    def _membership_list_ids(self, *, require_current: bool) -> set[str] | None:
        """Return the ids of a membership list written before the index was the membership, if one is stored."""
        from ..storage.envelope.contract import Envelope
        from ..storage.schema_lineage import inner_envelope_version_is_current

        record = self._objects.load(
            _NAMESPACE,
            transaction_index_object_key(self._bucket_id),
            expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
            max_supported_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
        )
        if record is None:
            return None
        try:
            envelope = Envelope[TransactionMembershipIndex].model_validate_json(record.payload)
        except ValidationError as exc:
            raise StoredTransactionDriftError(self._bucket_id, exc) from exc
        if require_current and not inner_envelope_version_is_current(
            envelope.schema_version,
            TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
        ):
            raise LedgerStorageError("transaction catalogue requires explicit IVA authority migration before read")
        return set(envelope.payload.transaction_ids)

    def _serialise_transaction(
        self,
        transaction: Transaction,
        *,
        operation: PinnedAuthorityOperation,
        validate: bool,
    ) -> bytes:
        """Serialise one transaction into stable encrypted-row envelope bytes.

        The envelope ``written_at`` is the transaction's own ``modified_at`` (not
        ``now()``), so an unchanged transaction serialises to identical bytes —
        and an identical ``payload_hash`` — letting the diff skip rewriting it.

        ``validate`` runs the row's governed rules under ``operation`` and encodes
        the validated copy, so a row about to be written is refused before any
        byte is stored. Only the diff's comparison of a stored row passes false.

        Raises:
            LedgerWriteRefusedBeforeWriteError: When the row's governed rules refuse it.
        """
        # The write boundary: a row built through its constructor was refused
        # already, and a copied row is refused here before any byte is written.
        require_no_figures_without_business(transaction)
        ready = transaction
        if validate:
            from ....application.ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError

            try:
                ready = validate_governed_model(transaction, authority=operation)
            except (TransactionValidationError, RegistryValidationError, ValueError) as error:
                raise LedgerWriteRefusedBeforeWriteError(error) from error
        return encode_governed_envelope_payload(
            ready,
            classification=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
            schema_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
            authority=operation,
            written_at=transaction.modified_at,
        )


def _wrap_drift_validation_error(exc: Exception) -> ValidationError:
    """Wrap governed-fact validation drift exceptions into a Pydantic ValidationError."""
    if isinstance(exc, ValidationError):
        return exc
    detail: InitErrorDetails = {
        "type": "value_error",
        "loc": ("payload",),
        "input": None,
        "ctx": {"error": exc},
    }
    return ValidationError.from_exception_data("Envelope[Transaction]", [detail])
