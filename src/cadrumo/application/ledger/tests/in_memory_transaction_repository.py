"""In-memory co-commit transaction port shared by ledger application tests."""

from __future__ import annotations

from collections.abc import Collection
from typing import override

from ....core.secure_object_write import SecureObjectWrite
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.import_fingerprints import StoredImportKeys
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...tests.ledger_partition_support import CatalogueTransactionRepository
from ...tests.parsed_ledger_row_support import stored_import_keys_holding
from ..persistence_ports import LedgerPersistenceConflictError
from ..protocols import TransactionCatalogueCoCommitWriterProtocol, TransactionInsertWriterProtocol
from .in_memory_plain_counts import InMemoryPlainCounts


class InMemoryTransactionRepository(
    InMemoryPlainCounts,
    CatalogueTransactionRepository,
    TransactionCatalogueCoCommitWriterProtocol,
    TransactionInsertWriterProtocol,
):
    """Hold one catalogue and honour guarded replacement against its current rows.

    Read-only callers keep ``permit_secure_object_writes`` off, so any attempt to
    co-commit secure objects through the port fails loudly. Write-path callers
    turn it on and the extra objects are discarded.
    """

    def __init__(
        self,
        *,
        bucket_id: str,
        catalogue: TransactionCatalogue,
        permit_secure_object_writes: bool = False,
    ) -> None:
        super().__init__(bucket_id=bucket_id, catalogue=catalogue)
        self._permit_secure_object_writes = permit_secure_object_writes

    def _refuse_unpermitted_writes(self, extra_writes: tuple[SecureObjectWrite, ...]) -> None:
        if extra_writes and not self._permit_secure_object_writes:
            raise AssertionError("this transaction fake does not support secure-object writes")

    @override
    def save_with_secure_object_writes(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        self._refuse_unpermitted_writes(extra_writes)
        self.save(catalogue, operation=operation)

    @override
    def replace_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        replacement: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        self._refuse_unpermitted_writes(extra_writes)
        if self._catalogue.get(current.transaction_id) != current:
            raise AssertionError("guarded replacement received a stale baseline")
        updated = dict(self._catalogue.transactions)
        updated.pop(current.transaction_id)
        updated[replacement.transaction_id] = replacement
        self._catalogue = TransactionCatalogue.from_transactions(updated.values(), authority=operation)

    @override
    def find_by_provider_transaction_id(
        self, provider_transaction_id: str, *, operation: PinnedAuthorityOperation
    ) -> Transaction | None:
        return next(
            (row for row in self._catalogue.values() if row.raw.provider_transaction_id == provider_transaction_id),
            None,
        )

    @override
    def stored_import_keys(
        self,
        transaction_ids: Collection[str],
        fingerprints: Collection[str],
        day_keys: Collection[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> StoredImportKeys:
        held = stored_import_keys_holding(self._catalogue.values())
        return StoredImportKeys(
            transaction_ids=held.transaction_ids & frozenset(transaction_ids),
            fingerprints=held.fingerprints & frozenset(fingerprints),
            day_keys=held.day_keys & frozenset(day_keys),
        )

    @override
    def insert_with_secure_object_writes(
        self,
        transactions: tuple[Transaction, ...],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        absent_provider_transaction_ids: tuple[str, ...] = (),
        absent_import_fingerprints: tuple[str, ...] = (),
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Add the rows, refusing the whole batch as the encrypted store does when one is already held."""
        self._refuse_unpermitted_writes(extra_writes)
        transaction_ids = [row.transaction_id for row in transactions]
        if len(set(transaction_ids)) != len(transaction_ids):
            raise LedgerPersistenceConflictError("a ledger insert names one transaction twice")
        if (
            any(self._catalogue.get(transaction_id) is not None for transaction_id in transaction_ids)
            or any(
                self.find_by_provider_transaction_id(provider_id, operation=operation) is not None
                for provider_id in absent_provider_transaction_ids
            )
            or stored_import_keys_holding(self._catalogue.values()).fingerprints & frozenset(absent_import_fingerprints)
        ):
            raise LedgerPersistenceConflictError("a transaction of this ledger insert is already stored")
        self._catalogue = TransactionCatalogue.from_transactions(
            (*self._catalogue.values(), *transactions), authority=operation
        )
