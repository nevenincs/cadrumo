"""Per-calculation :class:`TransactionCatalogue` read-through caching."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING

from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.date_partition import OutOfWindowTransactionSummary
from ..aggregation.iva_transaction import IvaTransactionAdmissions
from ..ledger.kept_row_months import KeptRowSubjects
from ..ledger.month_results import KeepsMonthResults, MonthResultStore, month_results_of

if TYPE_CHECKING:
    from ...core.period import Period
    from ...domain.transactions.date_partition import LedgerDatePartition
    from ...domain.transactions.dates import TransactionDateKind
    from ...domain.transactions.models import Transaction, TransactionCatalogue
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
    from ..aggregation.invoice_iva_source import PeriodInvoiceIvaSide


class MemoizedTransactionCatalogueRepository:
    """Cache immutable catalogue reads across one source-mesh calculation.

    Multiple enrolled ledger resolvers share the same repository during one
    calculation. The wrapper loads each full catalogue or exact date window at
    most once while delegating writes directly to the authority repository.
    """

    __slots__ = (
        "_date_range_catalogues",
        "_dated_catalogues",
        "_dated_ids",
        "_id_catalogues",
        "_invoice_sides",
        "_partition_catalogues",
        "_repository",
        "iva_admissions",
        "row_subjects",
    )

    def __init__(self, repository: TransactionCatalogueRepositoryProtocol) -> None:
        """Wrap the repository and start with every catalogue view uncached."""
        self._repository = repository
        self.iva_admissions = IvaTransactionAdmissions()
        self.row_subjects = KeptRowSubjects()
        self._date_range_catalogues: dict[tuple[date, date], TransactionCatalogue] = {}
        self._id_catalogues: dict[tuple[str, ...], TransactionCatalogue] = {}
        self._partition_catalogues: dict[tuple[date, date], LedgerDatePartition] = {}
        self._dated_catalogues: dict[tuple[date, date], TransactionCatalogue] = {}
        self._dated_ids: dict[tuple[TransactionDateKind, date | None, date | None], Mapping[str, date]] = {}
        self._invoice_sides: dict[tuple[str, Period], tuple[tuple[object, ...], PeriodInvoiceIvaSide]] = {}

    def period_invoice_iva_side(
        self,
        bucket_id: str,
        period: Period,
        sources: tuple[object, ...],
        compute: Callable[[], PeriodInvoiceIvaSide],
    ) -> PeriodInvoiceIvaSide:
        """Return the invoice side ``compute`` makes of ``sources`` for the period, computing it at most once.

        The kept side is served only for the very rows, invoices and authority
        it was computed from, so a reader holding those of another read
        computes its own.
        """
        key = (bucket_id, period)
        kept = self._invoice_sides.get(key)
        if (
            kept is not None
            and len(kept[0]) == len(sources)
            and all(held is given for held, given in zip(kept[0], sources, strict=True))
        ):
            return kept[1]
        side = compute()
        self._invoice_sides[key] = (sources, side)
        return side

    def forget(self) -> None:
        """Drop every kept read and everything derived from one."""
        self._date_range_catalogues.clear()
        self._id_catalogues.clear()
        self._partition_catalogues.clear()
        self._dated_catalogues.clear()
        self._dated_ids.clear()
        self._invoice_sides.clear()
        self.iva_admissions.forget()
        self.row_subjects.forget()

    @property
    def bucket_id(self) -> str:
        """Return the wrapped repository's bound bucket id."""
        return self._repository.bucket_id

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        """Delegate the repository's cheap index-only existence read."""
        return self._repository.exists(operation=operation)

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
            # A dated window is decoded by the same addressed-row read as an id read, so its rows serve one.
            loaded = (
                *(partition.in_window for partition in self._partition_catalogues.values()),
                *self._dated_catalogues.values(),
            )
            for available_catalogue in loaded:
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

    def load_fully_validated_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Delegate the re-validation, which a cached ordinary read must never answer."""
        return self._repository.load_fully_validated_by_ids(transaction_ids, operation=operation)

    def transaction_ids_in_window(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Delegate the plain index read, which decrypts nothing worth keeping."""
        return self._repository.transaction_ids_in_window(start, end, operation=operation)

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

    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Load the rows dated in an exact window at most once."""
        key = (start, end)
        cached = self._dated_catalogues.get(key)
        if cached is None:
            cached = self._repository.load_dated_in_range(start, end, operation=operation)
            self._dated_catalogues[key] = cached
        return cached

    def dated_transaction_ids(
        self,
        kind: TransactionDateKind,
        start: date | None = None,
        end: date | None = None,
        *,
        operation: PinnedAuthorityOperation,
    ) -> Mapping[str, date]:
        """Read one kind of stated date over an exact window at most once."""
        key = (kind, start, end)
        cached = self._dated_ids.get(key)
        if cached is None:
            cached = self._repository.dated_transaction_ids(kind, start, end, operation=operation)
            self._dated_ids[key] = cached
        return cached

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Delegate the keyed lookup, which reads no row."""
        return self._repository.transaction_ids_citing_invoices(invoice_ids, operation=operation)

    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Delegate the keyed lookup, which reads no row."""
        return self._repository.transaction_ids_holding_evidence(references, operation=operation)

    def transaction_ids_moving_amounts(
        self, amount_keys: Collection[str], *, operation: PinnedAuthorityOperation
    ) -> frozenset[str]:
        """Delegate the keyed lookup, which reads no row."""
        return self._repository.transaction_ids_moving_amounts(amount_keys, operation=operation)

    def transaction_ids_in_split_groups(
        self, split_group_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Delegate the keyed lookup, which reads no row."""
        return self._repository.transaction_ids_in_split_groups(split_group_ids, operation=operation)

    def filed_day_counts(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> Mapping[date, int]:
        """Delegate the plain per-day counts, which read no row."""
        return self._repository.filed_day_counts(start, end, operation=operation)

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
        """Delegate a walk, whose pages a consumer does not keep."""
        return self._repository.iter_filed_pages(
            page_size=page_size,
            start=start,
            end=end,
            descending=descending,
            fully_validated=fully_validated,
            operation=operation,
        )

    def kept_month_results(self) -> MonthResultStore | None:
        """Return the wrapped repository's kept month results, when it reaches any."""
        return month_results_of(self._repository)

    def out_of_window_summary(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> OutOfWindowTransactionSummary | None:
        """Return what the window's partition says of the rows outside it, from the plain index where it can."""
        repository = self._repository
        if isinstance(repository, KeepsMonthResults):
            return repository.out_of_window_summary(start, end, operation=operation)
        partition = self.partition_by_date_range(start, end, operation=operation)
        return partition.out_of_window_summary or OutOfWindowTransactionSummary.from_index_entries(
            partition.out_of_window
        )

    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        """Delegate a :class:`TransactionCatalogue` write to the authority repository."""
        self._repository.save(catalogue, operation=operation)
        self.forget()


__all__ = ["MemoizedTransactionCatalogueRepository"]
