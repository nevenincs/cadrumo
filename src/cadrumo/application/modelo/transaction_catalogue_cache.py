"""Per-calculation :class:`TransactionCatalogue` read-through caching."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import TYPE_CHECKING

from ...domain.calculations.registry.authority import PinnedAuthorityOperation

if TYPE_CHECKING:
    from ...domain.transactions.date_partition import LedgerDatePartition
    from ...domain.transactions.models import TransactionCatalogue
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol


class MemoizedTransactionCatalogueRepository:
    """Cache immutable catalogue reads across one source-mesh calculation.

    Multiple enrolled ledger resolvers share the same repository during one
    calculation. The wrapper loads each full catalogue or exact date window at
    most once while delegating writes directly to the authority repository.
    """

    __slots__ = ("_catalogue", "_date_range_catalogues", "_id_catalogues", "_partition_catalogues", "_repository")

    def __init__(self, repository: TransactionCatalogueRepositoryProtocol) -> None:
        """Wrap the repository and start with every catalogue view uncached."""
        self._repository = repository
        self._catalogue: TransactionCatalogue | None = None
        self._date_range_catalogues: dict[tuple[date, date], TransactionCatalogue] = {}
        self._id_catalogues: dict[tuple[str, ...], TransactionCatalogue] = {}
        self._partition_catalogues: dict[tuple[date, date], LedgerDatePartition] = {}

    @property
    def bucket_id(self) -> str:
        """Return the wrapped repository's bound bucket id."""
        return self._repository.bucket_id

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        """Delegate the repository's cheap index-only existence read."""
        return self._repository.exists(operation=operation)

    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        """Load the full catalogue from storage at most once."""
        if self._catalogue is None:
            self._catalogue = self._repository.load(operation=operation)
        return self._catalogue

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Load an exact date-window catalogue at most once."""
        key = (start, end)
        cached = self._date_range_catalogues.get(key)
        if cached is None:
            cached = self._repository.load_for_date_range(start, end, operation=operation)
            self._date_range_catalogues[key] = cached
        return cached

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Load one canonical contributor-id set at most once."""
        key = tuple(sorted(set(transaction_ids)))
        cached = self._id_catalogues.get(key)
        if cached is None:
            requested = set(key)
            for partition in self._partition_catalogues.values():
                available_catalogue = partition.in_window
                available = available_catalogue.transactions
                if requested.issubset(available):
                    # A full partition is already the canonical, validated
                    # immutable catalogue returned by the repository. Reusing
                    # it avoids rebuilding the same Pydantic mapping when the
                    # ledger snapshot anchor asks for all source ids after the
                    # aggregation has consumed that partition. Keep the
                    # validated projection for a genuine subset, whose shape
                    # and identity remain independent of the partition cache.
                    if requested == set(available):
                        cached = available_catalogue
                    else:
                        from ...domain.transactions.models import TransactionCatalogue

                        cached = TransactionCatalogue.from_transactions(
                            (available[transaction_id] for transaction_id in key), authority=operation
                        )
                    break
            if cached is None:
                cached = self._repository.load_by_ids(key, operation=operation)
            self._id_catalogues[key] = cached
        return cached

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Load an exact date-window partition at most once."""
        key = (start, end)
        cached = self._partition_catalogues.get(key)
        if cached is None:
            cached = self._repository.partition_by_date_range(start, end, operation=operation)
            self._partition_catalogues[key] = cached
        return cached

    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        """Delegate a :class:`TransactionCatalogue` write to the authority repository."""
        self._repository.save(catalogue, operation=operation)
        self._catalogue = None
        self._date_range_catalogues.clear()
        self._id_catalogues.clear()
        self._partition_catalogues.clear()


__all__ = ["MemoizedTransactionCatalogueRepository"]
