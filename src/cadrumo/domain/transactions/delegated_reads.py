"""Forwarding of the keyed and dated ledger reads by a wrapper of a transaction reader.

A wrapper that fences writes or keeps one pass's answers still offers every
bounded read of the reader it wraps. The reads that decrypt nothing, or whose
rows a consumer does not keep, are forwarded as they are; this is the one
place that forwarding is written.

It works with :class:`Transaction`, :class:`TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date
from typing import Protocol

from ..calculations.registry.authority import PinnedAuthorityOperation
from .dates import TransactionDateKind
from .models import Transaction, TransactionCatalogue

__all__ = ["DelegatedTransactionReads", "KeyedTransactionReads"]


class KeyedTransactionReads(Protocol):
    """The ledger reads answered from a date, a key or a page, as a transaction reader offers them."""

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
        """Return, in order, the ids of the rows whose eligible date span overlaps ``[start, end]``, decrypting none."""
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


class DelegatedTransactionReads:
    """Forward the keyed and dated reads to the reader a wrapper names as ``_keyed_reads``."""

    @property
    def _keyed_reads(self) -> KeyedTransactionReads:
        raise NotImplementedError

    def load_fully_validated_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Re-validate the named transactions in the wrapped reader; a re-validation is never answered from a pass."""
        return self._keyed_reads.load_fully_validated_by_ids(transaction_ids, operation=operation)

    def transaction_ids_in_window(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Read the ids in the window from the wrapped reader's index."""
        return self._keyed_reads.transaction_ids_in_window(start, end, operation=operation)

    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Read the transactions dated in the window from the wrapped reader."""
        return self._keyed_reads.load_dated_in_range(start, end, operation=operation)

    def dated_transaction_ids(
        self,
        kind: TransactionDateKind,
        start: date | None = None,
        end: date | None = None,
        *,
        operation: PinnedAuthorityOperation,
    ) -> Mapping[str, date]:
        """Read one kind of stated date from the wrapped reader."""
        return self._keyed_reads.dated_transaction_ids(kind, start, end, operation=operation)

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Look up the transactions citing each invoice in the wrapped reader."""
        return self._keyed_reads.transaction_ids_citing_invoices(invoice_ids, operation=operation)

    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Look up the transactions holding each reference in the wrapped reader."""
        return self._keyed_reads.transaction_ids_holding_evidence(references, operation=operation)

    def transaction_ids_moving_amounts(
        self, amount_keys: Collection[str], *, operation: PinnedAuthorityOperation
    ) -> frozenset[str]:
        """Look up the rows moving one of the amounts in the wrapped reader."""
        return self._keyed_reads.transaction_ids_moving_amounts(amount_keys, operation=operation)

    def transaction_ids_in_split_groups(
        self, split_group_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Look up the rows of each split or merge group in the wrapped reader."""
        return self._keyed_reads.transaction_ids_in_split_groups(split_group_ids, operation=operation)

    def filed_day_counts(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> Mapping[date, int]:
        """Read the per-day counts from the wrapped reader."""
        return self._keyed_reads.filed_day_counts(start, end, operation=operation)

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
        """Walk the wrapped reader's pages."""
        return self._keyed_reads.iter_filed_pages(
            page_size=page_size,
            start=start,
            end=end,
            descending=descending,
            fully_validated=fully_validated,
            operation=operation,
        )
