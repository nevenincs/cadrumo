"""In-memory co-commit transaction port shared by ledger application tests."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import override

from ....core.secure_object_write import SecureObjectWrite
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.errors import TransactionValidationError
from ....domain.transactions.import_fingerprints import StoredImportKeys
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...tests.ledger_partition_support import CatalogueTransactionRepository
from ...tests.parsed_ledger_row_support import stored_import_keys_holding
from ..persistence_ports import LedgerPersistenceConflictError
from ..protocols import (
    TransactionCatalogueCoCommitWriterProtocol,
    TransactionInsertWriterProtocol,
    TransactionRowWriterProtocol,
)
from .in_memory_plain_counts import InMemoryPlainCounts


class InMemoryKeyedRowWrites(InMemoryLedgerReads):
    """Add, replace and remove named rows as the stored ledger does, through the double's whole-catalogue write.

    A double states its rows through ``load`` and commits a changed catalogue
    with its related objects through ``save_with_secure_object_writes``; each
    keyed write here refuses what the encrypted store refuses and then commits
    the whole changed catalogue through :meth:`commit_keyed_rows`, so the
    double's own write rules (its revision, its event co-commit) still apply.
    """

    def save_with_secure_object_writes(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Commit ``catalogue`` with ``extra_writes``, as the double's whole-catalogue write does."""
        raise NotImplementedError

    def commit_keyed_rows(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Commit the catalogue a keyed write leaves; a double whose writes are revision-guarded commits it so."""
        self.save_with_secure_object_writes(catalogue, extra_writes, operation=operation)

    def find_by_provider_transaction_id(
        self, provider_transaction_id: str, *, operation: PinnedAuthorityOperation
    ) -> Transaction | None:
        """Return the held row carrying ``provider_transaction_id``, if any."""
        return next(
            (
                row
                for row in self.load(operation=operation).values()
                if row.raw.provider_transaction_id == provider_transaction_id
            ),
            None,
        )

    def stored_import_keys(
        self,
        transaction_ids: Collection[str],
        fingerprints: Collection[str],
        day_keys: Collection[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> StoredImportKeys:
        """Return the ones among the asked keys that a held row carries."""
        held = stored_import_keys_holding(self.load(operation=operation).values())
        return StoredImportKeys(
            transaction_ids=held.transaction_ids & frozenset(transaction_ids),
            fingerprints=held.fingerprints & frozenset(fingerprints),
            day_keys={key: held.day_keys[key] for key in day_keys if key in held.day_keys},
        )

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
        """Add the rows, refusing the whole batch as the encrypted store does when one is already held."""
        held = self.load(operation=operation)
        transaction_ids = [row.transaction_id for row in transactions]
        if len(set(transaction_ids)) != len(transaction_ids):
            raise LedgerPersistenceConflictError("a ledger insert names one transaction twice")
        if (
            any(held.get(transaction_id) is not None for transaction_id in transaction_ids)
            or any(
                self.find_by_provider_transaction_id(provider_id, operation=operation) is not None
                for provider_id in absent_provider_transaction_ids
            )
            or stored_import_keys_holding(held.values()).fingerprints & frozenset(absent_import_fingerprints)
        ):
            raise LedgerPersistenceConflictError("a transaction of this ledger insert is already stored")
        self.commit_keyed_rows(
            TransactionCatalogue.from_transactions((*held.values(), *transactions), authority=operation),
            extra_writes,
            operation=operation,
        )

    def replace_link_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        replacement: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Replace one opened row whose invoice association changes, keeping its identity, as the store does."""
        if replacement.transaction_id != current.transaction_id:
            raise TransactionValidationError("an invoice association change cannot change the transaction identity")
        self.replace_rows_if_current_with_secure_object_writes(
            (current,), (replacement,), extra_writes, operation=operation
        )

    def replace_rows_if_current_with_secure_object_writes(
        self,
        opened: Sequence[Transaction],
        written: Sequence[Transaction],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Make the held rows of ``opened`` those of ``written``, refusing the unit as the store does."""
        held = self.load(operation=operation)
        opened_ids = {row.transaction_id for row in opened}
        written_rows = {row.transaction_id: row for row in written}
        if len(opened_ids) != len(opened) or len(written_rows) != len(written):
            raise ValueError("a row may be opened or written once in one unit")
        for row in opened:
            stored = held.get(row.transaction_id)
            if stored is None:
                raise LedgerPersistenceConflictError("opened transaction no longer exists")
            if stored != row:
                raise LedgerPersistenceConflictError("transaction changed since it was opened")
        rows = {
            transaction_id: row for transaction_id, row in held.transactions.items() if transaction_id not in opened_ids
        }
        for transaction_id, row in written_rows.items():
            if transaction_id in rows:
                raise LedgerPersistenceConflictError("transaction membership changed during edit")
            rows[transaction_id] = row
        self.commit_keyed_rows(
            TransactionCatalogue.from_transactions(rows.values(), authority=operation),
            extra_writes,
            operation=operation,
        )

    def remove_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Remove one opened row, refusing a changed or absent one as the store does."""
        self.replace_rows_if_current_with_secure_object_writes((current,), (), extra_writes, operation=operation)


class InMemoryTransactionRepository(
    InMemoryPlainCounts,
    InMemoryKeyedRowWrites,
    CatalogueTransactionRepository,
    TransactionCatalogueCoCommitWriterProtocol,
    TransactionInsertWriterProtocol,
    TransactionRowWriterProtocol,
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
