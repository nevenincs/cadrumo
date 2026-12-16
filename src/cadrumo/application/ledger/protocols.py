"""Application-layer port protocols for the ledger service.

Defines structural :class:`typing.Protocol` interfaces consumed by
:mod:`cadrumo.application.ledger.actions_import` so that the application layer
depends only on these protocol types, not on concrete adapter classes.

Core types: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`,
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Protocol, runtime_checkable

from ...core.secure_object_write import SecureObjectWrite
from ...domain.buckets.event import BucketEventHistoryCatalogue
from ...domain.buckets.protocols import BucketEventHistoryRepositoryProtocol
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.invoices.protocols import InvoiceCatalogueRepositoryProtocol
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.import_fingerprints import StoredImportKeys
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ...domain.transactions.raw_transaction import RawTransaction
from ..operator_actions.models import PreconditionVerdict


@runtime_checkable
class ParsedLedgerRowProtocol(Protocol):
    """Structural view of one parsed financial source row."""

    @property
    def raw(self) -> RawTransaction:
        """Return the domain raw transaction carried by this row."""
        ...

    @property
    def direction(self) -> TransactionDirection:
        """Return the authoritative flow direction for this row."""
        ...

    @property
    def operation_date(self) -> date | None:
        """Return the devengo date only when the source states exactly that."""
        ...

    @property
    def own_account_id(self) -> str | None:
        """Return the own bank account the row is bound to, if any."""
        ...


@runtime_checkable
class ProviderValidationProtocol(Protocol):
    """Structural validation result returned by a financial source port."""

    @property
    def is_valid(self) -> bool:
        """Whether the source can be ingested."""
        ...

    @property
    def warnings(self) -> tuple[str, ...]:
        """Warnings produced while validating the source."""
        ...

    @property
    def detected_encoding(self) -> str | None:
        """Detected source encoding, when the provider reports one."""
        ...

    @property
    def detected_dialect(self) -> str | None:
        """Detected source dialect or layout, when available."""
        ...

    @property
    def unavailable_optional_extra(self) -> Mapping[str, str | bool] | None:
        """Optional-extra facts when the provider cannot run locally."""
        ...

    @property
    def reader_unavailable_verdict(self) -> PreconditionVerdict | None:
        """Why the model this provider reads with could not be asked, when it could not."""
        ...

    @property
    def columns_unrecognised(self) -> bool:
        """Whether no built-in statement reader recognises the table's columns, so only a model names them."""
        ...


@runtime_checkable
class FinancialProviderProtocol(Protocol):
    """Protocol satisfied by any file-backed raw transaction provider.

    Covers exactly the two methods called by the ledger import service:
    :meth:`ingest` and :meth:`validate_source`.  Adapter-internal helpers
    (``build_provenance``, ``_read_source_bytes``, etc.) remain private
    to the adapter implementation.
    """

    def ingest(self, path: Path, *, operation: PinnedAuthorityOperation) -> Iterator[ParsedLedgerRowProtocol]:
        """Yield parsed ledger rows from ``path``.

        Each yielded item carries a magnitude :class:`RawTransaction` plus its
        :class:`TransactionDirection`, parsed from the provider-format file.
        """
        ...

    def validate_source(self, path: Path, *, operation: PinnedAuthorityOperation) -> ProviderValidationProtocol:
        """Validate ``path`` and return a structured validation result."""
        ...

    def statement_account(self, path: Path, *, source_sha256: str) -> str | None:
        """Return the one account the statement as a whole names, as a canonical IBAN.

        ``None`` when the format prints no account, prints several, carries it
        per row, or the file no longer holds the bytes digested as
        ``source_sha256``.
        """
        del path, source_sha256
        return None


class TransactionCatalogueCoCommitWriterProtocol(TransactionCatalogueRepositoryProtocol, Protocol):
    """Transaction-catalogue port for an atomic multi-object ledger write."""

    def save_with_secure_object_writes(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Persist the catalogue and related secure objects atomically.

        Core types:
        :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
        """
        ...

    def replace_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        replacement: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Commit one baseline-guarded replacement and its related objects."""
        ...


@runtime_checkable
class RevisionGuardedTransactionCatalogueCoCommitWriterProtocol(
    TransactionCatalogueCoCommitWriterProtocol,
    Protocol,
):
    """Optional whole-catalogue snapshot/CAS capability for multi-row mutations."""

    def load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[TransactionCatalogue, str]:
        """Return one decoded catalogue bounded by a stable whole-catalogue revision."""
        ...

    def save_if_revision_with_secure_object_writes(
        self,
        catalogue: TransactionCatalogue,
        *,
        expected_revision_id: str,
        extra_writes: tuple[SecureObjectWrite, ...],
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Atomically persist only if the full loaded snapshot still matches.

        Parameter types: ``catalogue`` (:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`).
        """
        ...


@runtime_checkable
class TransactionInsertWriterProtocol(Protocol):
    """Optional capability to add transactions without reading the stored ledger.

    A repository offering it answers "is this provider id stored" and adds new
    rows at a cost that does not depend on how many transactions the ledger
    holds. A repository without it is written through a loaded catalogue.
    """

    def find_by_provider_transaction_id(
        self, provider_transaction_id: str, *, operation: PinnedAuthorityOperation
    ) -> Transaction | None:
        """Return the stored transaction carrying ``provider_transaction_id``, if any."""
        ...

    def stored_import_keys(
        self,
        transaction_ids: Collection[str],
        fingerprints: Collection[str],
        day_keys: Collection[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> StoredImportKeys:
        """Return the ones among an import batch's keys that a stored movement carries, without reading the ledger."""
        ...

    def insert_with_secure_object_writes(
        self,
        transactions: tuple[Transaction, ...],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        absent_provider_transaction_ids: tuple[str, ...] = (),
        absent_import_fingerprints: tuple[str, ...] = (),
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Add new transactions and related secure objects atomically.

        Refuses the whole batch with
        :class:`~cadrumo.application.ledger.persistence_ports.LedgerPersistenceConflictError`
        when a transaction id, one of ``absent_provider_transaction_ids``, or a
        stored movement a re-import would recognise by one of
        ``absent_import_fingerprints`` is already stored, checked in the
        transaction that adds the rows.
        """
        ...


@runtime_checkable
class TransactionRowWriterProtocol(Protocol):
    """Optional capability to address and remove one stored transaction without reading the ledger.

    A repository offering it resolves an id prefix through its id index and
    removes one opened row at a cost that does not depend on how many
    transactions the ledger holds. A repository without it is read and written
    through a loaded catalogue.
    """

    def transaction_ids_with_prefix(self, prefix: str, *, operation: PinnedAuthorityOperation) -> tuple[str, ...]:
        """Return, in order, the stored transaction ids that start with ``prefix``."""
        ...

    def transaction_ids_superseding_prefix(
        self, prefix: str, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Return, in order, the stored ids that carry a superseded id starting with ``prefix``."""
        ...

    def replace_link_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        replacement: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Replace one opened row whose invoice association changes, with the invoice side in ``extra_writes``.

        Refuses with
        :class:`~cadrumo.application.ledger.persistence_ports.LedgerPersistenceConflictError`
        when the stored row is no longer the one opened.
        """
        ...

    def replace_rows_if_current_with_secure_object_writes(
        self,
        opened: Sequence[Transaction],
        written: Sequence[Transaction],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Make the stored rows of ``opened`` those of ``written`` as one unit, touching no other row.

        A written row under an opened id replaces it, one under another id is
        added only while that id is absent, an opened row not written is
        removed, and an opened row written back unchanged is only held to what
        was read. Refuses with
        :class:`~cadrumo.application.ledger.persistence_ports.LedgerPersistenceConflictError`
        when any opened row is no longer the stored one.
        """
        ...

    def remove_if_current_with_secure_object_writes(
        self, current: Transaction, extra_writes: tuple[SecureObjectWrite, ...], *, operation: PinnedAuthorityOperation
    ) -> None:
        """Remove one opened row and commit its related objects atomically.

        Refuses with
        :class:`~cadrumo.application.ledger.persistence_ports.LedgerPersistenceConflictError`
        when the stored row is no longer the one opened.
        """
        ...


@runtime_checkable
class RevisionGuardedTransactionRowWriterProtocol(
    RevisionGuardedTransactionCatalogueCoCommitWriterProtocol,
    TransactionRowWriterProtocol,
    Protocol,
):
    """A revision-guarded catalogue port that also addresses and writes one stored row."""


@runtime_checkable
class InvoiceCitingMovementsReaderProtocol(Protocol):
    """Capability of a ledger repository that finds the movements citing an invoice without reading the ledger."""

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``invoice_ids``, the ordered stored ids of the transactions that cite it."""
        ...


class InvoiceCatalogueCoCommitWriterProtocol(InvoiceCatalogueRepositoryProtocol, Protocol):
    """Invoice-catalogue port for an atomic ledger co-commit."""

    def load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[InvoiceCatalogue, str]:
        """Load the catalogue with the secure-object revision observed."""
        ...

    def load_by_ids(self, invoice_ids: Iterable[str], /, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        """Load the stored invoices among ``invoice_ids``, reading only those."""
        ...

    def invoice_ids_with_prefix(self, prefix: str) -> tuple[str, ...]:
        """Return, in order, the stored invoice ids starting with ``prefix``."""
        ...

    def invoice_ids_citing_transactions(self, transaction_ids: Sequence[str]) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``transaction_ids``, the ordered ids of the stored invoices that cite it."""
        ...

    def guarded_row_writes(
        self, opened: Sequence[Invoice], written: Sequence[Invoice], *, operation: PinnedAuthorityOperation
    ) -> tuple[SecureObjectWrite, ...]:
        """Build the uncommitted writes turning the ``opened`` invoices into ``written``.

        Each write is refused when its invoice was changed or removed since it
        was opened; no other invoice is read or guarded.
        """
        ...


class BucketEventHistoryCoCommitWriterProtocol(BucketEventHistoryRepositoryProtocol, Protocol):
    """Bucket-event port for a revision-guarded ledger co-commit."""

    def load_revisioned(self) -> tuple[BucketEventHistoryCatalogue, str]:
        """Load event history with the secure-object revision observed."""
        ...


__all__ = [
    "BucketEventHistoryCoCommitWriterProtocol",
    "FinancialProviderProtocol",
    "InvoiceCatalogueCoCommitWriterProtocol",
    "ParsedLedgerRowProtocol",
    "ProviderValidationProtocol",
    "RevisionGuardedTransactionCatalogueCoCommitWriterProtocol",
    "RevisionGuardedTransactionRowWriterProtocol",
    "TransactionCatalogueCoCommitWriterProtocol",
    "TransactionInsertWriterProtocol",
    "TransactionRowWriterProtocol",
]
