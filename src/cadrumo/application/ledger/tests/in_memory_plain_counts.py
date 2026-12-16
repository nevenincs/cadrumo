"""The ledger's plain counts, date page and facet page for a test double that holds its rows in memory.

A stored ledger answers its counts, money totals, newest page and facet page from indexes
kept beside its encrypted rows. A double that holds a catalogue derives the same
answers from the rows its own ``load`` returns, by the rules the store writes
those indexes with.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.dates import transaction_filing_date
from ....domain.transactions.enums import TransactionLifecycleState
from ....domain.transactions.facets import TransactionFacet, transaction_facets
from ....domain.transactions.models import Transaction
from ....domain.transactions.state_tally import TransactionStateKey, tally_transaction_states
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...aggregation.ledger_filing_snapshot import row_fingerprint
from ..business_money import MonthTotals, business_money_contribution


class InMemoryPlainCounts(InMemoryLedgerReads):
    """Answer the tally, month totals, date page and facet page from the rows the subclass's ``load`` returns."""

    def _filed_between(
        self, start: date | None, end: date | None, operation: PinnedAuthorityOperation
    ) -> list[Transaction]:
        return [
            row
            for row in self._filed(operation)
            if (start is None or start <= transaction_filing_date(row))
            and (end is None or transaction_filing_date(row) <= end)
        ]

    def state_tally(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> dict[TransactionStateKey, int]:
        """Count the rows filed in the window by their plain states."""
        return tally_transaction_states(self._filed_between(start, end, operation))

    def tallied_filing_years(
        self, lifecycle_state: TransactionLifecycleState, *, operation: PinnedAuthorityOperation
    ) -> tuple[int, ...]:
        """Return the filing years of the rows in ``lifecycle_state``, ascending."""
        return tuple(
            sorted(
                {
                    transaction_filing_date(row).year
                    for row in self._filed(operation)
                    if row.lifecycle_state is lifecycle_state
                }
            )
        )

    def month_totals(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> MonthTotals:
        """Return the money totals and fingerprints of the rows filed in the window."""
        rows = self._filed_between(start, end, operation)
        contributions = [business_money_contribution(row) for row in rows]
        return MonthTotals(
            income=sum((item.income for item in contributions), Decimal(0)),
            expense=sum((item.expense for item in contributions), Decimal(0)),
            unconverted_count=sum(1 for item in contributions if item.unconverted),
            row_count=len(rows),
            fingerprints={row.transaction_id: row_fingerprint(row) for row in rows},
        )

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Return the rows a window can concern; the rows outside it are not reported."""
        return LedgerDatePartition(
            in_window=self.load_dated_in_range(start, end, operation=operation), index_complete=True
        )

    def load_date_page(
        self,
        start: date,
        end: date,
        *,
        descending: bool,
        after: tuple[date, str] | None,
        limit: int,
        operation: PinnedAuthorityOperation,
    ) -> tuple[tuple[Transaction, ...], int]:
        """Return up to ``limit`` rows of the window after ``after``, and the window's row count."""
        rows = sorted(self._filed_between(start, end, operation), key=lambda row: row.transaction_id)
        rows.sort(key=transaction_filing_date, reverse=descending)
        if after is not None:
            positions = [(transaction_filing_date(row), row.transaction_id) for row in rows]
            rows = rows[positions.index(after) + 1 :] if after in positions else rows
        return tuple(rows[:limit]), len(self._filed_between(start, end, operation))

    def load_facet_page(
        self,
        start: date,
        end: date,
        *,
        facets: Sequence[tuple[TransactionFacet, str | None]],
        descending: bool,
        after: tuple[date, str] | None,
        limit: int,
        among: frozenset[str] | None = None,
        operation: PinnedAuthorityOperation,
    ) -> tuple[tuple[Transaction, ...], int]:
        """Return up to ``limit`` rows of the window carrying every facet after ``after``, and the selection's count.

        Rows are ordered by filing date (descending when asked) and then by id,
        and ``after`` keeps the rows strictly past that position, as the keyed
        facet rows order and resume a page.

        Raises:
            ValueError: Neither a facet nor ``among`` narrows the page.
        """
        if not facets and among is None:
            raise ValueError("a facet page names at least one facet")
        selected = sorted(
            (
                row
                for row in self._filed_between(start, end, operation)
                if (among is None or row.transaction_id in among)
                and all(transaction_facets(row)[facet] == value for facet, value in facets)
            ),
            key=lambda row: row.transaction_id,
        )
        selected.sort(key=transaction_filing_date, reverse=descending)
        page = selected
        if after is not None:
            after_date, after_id = after
            page = [
                row
                for row in selected
                if (
                    transaction_filing_date(row) < after_date
                    if descending
                    else transaction_filing_date(row) > after_date
                )
                or (transaction_filing_date(row) == after_date and row.transaction_id > after_id)
            ]
        return tuple(page[: max(0, limit)]), len(selected)
