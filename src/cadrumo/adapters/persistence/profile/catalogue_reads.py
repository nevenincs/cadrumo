"""Persistence adapters for the invoice link-consistency read port.

Core types:
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`,
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`,
:class:`~cadrumo.adapters.persistence.profile.transactions.TransactionCatalogueRepository`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date
from typing import override

from ....application.invoices.catalogue_reads_ports import (
    InvoiceCatalogueReader,
    InvoiceCatalogueReadPersistenceError,
    InvoiceCatalogueReadPorts,
    TransactionCatalogueReader,
)
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.catalogue import InvoiceCatalogue, StoredInvoiceCatalogue
from ....domain.invoices.errors import InvoicePersistenceError
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.dates import TransactionDateKind
from ....domain.transactions.errors import StoredTransactionDriftError, TransactionPersistenceError
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..storage.errors import StorageError
from ..storage.runtime_repository import secure_object_repository_for_bucket
from ..storage.sql.secure_objects import SecureObjectRepository
from .invoices import InvoiceCatalogueRepository
from .transactions import TransactionCatalogueRepository


class InvoiceCatalogueReadAdapter(InvoiceCatalogueReader):
    """Translate the encrypted invoice repository to the application read port."""

    def __init__(self, *, repository: InvoiceCatalogueRepository) -> None:
        """Bind an already-composed invoice repository."""
        self._repository = repository

    @property
    def bucket_id(self) -> str | None:
        """Return the bucket the wrapped repository reads."""
        return self._repository.bucket_id

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        """Load the catalogue while hiding persistence implementation errors."""
        try:
            return self._repository.load(operation=operation)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load") from exc

    def load_authenticated(self, *, operation: PinnedAuthorityOperation) -> StoredInvoiceCatalogue:
        """Load the authenticated stored invoices while hiding persistence implementation errors."""
        try:
            return self._repository.load_authenticated(operation=operation)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load") from exc

    def load_authenticated_by_ids(
        self, invoice_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> StoredInvoiceCatalogue:
        """Load only the named authenticated stored invoices."""
        try:
            return self._repository.load_authenticated_by_ids(invoice_ids, operation=operation)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load") from exc

    def invoice_page(
        self,
        *,
        limit: int,
        after: tuple[date, str] | None = None,
        issued_from: date | None = None,
        issued_to: date | None = None,
    ) -> tuple[tuple[date, str], ...]:
        """Return one page of ``(issue date, invoice id)`` pairs, newest first, from the index."""
        try:
            return self._repository.invoice_page(limit=limit, after=after, issued_from=issued_from, issued_to=issued_to)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load") from exc

    def invoice_ids_citing_transactions(self, transaction_ids: Sequence[str]) -> Mapping[str, tuple[str, ...]]:
        """Return, for each movement, the ids of the stored invoices that cite it, from their lookups."""
        try:
            return self._repository.invoice_ids_citing_transactions(transaction_ids)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load") from exc

    def invoice_ids_with_numbers(self, invoice_numbers: Sequence[str]) -> Mapping[str, tuple[str, ...]]:
        """Return, for each number, the ids of the stored invoices carrying exactly it, from their lookups."""
        try:
            return self._repository.invoice_ids_with_numbers(invoice_numbers)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load") from exc

    def invoice_ids_with_prefix(self, prefix: str) -> tuple[str, ...]:
        """Return the stored invoice ids starting with ``prefix``, from the index."""
        try:
            return self._repository.invoice_ids_with_prefix(prefix)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("invoice_catalogue_load") from exc


class TransactionCatalogueReadAdapter(TransactionCatalogueReader):
    """Translate the encrypted transaction repository to the application read port."""

    def __init__(self, *, repository: TransactionCatalogueRepository) -> None:
        """Bind an already-composed transaction repository."""
        self._repository = repository

    @property
    def bucket_id(self) -> str | None:
        """Return the bucket the wrapped repository reads."""
        return self._repository.bucket_id

    @override
    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Load only the named transactions while hiding persistence implementation errors."""
        try:
            return self._repository.load_by_ids(transaction_ids, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def load_fully_validated_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Re-validate the named transactions in full; a row full validation refuses keeps its own error."""
        try:
            return self._repository.load_fully_validated_by_ids(transaction_ids, operation=operation)
        except StoredTransactionDriftError:
            # The refusal is the answer a re-validation exists to give, not a storage failure to hide.
            raise
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def transaction_ids_in_window(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Read the ids in the window from the plain index while hiding persistence implementation errors."""
        try:
            return self._repository.transaction_ids_in_window(start, end, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_partition") from exc

    @override
    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the movements citing each invoice, by key, while hiding persistence implementation errors."""
        try:
            return self._repository.transaction_ids_citing_invoices(invoice_ids, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Partition the catalogue while hiding persistence implementation errors."""
        try:
            return self._repository.partition_by_date_range(start, end, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_partition") from exc

    @override
    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Read through the repository's :meth:`load_for_date_range` while hiding persistence implementation errors."""
        try:
            return self._repository.load_for_date_range(start, end, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Read through the repository's :meth:`load_dated_in_range` while hiding persistence implementation errors."""
        try:
            return self._repository.load_dated_in_range(start, end, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def dated_transaction_ids(
        self,
        kind: TransactionDateKind,
        start: date | None = None,
        end: date | None = None,
        *,
        operation: PinnedAuthorityOperation,
    ) -> Mapping[str, date]:
        """Read one kind of stated date while hiding persistence implementation errors."""
        try:
            return self._repository.dated_transaction_ids(kind, start, end, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Read the rows holding each reference while hiding persistence implementation errors."""
        try:
            return self._repository.transaction_ids_holding_evidence(references, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def transaction_ids_moving_amounts(
        self, amount_keys: Collection[str], *, operation: PinnedAuthorityOperation
    ) -> frozenset[str]:
        """Read the rows moving one of the amounts while hiding persistence implementation errors."""
        try:
            return self._repository.transaction_ids_moving_amounts(amount_keys, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def transaction_ids_in_split_groups(
        self, split_group_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Read the rows of each split or merge group while hiding persistence implementation errors."""
        try:
            return self._repository.transaction_ids_in_split_groups(split_group_ids, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
    def filed_day_counts(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> Mapping[date, int]:
        """Read through the repository's :meth:`filed_day_counts` while hiding persistence implementation errors."""
        try:
            return self._repository.filed_day_counts(start, end, operation=operation)
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc

    @override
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
        """Walk the repository's pages while hiding persistence implementation errors."""
        try:
            yield from self._repository.iter_filed_pages(
                page_size=page_size,
                start=start,
                end=end,
                descending=descending,
                fully_validated=fully_validated,
                operation=operation,
            )
        except (TransactionPersistenceError, StorageError, OSError) as exc:
            raise InvoiceCatalogueReadPersistenceError("transaction_catalogue_load") from exc


def build_invoice_catalogue_read_ports(
    *,
    bucket_id: str,
    objects: SecureObjectRepository | None = None,
    transaction_repository: TransactionCatalogueRepository | None = None,
) -> InvoiceCatalogueReadPorts:
    """Bind both encrypted catalogue repositories to one profile bucket.

    ``transaction_repository`` is the caller's ledger repository of the same
    bucket and store, so a row it already decoded is served again while its
    stored revision is unchanged; ``None`` opens one for these ports.

    Parameter types: ``objects``
    (:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`).
    """
    normalized_bucket_id = bucket_id.strip()
    objects = objects if objects is not None else secure_object_repository_for_bucket(normalized_bucket_id)
    return InvoiceCatalogueReadPorts(
        invoice_reader=InvoiceCatalogueReadAdapter(
            repository=InvoiceCatalogueRepository(bucket_id=normalized_bucket_id, objects=objects),
        ),
        transaction_reader=TransactionCatalogueReadAdapter(
            repository=transaction_repository
            if transaction_repository is not None
            else TransactionCatalogueRepository(bucket_id=normalized_bucket_id, objects=objects),
        ),
    )


__all__ = [
    "InvoiceCatalogueReadAdapter",
    "TransactionCatalogueReadAdapter",
    "build_invoice_catalogue_read_ports",
]
