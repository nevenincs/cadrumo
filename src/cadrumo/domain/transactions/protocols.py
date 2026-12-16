"""Domain-level repository Protocol for the transaction catalogue.

Application-layer code that persists or loads the :class:`TransactionCatalogue`
depends on :class:`TransactionCatalogueRepositoryProtocol`, not on the concrete
adapter-backed :class:`TransactionCatalogueRepository`. This keeps the domain
layer free of adapter imports while still providing a typed port surface.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date
from typing import Protocol, runtime_checkable

from ..calculations.registry.authority import PinnedAuthorityOperation
from .date_partition import LedgerDatePartition
from .dates import TransactionDateKind
from .models import Transaction, TransactionCatalogue


@runtime_checkable
class TransactionCatalogueRepositoryProtocol(Protocol):
    """Narrow domain-facing repository contract for the transaction catalogue.

    Every read names the rows it concerns: a set of ids, a date window, a
    keyed fact or one page of a walk. No read returns the whole ledger, so
    the cost of an operation follows the rows it concerns and never the rows
    the profile holds. The concrete secure-object-backed implementation is
    :class:`TransactionCatalogueRepository`.
    """

    @property
    def bucket_id(self) -> str:
        """Return the profile bucket id this repository is bound to."""
        ...

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        """Return whether this bucket's transaction catalogue has been persisted."""
        ...

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the persisted catalogue filtered to ``[start, end]`` inclusive.

        Implementations MAY use a non-sensitive routing index to select
        candidate rows before decrypting, but MUST always return exactly the
        stored rows whose filing date lies in the window.

        Args:
            start: Inclusive lower bound of the filing-date window.
            end: Inclusive upper bound of the filing-date window.
            operation: The pinned authority operation the caller holds.
        """
        ...

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return only the encrypted rows addressed by ``transaction_ids``.

        Missing identifiers are omitted, while every returned row still
        passes schema and addressed-row identity validation.
        """
        ...

    def load_fully_validated_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the named rows with every admission check re-run on each, as the fully validated walk does.

        Missing identifiers are omitted; a stored row the ordinary read
        accepts but full validation refuses raises the walk's error.
        """
        ...

    def transaction_ids_in_window(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Return, in order, the ids of the rows :meth:`partition_by_date_range` puts in the window, decrypting none.

        The ids are exactly those of that partition's in-window half: the rows
        whose eligible date span overlaps ``[start, end]``.
        """
        ...

    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the transactions any of whose dates lies in ``[start, end]`` inclusive.

        The dates are the filing date, the IVA eligible span, the booked date
        and a stated accrual date. A reader with its own date rule applies it
        to these rows; no row that rule could place in the window is missing.
        """
        ...

    def dated_transaction_ids(
        self,
        kind: TransactionDateKind,
        start: date | None = None,
        end: date | None = None,
        *,
        operation: PinnedAuthorityOperation,
    ) -> Mapping[str, date]:
        """Return the ``kind`` date of each transaction stating one, within ``[start, end]`` when given."""
        ...

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``invoice_ids``, the ids of the transactions that cite it."""
        ...

    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``references``, the ids of the transactions holding it as evidence or attachment."""
        ...

    def transaction_ids_moving_amounts(
        self, amount_keys: Collection[str], *, operation: PinnedAuthorityOperation
    ) -> frozenset[str]:
        """Return the ids of the transactions carrying one of ``amount_keys``, the keys of the amount a row moves."""
        ...

    def transaction_ids_in_split_groups(
        self, split_group_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``split_group_ids``, the ids of the rows a split or merge put in that group."""
        ...

    def filed_day_counts(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> Mapping[date, int]:
        """Return how many transactions are filed on each day of ``[start, end]``, reading none of them."""
        ...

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
        """Yield the transactions filed in ``[start, end]`` in filing-date then id order, ``page_size`` at a time."""
        ...

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Split the persisted catalogue into an in-window half and an out-of-window remainder.

        Implementations MAY use a non-sensitive routing index to decide the
        split without decrypting the out-of-window half, but MUST always
        return every stored row whose eligible date span overlaps the window
        as the in-window half. They MUST also represent every remaining
        catalogue transaction (regardless of any other field) either as
        row-level out-of-window index entries during migration or as the compact
        count/date-span summary -- never silently omit one from either half.
        Summary payloads must carry only
        plaintext date-index facts, never decrypted transaction fields.

        Args:
            start: Inclusive lower bound of the filing-date window.
            end: Inclusive upper bound of the filing-date window.
            operation: The pinned authority operation the caller holds.
        """
        ...

    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        """Persist ``catalogue`` in the encrypted database object store.

        Args:
            catalogue: The :class:`TransactionCatalogue` to persist.
            operation: The pinned authority operation the caller holds.
        """
        ...


__all__ = ["TransactionCatalogueRepositoryProtocol"]
