"""The keyed, dated and paged ledger reads, answered from rows a test double holds in memory.

A test double of the transaction reader states the rows it holds through
``load``; every bounded read of the reader contract that an index answers in
the stored ledger is derived here from those rows, by the same rule the
index rows are written by.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date

from ...calculations.registry.authority import PinnedAuthorityOperation
from ..amount_keys import movement_amount_key
from ..dates import (
    TransactionDateKind,
    transaction_dated_facts,
    transaction_eligible_date_span,
    transaction_filing_date,
)
from ..ledger_links import LedgerLinkSubject, ledger_link_of
from ..loaded_catalogue import catalogue_from_loaded_transactions
from ..models import Transaction, TransactionCatalogue


class InMemoryLedgerReads:
    """Derive the indexed reads from the whole catalogue a test double returns from ``load``."""

    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        """Return every row the double holds."""
        raise NotImplementedError

    def _filed(self, operation: PinnedAuthorityOperation) -> list[Transaction]:
        rows = self.load(operation=operation).values()
        return sorted(rows, key=lambda row: (transaction_filing_date(row), row.transaction_id))

    def load_fully_validated_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the named rows; a held row is a validated model, so re-validation finds what ``load`` holds."""
        named = set(transaction_ids)
        return catalogue_from_loaded_transactions(row for row in self._filed(operation) if row.transaction_id in named)

    def transaction_ids_in_window(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Return, in order, the ids of the rows whose eligible date span overlaps the window, as the stored index does."""

        def overlaps(row: Transaction) -> bool:
            first, last = transaction_eligible_date_span(row, authority=operation)
            return first <= end and last >= start

        return tuple(sorted(row.transaction_id for row in self._filed(operation) if overlaps(row)))

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the rows whose filing date lies in the window."""
        return catalogue_from_loaded_transactions(
            row for row in self._filed(operation) if start <= transaction_filing_date(row) <= end
        )

    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the rows whose eligible span or stated booked or accrual date touches the window."""

        def dated(row: Transaction) -> bool:
            first, last = transaction_eligible_date_span(row, authority=operation)
            return (first <= end and last >= start) or any(
                start <= day <= end for day in transaction_dated_facts(row).values()
            )

        return catalogue_from_loaded_transactions(row for row in self._filed(operation) if dated(row))

    def dated_transaction_ids(
        self,
        kind: TransactionDateKind,
        start: date | None = None,
        end: date | None = None,
        *,
        operation: PinnedAuthorityOperation,
    ) -> Mapping[str, date]:
        """Return the ``kind`` date of each row stating one, within the bounds given."""
        found: dict[str, date] = {}
        for row in self._filed(operation):
            day = transaction_dated_facts(row).get(kind)
            if day is not None and (start is None or day >= start) and (end is None or day <= end):
                found[row.transaction_id] = day
        return found

    def transaction_ids_with_prefix(self, prefix: str, *, operation: PinnedAuthorityOperation) -> tuple[str, ...]:
        """Return, in order, the held ids that start with ``prefix``, as the id index answers."""
        held = self.load(operation=operation).transactions
        return tuple(sorted(transaction_id for transaction_id in held if transaction_id.startswith(prefix)))

    def transaction_ids_superseding_prefix(
        self, prefix: str, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Return, in order, the held ids whose edit lineage carries a superseded id starting with ``prefix``."""
        return tuple(
            sorted(
                {
                    row.transaction_id
                    for row in self.load(operation=operation).transactions.values()
                    for entry in row.edit_lineage
                    if entry.previous_transaction_id != row.transaction_id
                    and entry.previous_transaction_id.startswith(prefix)
                }
            )
        )

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the rows citing each invoice."""
        rows = self._filed(operation)
        return {
            invoice_id: tuple(sorted(row.transaction_id for row in rows if row.invoice_id == invoice_id))
            for invoice_id in invoice_ids
        }

    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the rows holding each reference as purchase evidence or attachment."""
        rows = self._filed(operation)
        return {
            reference: tuple(
                sorted(
                    row.transaction_id
                    for row in rows
                    if reference in (row.purchase_invoice_evidence_id, *row.attachment_ids)
                )
            )
            for reference in references
        }

    def transaction_ids_moving_amounts(
        self, amount_keys: Collection[str], *, operation: PinnedAuthorityOperation
    ) -> frozenset[str]:
        """Return the rows whose amount key is one of ``amount_keys``."""
        asked = frozenset(amount_keys)
        return frozenset(row.transaction_id for row in self._filed(operation) if movement_amount_key(row) in asked)

    def transaction_ids_in_split_groups(
        self, split_group_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the rows of each split or merge group."""
        rows = self._filed(operation)
        return {
            group: tuple(
                sorted(
                    row.transaction_id
                    for row in rows
                    if row.split_lineage is not None and row.split_lineage.split_group_id == group
                )
            )
            for group in split_group_ids
        }

    def transaction_ids_linked_to(
        self, subject: LedgerLinkSubject, refs: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the rows linked to each reference of ``subject``."""
        rows = self._filed(operation)
        return {
            ref: tuple(sorted(row.transaction_id for row in rows if ledger_link_of(row) == (subject, ref)))
            for ref in refs
        }

    def filed_day_counts(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> Mapping[date, int]:
        """Return how many rows are filed on each day within the bounds given."""
        counts: dict[date, int] = {}
        for row in self._filed(operation):
            day = transaction_filing_date(row)
            if (start is None or day >= start) and (end is None or day <= end):
                counts[day] = counts.get(day, 0) + 1
        return counts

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
        """Yield the rows filed in the window, in filing-date then id order, ``page_size`` at a time."""
        rows = [row for row in self._filed(operation) if start <= transaction_filing_date(row) <= end]
        if descending:
            rows.reverse()
        for offset in range(0, len(rows), page_size):
            yield tuple(rows[offset : offset + page_size])
