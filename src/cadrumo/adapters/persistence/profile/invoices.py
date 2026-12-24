"""Governed-persistence repository for the invoice catalogue.

:class:`InvoiceCatalogueRepository` is the sanctioned read/write path for the
:class:`~domain.invoices.catalogue.InvoiceCatalogue`. Each invoice is one
encrypted row of
:class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository` at
``FINANCIAL`` :class:`~core.classification.policies.SensitivityClass`, wrapped in an
:class:`~adapters.persistence.storage.envelope.contract.Envelope`; no plaintext
invoice lands on disk. The encrypted rows cannot be searched, so the store
also keeps one index row per invoice (its id and issue date), written in the
transaction that adds or removes the invoice. Adding, changing or removing an
invoice then costs what that invoice costs, however many are stored.

This concrete repository is the persistence adapter behind the read-side
:class:`~domain.invoices.protocols.InvoiceCatalogueRepositoryProtocol`. It lives in
the persistence adapter (not in :mod:`domain.invoices`) because its
secure-object coupling is SQL/crypto-bound; the domain package owns only the
typed :class:`~domain.invoices.catalogue.InvoiceCatalogue` model, its narrow port,
and the :class:`~domain.invoices.errors.InvoicePersistenceError` boundary error.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from threading import Lock
from types import MappingProxyType
from typing import TYPE_CHECKING
from weakref import ReferenceType, WeakKeyDictionary, ref

from pydantic import RootModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex
from ....core.i18n.render import tr
from ....core.logging import get_logger
from ....core.secure_object_write import (
    ABSENT_SECURE_OBJECT_REVISION_ID,
    SecureObjectRevisionAssertion,
    SecureObjectRoute,
    SecureObjectWrite,
)
from ....core.time.clock import now, today_madrid
from ....core.type_guards import is_object_mapping
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_boundary import GovernedValidationMemo
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.invoices.catalogue import (
    InvoiceCatalogue,
    StoredInvoiceCatalogue,
    decode_authenticated_invoice_catalogue,
    load_invoice_catalogue,
    refusal_naming_invoice,
    validate_invoice_catalogue,
)
from ....domain.invoices.errors import InvoicePersistenceError, InvoiceValidationError
from ....domain.invoices.models import Invoice, invoice_validation_context, validate_invoice
from ....domain.invoices.validation_pass import invoice_validation_pass
from ..storage.envelope.governed_fact_codec import decode_governed_envelope_payload, encode_governed_envelope_payload
from ..storage.errors import SecureObjectRevisionConflictError
from ..storage.master_key.active_session import current_active_bucket_session
from ..storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from ..storage.sql.secure_object_writes import OBJECT_KEY_SELECT_CHUNK, replace_object_routes
from ..storage.sql.tables import secure_objects_table
from .invoice_row_index import (
    delete_invoice_index_rows,
    indexed_invoice_ids,
    indexed_invoice_ids_with_prefix,
    insert_invoice_index_rows,
    invoice_id_page,
    invoice_membership_digest,
    store_holds_invoices,
)
from .store_upgrade import ProfileStoreNeedsUpgradeError

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine

    from ..storage.master_key.bucket_session import BucketSession
    from ..storage.sql.secure_object_records import SecureObjectDeletion, SecureObjectRecord
    from ..storage.sql.secure_objects import SecureObjectRepository

_log = get_logger(__name__)

_NAMESPACE = INVOICE_CATALOGUE_NAMESPACE.namespace
_CATALOGUE_DOCUMENT_KEY = INVOICE_CATALOGUE_NAMESPACE.require_default_object_key()
_REVISION_CONFLICT_LOCALE_KEY = "errors.fail.fail_storage_secure_object_revision_conflict"


@dataclass(frozen=True, slots=True, eq=False)
class _ValidatedInvoiceRows:
    """The invoices validated in full under one pinned operation and day, by the stored row each came from.

    Each entry is the row's revision and the digest of its decrypted payload
    with the invoice that payload validated to. A row is answered from here
    only when the store returns it at the same revision with the same bytes.
    """

    operation: GovernedFactSource
    validated_on: date
    rows: Mapping[bytes, tuple[str, str, Invoice]]


_NO_VALIDATED_ROWS: Mapping[bytes, tuple[str, str, Invoice]] = MappingProxyType({})


class _SessionValidatedInvoices:
    """The invoices last validated under each open bucket session, for every operation it serves.

    Composition builds a repository for each operation's ports, so every read
    of the catalogue validated every invoice again: several seconds for a few
    hundred invoices, paid by each form, readiness and ledger check. An entry
    serves a later read only while the same unsealed session is current, the
    store is the same engine, the pinned operation is the same object and the
    day is the same, and only for a row whose revision and payload are
    unchanged. It holds no more than the session's decrypted data and is
    released with the session object.
    """

    def __init__(self) -> None:
        self._held: WeakKeyDictionary[BucketSession, tuple[ReferenceType[Engine], _ValidatedInvoiceRows]] = (
            WeakKeyDictionary()
        )
        self._lock = Lock()

    def held(
        self, engine: Engine, *, operation: GovernedFactSource, validated_on: date
    ) -> Mapping[bytes, tuple[str, str, Invoice]]:
        """Return the rows validated under the current session on ``engine`` with these inputs."""
        session = current_active_bucket_session()
        if session is None or session.sealed:
            return _NO_VALIDATED_ROWS
        with self._lock:
            entry = self._held.get(session)
        if entry is None or entry[0]() is not engine:
            return _NO_VALIDATED_ROWS
        validated = entry[1]
        if validated.operation is not operation or validated.validated_on != validated_on:
            return _NO_VALIDATED_ROWS
        return validated.rows

    def remember(
        self,
        engine: Engine,
        rows: Mapping[bytes, tuple[str, str, Invoice]],
        *,
        operation: GovernedFactSource,
        validated_on: date,
    ) -> None:
        """Add ``rows`` to what the current session holds on ``engine``, under these inputs."""
        session = current_active_bucket_session()
        if session is None or session.sealed or not rows:
            return
        with self._lock:
            entry = self._held.get(session)
            kept = (
                entry[1].rows
                if entry is not None
                and entry[0]() is engine
                and entry[1].operation is operation
                and entry[1].validated_on == validated_on
                else {}
            )
            self._held[session] = (
                ref(engine),
                _ValidatedInvoiceRows(operation=operation, validated_on=validated_on, rows={**kept, **rows}),
            )


_SESSION_VALIDATED_INVOICES = _SessionValidatedInvoices()


def invoice_object_key(invoice_id: str) -> str:
    """Return the secure-object key of one invoice's row."""
    return f"invoice:{invoice_id}"


def invoice_citing_lookup(transaction_id: str) -> str:
    """Return the lookup text an invoice citing ``transaction_id`` is found by."""
    return f"invoice-citing:{transaction_id}"


def _number_route(invoice_number: str) -> str:
    """Return the lookup text the invoices carrying ``invoice_number`` are found by."""
    return f"invoice-number:{invoice_number}"


#: The lookup recording that every stored invoice carries its number lookup.
_NUMBERS_BUILT_LOOKUP = "invoice-numbers-built"


def _routes_of(invoice: Invoice) -> tuple[SecureObjectRoute, ...]:
    """Return the keyed lookups of one invoice row: its number, and one for each movement it cites."""
    return (
        SecureObjectRoute(lookup_key=_number_route(invoice.invoice_number), value=invoice.invoice_id),
        *(
            SecureObjectRoute(lookup_key=invoice_citing_lookup(transaction_id), value=invoice.invoice_id)
            for transaction_id in dict.fromkeys(invoice.linked_transaction_ids)
        ),
    )


def invoice_namespace_object_key(payload: bytes) -> str:
    """Return the key a decrypted object of the invoice namespace is stored under.

    The namespace holds one row per invoice and, in a store written before
    invoices had their own rows, one document holding them all.
    """
    envelope_raw: object = json.loads(payload.decode(UTF_8_ENCODING))
    document = envelope_raw.get("payload") if is_object_mapping(envelope_raw) else None
    if not is_object_mapping(document):
        raise InvoicePersistenceError("a stored object of the invoice catalogue carries no document")
    invoice_id = document.get("invoice_id")
    if isinstance(invoice_id, str) and "invoices" not in document:
        return invoice_object_key(invoice_id)
    return _CATALOGUE_DOCUMENT_KEY


def _secure_objects_for_bucket(bucket_id: str) -> SecureObjectRepository:
    """Return the runtime-created secure-object repository for ``bucket_id``."""
    from ....core.config import load_settings
    from ..storage.runtime_repository import secure_object_repository_for_bucket

    return secure_object_repository_for_bucket(bucket_id, load_settings())


def _resolve_invoice_bucket_id(bucket_id: str | None) -> str:
    """Return an explicit or active profile bucket id for the invoice catalogue."""
    from ....core.bucket_pointer import resolve_repository_bucket_id

    return resolve_repository_bucket_id(bucket_id, error_type=InvoicePersistenceError)


def _refuse_rows_of_another_schema(_object_keys: tuple[str, ...]) -> None:
    raise InvoicePersistenceError("a stored invoice row was written under another schema version")


def _changed_since_read(detail: str) -> SecureObjectRevisionConflictError:
    """Return the conflict a write raises when what it was derived from is no longer what is stored."""
    return SecureObjectRevisionConflictError(
        tr(_REVISION_CONFLICT_LOCALE_KEY),
        context={"namespace": _NAMESPACE, "expected_revision_id": "", "current_revision_id": "", "reason": detail},
        translated_message=_REVISION_CONFLICT_LOCALE_KEY,
    )


class _AuthenticatedInvoiceRecord(RootModel[Mapping[str, object]]):
    """One stored invoice kept as its decoded JSON object.

    Read only through the namespace's own envelope check, so it inherits every
    check that applies before a document is handed back.
    """


@dataclass(frozen=True, slots=True)
class InvoiceRowBatch:
    """What one change of the invoice catalogue commits: its rows, their guards and their index rows.

    A caller composing the change into a batch of its own carries every part
    into that same transaction; the rows without the index update would leave
    an invoice the catalogue cannot find, or find one that is gone.
    """

    writes: tuple[SecureObjectWrite, ...]
    deletions: tuple[SecureObjectDeletion, ...]
    assertions: tuple[SecureObjectRevisionAssertion, ...]
    update_routing: Callable[[Connection], None] | None


class InvoiceCatalogueRepository:
    """Repository over encrypted SQL-backed :class:`InvoiceCatalogue` storage.

    :data:`adapters.persistence.storage.secure_object_namespaces.INVOICE_CATALOGUE_NAMESPACE` is
    the central profile-local namespace, schema-version and sensitivity
    contract of the encrypted invoice rows. Each :class:`Invoice` is wrapped in
    an :class:`~adapters.persistence.storage.envelope.contract.Envelope` and stored under
    its own key. The whole-catalogue reads and writes of
    :class:`~domain.invoices.protocols.InvoiceCatalogueRepositoryProtocol` assemble
    and diff those rows; the keyed reads and writes touch only the rows they
    name. A store written when the catalogue was one document is turned into
    rows the first time it is used.
    """

    def __init__(
        self,
        *,
        bucket_id: str | None = None,
        objects: SecureObjectRepository | None = None,
    ) -> None:
        """Bind to a profile bucket's secure-object store, or an injected one.

        Args:
            bucket_id: Profile bucket whose encrypted store backs this repository;
                resolved from the active session when ``None``.
            objects: Optional injected secure-object repository (testing seam).
        """
        self._bucket_id = bucket_id.strip() if bucket_id is not None else None
        if bucket_id is not None and not (self._bucket_id is not None and self._bucket_id):
            raise InvoicePersistenceError(
                translated_message="application.workflow.errors.no_active_profile_bucket",
            )
        if objects is not None:
            self._objects = objects
        else:
            self._bucket_id = _resolve_invoice_bucket_id(bucket_id)
            self._objects = _secure_objects_for_bucket(self._bucket_id)
        self._row_layout_ready = False
        # The catalogue of the newest whole read and the revision it was read at:
        # the base a whole-catalogue write derived from that read is diffed against.
        self._read: tuple[str, InvoiceCatalogue] | None = None

    @property
    def bucket_id(self) -> str | None:
        """Return the profile bucket id when this repository resolved one."""
        return self._bucket_id

    def exists(self) -> bool:
        """Return whether the store holds any invoice."""
        self.require_row_layout()
        with self._objects.guarded_session_scope() as session:
            return store_holds_invoices(session)

    def _assert_catalogue_bucket(self, catalogue: InvoiceCatalogue, *, direction: str) -> None:
        """Refuse a catalogue carrying an invoice attributed to another bucket.

        The repository is opened against ONE bucket's encrypted store, so an
        invoice naming a different bucket is a foreign row: reading it surfaces
        another profile's invoice as this profile's, and writing it stamps that
        profile's identity into this database. Neither read nor write checked,
        even though the sibling purchase-invoice and business-operation stores
        do, so the rich invoice catalogue was the one invoice surface where a
        foreign row passed silently.

        Applied on both directions through one helper: a check on only one of
        them leaves the other as the way in.

        ``bucket_id is None`` is UNATTRIBUTED, not foreign, and is allowed.
        Only a populated, mismatching bucket is refused. A repository
        constructed with an injected store and no resolved bucket has nothing
        to compare against and checks nothing.

        That tolerance is deliberate but it is NOT evidence that unattributed
        invoices are ordinary. An earlier form of this docstring justified the
        allowance by asserting that most invoices carry no bucket at all, and
        the writers refute it: ``create_catalogue_invoice`` types ``bucket_id``
        as a required ``str``, and each of its production callers -- the CLI
        create verb, the evidence confirm boundary, the guided wizard and the
        bulk importer -- resolves one before calling. No production path
        persists an unattributed invoice. The allowance covers injected-store
        test seams and keeps a legitimately-unattributed record readable rather
        than stranding it; it does not describe the normal case, and a reader
        must not conclude from it that leaving the bucket unset is
        unremarkable.

        Raises:
            InvoicePersistenceError: An invoice names a bucket other than the
                one this repository is bound to.
        """
        self._refuse_foreign_buckets(
            (invoice.bucket_id for invoice in catalogue.invoices.values()),
            direction=direction,
        )

    def _refuse_foreign_buckets(self, bucket_ids: Iterable[str | None], *, direction: str) -> None:
        """Refuse any populated bucket id other than the one this repository is bound to."""
        bound = self._bucket_id
        if bound is None:
            return
        foreign = sorted(
            {str(bucket_id) for bucket_id in bucket_ids if bucket_id is not None and str(bucket_id) != bound},
        )
        if foreign:
            raise InvoicePersistenceError(
                f"invoice catalogue {direction} bucket {bound!r} carries invoices "
                f"attributed to {', '.join(repr(value) for value in foreign)}",
                context={"bucket_id": bound, "foreign_bucket_ids": ",".join(foreign), "direction": direction},
            )

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        """Return the persisted catalogue, assembled from the stored invoice rows.

        Every invoice is validated in full. An empty catalogue is returned when
        the store holds none.

        Raises:
            :class:`~adapters.persistence.storage.errors.ClassificationError`:
                If a row's classification is not the sensitivity
                ``INVOICE_CATALOGUE_NAMESPACE`` declares.
            :class:`~adapters.persistence.storage.errors.EnvelopeVersionError`:
                If a row's envelope schema version is not the current one.
        """
        invoice_ids = self._stored_invoice_ids()
        with invoice_validation_pass(operation) as memo:
            rows = self._stored_rows(invoice_ids, authority=operation, memo=memo)
            catalogue = _catalogue_of(
                _in_index_order(invoice_ids, {key: row[0] for key, row in rows.items()}),
                authority=operation,
                memo=memo,
            )
        self._assert_catalogue_bucket(catalogue, direction="read from")
        return catalogue

    def load_authenticated(self, *, operation: PinnedAuthorityOperation) -> StoredInvoiceCatalogue:
        """Return the stored invoices for a read that validates only what it returns.

        The read-only inspection path. Invariants that make it sound, each
        established inside this one call before any invoice is trusted:

        - the secure store decrypts each row and its AEAD tag binds the payload
          to this namespace, object key and schema version, so the bytes are
          the ones this profile wrote;
        - the store refuses a row whose schema version is not the namespace's
          current one, and the envelope check refuses an inner stamp or
          classification that differs from it, so every row was written under
          the current schema;
        - the bucket-ownership guard runs over every stored record, returned
          or not.

        Only then does :func:`decode_authenticated_invoice_catalogue` wrap the
        records; each invoice is validated in full as it is read, except for
        re-deriving its stored id. The write paths never come here: they read
        through full validation, and the returned view cannot be saved.

        Raises:
            InvoicePersistenceError: A stored invoice is attributed to another
                bucket.
        """
        return self._authenticated(self._stored_invoice_ids(), operation=operation)

    def load_authenticated_by_ids(
        self,
        invoice_ids: Iterable[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> StoredInvoiceCatalogue:
        """Return the stored invoices among ``invoice_ids`` for a read that validates only what it returns.

        The keyed form of :meth:`load_authenticated`: the same guarantees, held
        over the rows it reads, which are only the ones named. An id the store
        does not hold is absent from the result.
        """
        self.require_row_layout()
        return self._authenticated(tuple(dict.fromkeys(invoice_ids)), named_by_index=False, operation=operation)

    def invoice_page(
        self,
        *,
        limit: int,
        after: tuple[date, str] | None = None,
        issued_from: date | None = None,
        issued_to: date | None = None,
    ) -> tuple[tuple[date, str], ...]:
        """Return up to ``limit`` ``(issue date, invoice id)`` pairs, newest first, after ``after``, from the index.

        ``issued_from`` and ``issued_to`` keep the invoices issued on those days and between them.
        """
        self.require_row_layout()
        with self._objects.guarded_session_scope() as session:
            return invoice_id_page(session, limit=limit, after=after, issued_from=issued_from, issued_to=issued_to)

    def _authenticated(
        self,
        invoice_ids: Sequence[str],
        *,
        named_by_index: bool = True,
        operation: PinnedAuthorityOperation,
    ) -> StoredInvoiceCatalogue:
        """Decode the rows of ``invoice_ids`` as authenticated records, in the order given.

        Ids the index named must each have a row. Ids a caller named are
        answered with the rows held: one removed since it was named is absent.
        """
        records: dict[str, Mapping[str, object]] = {}
        for record in self._stored_records(invoice_ids):
            with _naming_stored_invoice(record.payload):
                document = decode_governed_envelope_payload(
                    record.payload,
                    namespace=_NAMESPACE,
                    object_key="invoice",
                    expected_classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
                    expected_schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
                    model_type=_AuthenticatedInvoiceRecord,
                    authority=operation,
                    recursive=False,
                ).root
            invoice_id = document.get("invoice_id")
            if not isinstance(invoice_id, str):
                raise InvoicePersistenceError("a stored invoice row carries no invoice id")
            records[invoice_id] = document
        ordered = (
            _in_index_order(invoice_ids, records)
            if named_by_index
            else {invoice_id: records[invoice_id] for invoice_id in invoice_ids if invoice_id in records}
        )
        catalogue = decode_authenticated_invoice_catalogue(ordered, authority=operation)
        self._refuse_foreign_buckets(catalogue.attributed_bucket_ids(), direction="read from")
        return catalogue

    def load_by_ids(
        self,
        invoice_ids: Iterable[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> InvoiceCatalogue:
        """Return the stored invoices among ``invoice_ids``, reading only their rows.

        Each returned invoice is validated in full. An id the store does not
        hold is simply absent from the result.
        """
        self.require_row_layout()
        named = sorted(set(invoice_ids))
        with invoice_validation_pass(operation) as memo:
            rows = self._stored_rows(named, authority=operation, memo=memo)
            catalogue = _catalogue_of(
                {key: rows[key][0] for key in named if key in rows},
                authority=operation,
                memo=memo,
            )
        self._assert_catalogue_bucket(catalogue, direction="read from")
        return catalogue

    def invoice_ids_citing_transactions(self, transaction_ids: Sequence[str]) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``transaction_ids``, the ordered ids of the stored invoices that cite it.

        Every id is answered by one keyed read per key slice, whatever the
        catalogue holds; a movement no invoice cites has an empty entry.
        """
        self.require_row_layout()
        lookups = {invoice_citing_lookup(transaction_id): transaction_id for transaction_id in transaction_ids}
        found = self._objects.routed_values_many(_NAMESPACE, tuple(lookups))
        return {transaction_id: found[lookup] for lookup, transaction_id in lookups.items()}

    def invoice_ids_with_numbers(self, invoice_numbers: Sequence[str]) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``invoice_numbers``, the ordered ids of the stored invoices carrying exactly it.

        Every number is answered by one keyed read per key slice, whatever the
        catalogue holds; a number no invoice carries has an empty entry.

        Raises:
            ProfileStoreNeedsUpgradeError: Invoices stored before the number
                lookup have not been given theirs.
        """
        self.require_row_layout()
        lookups = {_number_route(number): number for number in invoice_numbers}
        found = self._objects.routed_values_many(_NAMESPACE, (_NUMBERS_BUILT_LOOKUP, *lookups))
        if not found[_NUMBERS_BUILT_LOOKUP]:
            raise ProfileStoreNeedsUpgradeError(store="invoices")
        return {number: found[lookup] for lookup, number in lookups.items()}

    def invoice_ids_with_prefix(self, prefix: str) -> tuple[str, ...]:
        """Return, in order, the stored invoice ids starting with ``prefix``, by index."""
        self.require_row_layout()
        with self._objects.guarded_session_scope() as session:
            return indexed_invoice_ids_with_prefix(session, prefix)

    def save(self, catalogue: InvoiceCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        """Make the stored invoices exactly those of ``catalogue``, in one transaction.

        Only the rows that differ from what is stored are written or removed.
        The write is not guarded on a read: it is for a caller that owns the
        whole catalogue it writes.

        Args:
            catalogue: The :class:`InvoiceCatalogue` to persist.
            operation: Pinned operation whose authority validates the invoices.
        """
        self._ensure_row_layout(operation=operation)
        self._assert_catalogue_bucket(catalogue, direction="saved through")
        self._apply(
            self._diff(self.load(operation=operation), catalogue, expected_revision_id=None, authority=operation),
            (),
        )
        _log.debug("saved invoice catalogue (%d invoices)", len(catalogue.invoices))

    def mutate(
        self,
        mutation: Callable[[InvoiceCatalogue], InvoiceCatalogue],
        *,
        operation: PinnedAuthorityOperation,
    ) -> InvoiceCatalogue:
        """Apply ``mutation`` to the stored catalogue as one guarded unit of work.

        The write is refused when any invoice was added, changed or removed
        since the read ``mutation`` was handed, and the mutation is then run
        again on the catalogue as it stands, so a decision taken over the whole
        catalogue is never committed over one it did not see.

        The bucket-ownership guard runs on the mutation's OWN result rather
        than once before it, so a mutation that introduces a foreign invoice is
        refused on every attempt instead of only the first.

        Args:
            mutation: Builds the next catalogue from the current one. Raising
                refuses the whole mutation, unretried.
            operation: Pinned operation whose authority validates the invoices.

        Returns:
            The catalogue as written.

        Core types:
        :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
        """
        attempts = 4
        for attempt in range(attempts):
            current, revision_id = self.load_revisioned(operation=operation)
            updated = mutation(current)
            self._assert_catalogue_bucket(updated, direction="saved through")
            try:
                self._apply(
                    self._diff(current, updated, expected_revision_id=revision_id, authority=operation),
                    (),
                )
            except SecureObjectRevisionConflictError:
                if attempt == attempts - 1:
                    raise
                continue
            _log.debug("mutated invoice catalogue (%d invoices)", len(updated.invoices))
            return updated
        raise AssertionError("invoice mutation made no attempt")

    def load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[InvoiceCatalogue, str]:
        """Return the catalogue and the revision it was read at.

        The revision changes whenever any invoice row is added, rewritten or
        removed, and it only advances: equal revisions before and after the
        read prove no row changed while the catalogue was assembled. A
        changing catalogue is read again, then refused.
        """
        for _attempt in range(3):
            before = self.load_revision()
            catalogue = self.load(operation=operation)
            if before == self.load_revision():
                self._read = (before, catalogue)
                return catalogue, before
        raise _changed_since_read("the invoice catalogue changed while it was read")

    def load_revision(self) -> str:
        """Return the catalogue's revision without decrypting any invoice.

        One indexed read of the namespace's write counter, whatever the number
        of invoices stored.
        """
        self.require_row_layout()
        return self._objects.namespace_revision(_NAMESPACE)

    def revision_assertions(self, *, expected_revision_id: str) -> tuple[SecureObjectRevisionAssertion, ...]:
        """Require the source catalogue revision inside a derived write batch."""
        return (
            SecureObjectRevisionAssertion(
                namespace=_NAMESPACE,
                object_key="invoice-catalogue",
                expected_revision_id=expected_revision_id,
                whole_namespace=True,
            ),
        )

    def row_batch(
        self,
        catalogue: InvoiceCatalogue,
        *,
        expected_revision_id: str,
        operation: PinnedAuthorityOperation,
    ) -> InvoiceRowBatch:
        """Return what turns the catalogue read at ``expected_revision_id`` into ``catalogue``, uncommitted.

        For a caller that commits the change inside a batch of its own. The
        batch is refused when any invoice changed since that read.

        Core type: :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
        """
        self._assert_catalogue_bucket(catalogue, direction="saved through")
        return self._diff(
            self._read_at(expected_revision_id, operation=operation),
            catalogue,
            expected_revision_id=expected_revision_id,
            authority=operation,
        )

    def save_with_secure_object_writes(
        self,
        catalogue: InvoiceCatalogue,
        *,
        expected_revision_id: str,
        extra_writes: tuple[SecureObjectWrite, ...],
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Commit a guarded catalogue change and sibling writes together.

        Pairing the invoice rows with the event-history write in one storage
        batch means a failed batch leaves neither a changed invoice nor an
        audit entry behind.

        Core types:
        :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
        """
        self._apply(
            self.row_batch(catalogue, expected_revision_id=expected_revision_id, operation=operation),
            extra_writes,
        )
        _log.debug(
            "saved invoice catalogue with %d invoice(s) and %d co-committed write(s)",
            len(catalogue.invoices),
            len(extra_writes),
        )

    def guarded_row_writes(
        self,
        opened: Sequence[Invoice],
        written: Sequence[Invoice],
        *,
        operation: PinnedAuthorityOperation,
    ) -> tuple[SecureObjectWrite, ...]:
        """Return the uncommitted writes turning the ``opened`` invoices into ``written``, each guarded on its row.

        For a change that keeps every invoice it opened and its issue date, so
        no index row moves and the writes can ride in any batch. Only the rows
        that differ are written; each is refused if its row was changed or
        removed since it was opened, and no other invoice is read or guarded.

        Raises:
            SecureObjectRevisionConflictError: An opened invoice is no longer
                stored as it was opened.
            InvoicePersistenceError: ``written`` adds, drops or re-dates an invoice.
        """
        self._ensure_row_layout(operation=operation)
        opened_by_id = {invoice.invoice_id: invoice for invoice in opened}
        if len(opened_by_id) != len(opened) or {invoice.invoice_id for invoice in written} != set(opened_by_id):
            raise InvoicePersistenceError("a row edit must write back exactly the invoices it opened")
        self._refuse_foreign_buckets((invoice.bucket_id for invoice in written), direction="saved through")
        stored = self._stored_rows(sorted(opened_by_id), authority=operation)
        changed: list[tuple[Invoice, str | None]] = []
        for invoice in written:
            held = stored.get(invoice.invoice_id)
            if held is None or held[0] != opened_by_id[invoice.invoice_id]:
                raise _changed_since_read("an invoice changed since it was opened")
            if invoice == held[0]:
                continue
            if invoice.issued_at != held[0].issued_at:
                raise InvoicePersistenceError("a row edit must keep the issue date of the invoice it opened")
            changed.append((invoice, held[1]))
        return _row_writes(changed, authority=operation)

    def insert_with_secure_object_writes(
        self,
        invoices: Sequence[Invoice],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Add new invoices and sibling writes in one transaction, without reading the catalogue.

        Every row is written only while absent and indexed in the same
        transaction, so the cost is that of the invoices added.

        Raises:
            SecureObjectRevisionConflictError: An invoice of the batch is
                already stored.
        """
        if not invoices:
            raise InvoicePersistenceError("an invoice insert requires at least one invoice")
        self._ensure_row_layout(operation=operation)
        self._refuse_foreign_buckets((invoice.bucket_id for invoice in invoices), direction="saved through")
        added = tuple(invoices)
        writes = _row_writes(((invoice, ABSENT_SECURE_OBJECT_REVISION_ID) for invoice in added), authority=operation)

        def index_rows(session: Connection) -> None:
            insert_invoice_index_rows(session, added)

        self._apply(
            InvoiceRowBatch(writes=writes, deletions=(), assertions=(), update_routing=index_rows), extra_writes
        )
        _log.debug("inserted invoices rows=%d extra_writes=%d", len(added), len(extra_writes))

    def remove_with_secure_object_writes(
        self,
        opened: Invoice,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Remove one invoice and commit sibling writes in one transaction, reading only its row.

        Raises:
            SecureObjectRevisionConflictError: The invoice is no longer stored
                as it was opened.
        """
        self._ensure_row_layout(operation=operation)
        held = self._stored_rows((opened.invoice_id,), authority=operation).get(opened.invoice_id)
        if held is None or held[0] != opened:
            raise _changed_since_read("an invoice changed since it was opened")

        def unindex(session: Connection) -> None:
            delete_invoice_index_rows(session, (opened.invoice_id,))

        self._apply(
            InvoiceRowBatch(
                writes=(),
                deletions=(_row_deletion(opened.invoice_id, expected_revision_id=held[1]),),
                assertions=(),
                update_routing=unindex,
            ),
            extra_writes,
        )
        _log.debug("removed invoice extra_writes=%d", len(extra_writes))

    def _apply(self, batch: InvoiceRowBatch, extra_writes: tuple[SecureObjectWrite, ...]) -> None:
        """Commit ``batch`` and ``extra_writes`` as one transaction."""
        try:
            self._objects.apply_batch(
                (*batch.writes, *extra_writes),
                batch.deletions,
                assertions=batch.assertions,
                update_routing=batch.update_routing,
            )
        except IntegrityError as exc:
            raise _changed_since_read("an invoice of the batch is already stored") from exc

    def _read_at(
        self,
        revision_id: str,
        *,
        operation: PinnedAuthorityOperation,
    ) -> InvoiceCatalogue:
        """Return the catalogue as it stood at ``revision_id``, or as it stands now when that is not held.

        A catalogue newer than ``revision_id`` is a sound base only because
        the batch built from it is refused: it asserts ``revision_id``.
        """
        if self._read is not None and self._read[0] == revision_id:
            return self._read[1]
        catalogue, _current_revision_id = self.load_revisioned(operation=operation)
        return catalogue

    def _diff(
        self,
        base: InvoiceCatalogue,
        updated: InvoiceCatalogue,
        *,
        expected_revision_id: str | None,
        authority: GovernedFactSource,
    ) -> InvoiceRowBatch:
        """Return the rows, removals and index rows that turn ``base`` into ``updated``."""
        changed: list[tuple[Invoice, str | None]] = []
        indexed: list[Invoice] = []
        unindexed: list[str] = []
        for invoice_id, invoice in updated.invoices.items():
            held = base.invoices.get(invoice_id)
            if held is None:
                changed.append((invoice, ABSENT_SECURE_OBJECT_REVISION_ID))
                indexed.append(invoice)
            elif held is not invoice and held != invoice:
                changed.append((invoice, None))
                if held.issued_at != invoice.issued_at:
                    unindexed.append(invoice_id)
                    indexed.append(invoice)
        removed = [invoice_id for invoice_id in base.invoices if invoice_id not in updated.invoices]
        unindexed.extend(removed)

        def update_index(session: Connection) -> None:
            delete_invoice_index_rows(session, unindexed)
            insert_invoice_index_rows(session, indexed)

        return InvoiceRowBatch(
            writes=_row_writes(changed, authority=authority),
            deletions=tuple(_row_deletion(invoice_id, expected_revision_id=None) for invoice_id in removed),
            assertions=(
                ()
                if expected_revision_id is None
                else self.revision_assertions(expected_revision_id=expected_revision_id)
            ),
            update_routing=update_index if indexed or unindexed else None,
        )

    def _stored_invoice_ids(self) -> tuple[str, ...]:
        """Return every stored invoice id, in the order the invoices were added."""
        self.require_row_layout()
        with self._objects.guarded_session_scope() as session:
            return indexed_invoice_ids(session)

    def _stored_records(self, invoice_ids: Sequence[str]) -> Iterable[SecureObjectRecord]:
        """Yield the stored rows of ``invoice_ids``, read by key."""
        for start in range(0, len(invoice_ids), OBJECT_KEY_SELECT_CHUNK):
            yield from self._objects.load_many_current(
                _NAMESPACE,
                tuple(
                    invoice_object_key(invoice_id)
                    for invoice_id in invoice_ids[start : start + OBJECT_KEY_SELECT_CHUNK]
                ),
                expected_class=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
                current_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
                refuse_legacy=_refuse_rows_of_another_schema,
            )

    def _stored_rows(
        self,
        invoice_ids: Sequence[str],
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> dict[str, tuple[Invoice, str]]:
        """Return, by id, the fully validated stored invoice and row revision of each of ``invoice_ids`` held."""
        rows: dict[str, tuple[Invoice, str]] = {}
        engine = self._objects.engine
        validated_on = today_madrid()
        held = _SESSION_VALIDATED_INVOICES.held(engine, operation=authority, validated_on=validated_on)
        validated: dict[bytes, tuple[str, str, Invoice]] = {}
        with invoice_validation_pass(authority, memo=memo) as active_memo:
            for record in self._stored_records(invoice_ids):
                revision = str(record.revision_id)
                digest = sha256_hex(record.payload)
                kept = held.get(record.object_key)
                if kept is not None and kept[0] == revision and kept[1] == digest:
                    invoice = kept[2]
                else:
                    invoice = _decode_invoice(record.payload, authority=authority, memo=active_memo)
                    validated[record.object_key] = (revision, digest, invoice)
                rows[invoice.invoice_id] = (invoice, revision)
        _SESSION_VALIDATED_INVOICES.remember(engine, validated, operation=authority, validated_on=validated_on)
        return rows

    def _ensure_row_layout(self, *, operation: PinnedAuthorityOperation) -> None:
        """Give a store whose invoices have no index rows its rows and index, once.

        A store that already has index rows needs nothing, which one index
        probe settles. An unindexed store is either empty, or holds the
        catalogue as one document written before invoices had their own rows,
        or holds rows that arrived without their index (a store restored or
        mirrored as encrypted objects only).
        """
        if self._row_layout_ready:
            return
        if self._holds_unindexed_objects():
            try:
                self._adopt_stored_objects(operation=operation)
            except (SecureObjectRevisionConflictError, IntegrityError):
                # Another writer gave the store its rows first; anything else is still unindexed.
                if self._holds_unindexed_objects():
                    raise
        self._row_layout_ready = True

    def adopt_stored_layout(self, *, operation: PinnedAuthorityOperation) -> None:
        """Bring the stored invoices to the current layout: one row and one index entry each.

        One transaction that commits only when the index names exactly the
        invoices that were stored, and one that gives every invoice stored
        before the number lookup its lookups. A store already adopted costs
        one probe per part.
        """
        self._ensure_row_layout(operation=operation)
        if self._objects.routed_values_many(_NAMESPACE, (_NUMBERS_BUILT_LOOKUP,))[_NUMBERS_BUILT_LOOKUP]:
            return
        from ..storage.crypto.encrypted_columns import secure_object_key_digest

        with self._objects.guarded_session_scope() as session:
            stored = sorted(indexed_invoice_ids(session))
        invoices = [invoice for invoice, _ in self._stored_rows(stored, authority=operation).values()]

        def write_lookups(session: Connection) -> None:
            # The rows were read before this transaction began: one removed since is
            # left out, and one written since already carries its own lookups.
            held = set(indexed_invoice_ids(session))
            written = 0
            for invoice in invoices:
                if invoice.invoice_id not in held:
                    continue
                replace_object_routes(
                    session,
                    namespace=_NAMESPACE,
                    object_key_digest=secure_object_key_digest(invoice_object_key(invoice.invoice_id)),
                    routes=_routes_of(invoice),
                )
                written += 1
            if len(invoices) != len(stored) or written > len(held):
                raise InvoicePersistenceError("the invoices read do not match the invoices the index names")
            replace_object_routes(
                session,
                namespace=_NAMESPACE,
                object_key_digest=secure_object_key_digest(_NUMBERS_BUILT_LOOKUP),
                routes=(SecureObjectRoute(lookup_key=_NUMBERS_BUILT_LOOKUP, value="built"),),
            )

        self._objects.rebuild_routing(_NAMESPACE, write_lookups)
        _log.info("stored invoices given their number lookups entries=%d", len(invoices))

    def require_row_layout(self) -> None:
        """Refuse a store whose invoices await adoption; a read never adopts them itself."""
        if self._row_layout_ready:
            return
        if self._holds_unindexed_objects():
            raise ProfileStoreNeedsUpgradeError(store="invoices")
        self._row_layout_ready = True

    def _holds_unindexed_objects(self) -> bool:
        """Return whether the store holds objects of this namespace and no index row."""
        with self._objects.guarded_session_scope() as session:
            if store_holds_invoices(session):
                return False
            held = select(secure_objects_table.c.id).where(secure_objects_table.c.namespace == _NAMESPACE).limit(1)
            return session.execute(held).first() is not None

    def _adopt_stored_objects(self, *, operation: PinnedAuthorityOperation) -> None:
        """Turn the stored catalogue document into invoice rows and index every stored invoice, in one transaction.

        The document is removed in the transaction that writes its invoices as
        rows, guarded on the revision it was read at, and the transaction
        commits only when the index names exactly the invoices that were
        stored: the same count and the same digest of their sorted ids. Run
        again, it finds an indexed store and does nothing.
        """
        from ..storage.crypto.encrypted_columns import secure_object_key_digest
        from ..storage.sql.secure_object_records import SecureObjectDeletion

        document: InvoiceCatalogue | None = None
        rows: dict[str, Invoice] = {}
        with invoice_validation_pass(operation) as memo:
            for record in self._objects.list_records(
                _NAMESPACE,
                expected_class=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
                max_supported_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
            ):
                if invoice_namespace_object_key(record.payload) == _CATALOGUE_DOCUMENT_KEY:
                    document = decode_governed_envelope_payload(
                        record.payload,
                        namespace=_NAMESPACE,
                        object_key=_CATALOGUE_DOCUMENT_KEY,
                        expected_classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
                        expected_schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
                        model_type=InvoiceCatalogue,
                        authority=operation,
                        validator=lambda catalogue, auth: validate_invoice_catalogue(
                            catalogue,
                            authority=auth,
                            memo=memo,
                        ),
                        recursive=False,
                    )
                else:
                    invoice = _decode_invoice(record.payload, authority=operation, memo=memo)
                    rows[invoice.invoice_id] = invoice
        listed = dict(document.invoices) if document is not None else {}
        for invoice_id, invoice in listed.items():
            if invoice_id in rows and rows[invoice_id] != invoice:
                raise InvoicePersistenceError("a stored invoice row differs from the catalogue document's invoice")
        ordered = (*listed.values(), *(rows[invoice_id] for invoice_id in sorted(rows) if invoice_id not in listed))
        self._refuse_foreign_buckets((invoice.bucket_id for invoice in ordered), direction="read from")
        expected_digest = invoice_membership_digest(invoice.invoice_id for invoice in ordered)
        writes = tuple(
            _row_write(invoice, expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID, authority=operation)
            for invoice_id, invoice in listed.items()
            if invoice_id not in rows
        )
        deletions: tuple[SecureObjectDeletion, ...] = ()
        if document is not None:
            revisions = self._objects.peek_many_revision_ids(_NAMESPACE, (_CATALOGUE_DOCUMENT_KEY,))
            deletions = (
                SecureObjectDeletion(
                    namespace=_NAMESPACE,
                    hashed_object_key=secure_object_key_digest(_CATALOGUE_DOCUMENT_KEY),
                    expected_revision_id=revisions.get(_CATALOGUE_DOCUMENT_KEY),
                ),
            )

        def index_rows(session: Connection) -> None:
            insert_invoice_index_rows(session, ordered)
            # A row that arrived without its index arrived without its lookups too.
            for invoice in rows.values():
                replace_object_routes(
                    session,
                    namespace=_NAMESPACE,
                    object_key_digest=secure_object_key_digest(invoice_object_key(invoice.invoice_id)),
                    routes=_routes_of(invoice),
                )
            held = indexed_invoice_ids(session)
            if len(held) != len(ordered) or invoice_membership_digest(held) != expected_digest:
                raise InvoicePersistenceError("the invoice index does not name exactly the stored invoices")

        if writes or deletions:
            self._objects.apply_batch(writes, deletions, update_routing=index_rows if ordered else None)
        elif ordered:
            self._objects.rebuild_routing(_NAMESPACE, index_rows)
        _log.info(
            "stored invoices given rows and index entries=%d from_document=%d membership_sha256=%s",
            len(ordered),
            len(writes),
            expected_digest,
        )


def _catalogue_of(
    invoices: Mapping[str, Invoice],
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> InvoiceCatalogue:
    return load_invoice_catalogue({"invoices": invoices}, authority=authority, memo=memo)


def _in_index_order[RowT](invoice_ids: Sequence[str], rows: Mapping[str, RowT]) -> dict[str, RowT]:
    """Return ``rows`` in the order of ``invoice_ids``, refusing an indexed invoice that has no row."""
    ordered: dict[str, RowT] = {}
    for invoice_id in invoice_ids:
        row = rows.get(invoice_id)
        if row is None:
            raise InvoicePersistenceError("an indexed invoice has no stored row")
        ordered[invoice_id] = row
    return ordered


def _stated_invoice_id(payload: bytes) -> str | None:
    """Return the invoice id a decrypted row states, without validating the row."""
    try:
        envelope_raw: object = json.loads(payload)
    except ValueError:
        return None
    document = envelope_raw.get("payload") if is_object_mapping(envelope_raw) else None
    invoice_id = document.get("invoice_id") if is_object_mapping(document) else None
    return invoice_id if isinstance(invoice_id, str) else None


@contextmanager
def _naming_stored_invoice(payload: bytes) -> Generator[None]:
    """Name the stored row's invoice in any validation failure its decode raises."""
    try:
        yield
    except (InvoiceValidationError, ValidationError) as exc:
        raise refusal_naming_invoice(_stated_invoice_id(payload), exc) from exc


def _decode_invoice(
    payload: bytes,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> Invoice:
    # The invoice's validators, its before-validator included, ask the pass's
    # memo, so every invoice of a read asks each registry question once; its
    # governed validation then runs once, with that memo.
    with _naming_stored_invoice(payload), invoice_validation_pass(authority, memo=memo) as active_memo:
        return decode_governed_envelope_payload(
            payload,
            namespace=_NAMESPACE,
            object_key="invoice",
            expected_classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
            expected_schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
            model_type=Invoice,
            authority=authority,
            extra_context=invoice_validation_context(active_memo),
            governed_validation=lambda invoice, auth: validate_invoice(invoice, authority=auth, memo=active_memo),
        )


def _row_writes(
    rows: Iterable[tuple[Invoice, str | None]],
    *,
    authority: GovernedFactSource,
) -> tuple[SecureObjectWrite, ...]:
    """Return the row write of each ``(invoice, expected row revision)``."""
    return tuple(_row_write(invoice, expected_revision_id=revision, authority=authority) for invoice, revision in rows)


def _row_write(
    invoice: Invoice,
    *,
    expected_revision_id: str | None,
    authority: GovernedFactSource,
) -> SecureObjectWrite:
    """Return the encrypted-row write of one invoice, optionally guarded on its row's revision."""
    routes: tuple[SecureObjectRoute, ...] | None = _routes_of(invoice)
    if not routes and expected_revision_id == ABSENT_SECURE_OBJECT_REVISION_ID:
        # A row that must not exist yet has no earlier lookup to clear.
        routes = None
    written_at = now()
    return SecureObjectWrite(
        namespace=_NAMESPACE,
        object_key=invoice_object_key(invoice.invoice_id),
        classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
        schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
        written_at=written_at,
        payload=encode_governed_envelope_payload(
            invoice,
            classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
            schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
            authority=authority,
            written_at=written_at,
        ),
        expected_revision_id=expected_revision_id,
        routes=routes,
    )


def _row_deletion(invoice_id: str, *, expected_revision_id: str | None) -> SecureObjectDeletion:
    """Return the removal of one invoice row by its key digest, optionally guarded on its row's revision."""
    from ..storage.crypto.encrypted_columns import secure_object_key_digest
    from ..storage.sql.secure_object_records import SecureObjectDeletion

    return SecureObjectDeletion(
        namespace=_NAMESPACE,
        hashed_object_key=secure_object_key_digest(invoice_object_key(invoice_id)),
        expected_revision_id=expected_revision_id,
    )


__all__ = [
    "InvoiceCatalogueRepository",
    "InvoiceRowBatch",
    "invoice_citing_lookup",
    "invoice_namespace_object_key",
    "invoice_object_key",
]
