"""An export of every period built from what each month's rows were last written as.

Each movement's cells are kept per calendar month of filing dates, for the
language and cell form asked for, and read again only for a month one of
whose rows was written. A movement that names an invoice, or pays one, takes
cells from the invoices; those movements are read and written out at every
export with the invoices as they are now. The file is the one
:func:`~cadrumo.application.ledger.export_readable.readable_export_table`
gives for the same movements.

It works with :class:`Transaction` and :class:`Invoice`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Protocol

from ...core.external_constants import OutputLanguage
from ...core.hashing import content_hash_hex
from ...core.type_guards import is_str_keyed_dict
from ...domain.invoices.models import Invoice
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.enums import TransactionLifecycleState
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..export.tabular import TabularCell
from .export_readable import EXPORT_COLUMNS, export_row_cells, export_table, movement_converts
from .month_results import MonthResultStore, MonthStamp, current_month_results, month_span

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

#: Names what a kept month holds, so a change to it reads every kept month as stale.
_KEPT_FORM = "1"

#: One kept movement: filing date, id, whether it is active, converts to euros and names an invoice, and its cells.
type _KeptRow = tuple[date, str, bool, bool, bool, dict[str, TabularCell]]


class ExportRowsReader(Protocol):
    """The two ledger reads an export from kept months makes."""

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the rows filed in ``[start, end]``."""
        ...

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the named rows."""
        ...


def _stored_cell(cell: TabularCell) -> object:
    if isinstance(cell, Decimal):
        return {"n": str(cell)}
    if isinstance(cell, date):
        return {"d": cell.isoformat()}
    return cell


def _cell(stored: object) -> TabularCell:
    if isinstance(stored, str):
        return stored
    if is_str_keyed_dict(stored) and len(stored) == 1:
        if isinstance(figure := stored.get("n"), str):
            return Decimal(figure)
        if isinstance(day := stored.get("d"), str):
            return date.fromisoformat(day)
    raise ValueError("a kept export cell is neither text, a figure nor a date")


def _kept_rows(payload: bytes) -> tuple[_KeptRow, ...] | None:
    """Return the movements ``payload`` holds, or ``None`` when this code cannot read it."""
    try:
        rows: list[_KeptRow] = []
        for filed, transaction_id, active, converts, linked, cells in json.loads(payload):
            if not isinstance(transaction_id, str) or len(cells) != len(EXPORT_COLUMNS):
                return None
            rows.append(
                (
                    date.fromisoformat(filed),
                    transaction_id,
                    bool(active),
                    bool(converts),
                    bool(linked),
                    {column: _cell(stored) for column, stored in zip(EXPORT_COLUMNS, cells, strict=True)},
                )
            )
        return tuple(rows)
    except (ValueError, TypeError, InvalidOperation):
        return None


def _month_rows(
    month: str,
    *,
    repository: ExportRowsReader,
    own_account_labels: Mapping[str, str],
    language: OutputLanguage,
    typed: bool,
    operation: PinnedAuthorityOperation,
) -> tuple[_KeptRow, ...]:
    """Read the rows filed in ``month`` and write out each one's cells as a movement no invoice concerns."""
    start, end = month_span(month)
    rows = sorted(
        repository.load_for_date_range(start, end, operation=operation).values(),
        key=lambda row: (transaction_filing_date(row), row.transaction_id),
    )
    return tuple(
        (
            transaction_filing_date(row),
            row.transaction_id,
            row.lifecycle_state is TransactionLifecycleState.ACTIVE,
            movement_converts(row),
            row.invoice_id is not None,
            export_row_cells(
                row,
                invoices=dict[str, Invoice](),
                paid=(),
                own_account_labels=own_account_labels,
                language=language,
                typed=typed,
                authority=operation,
            ),
        )
        for row in rows
    )


def export_table_from_months(
    stamps: Mapping[str, MonthStamp],
    *,
    store: MonthResultStore,
    repository: ExportRowsReader,
    invoices: Mapping[str, Invoice],
    paid_invoices: Mapping[str, Sequence[Invoice]],
    own_account_labels: Mapping[str, str],
    language: OutputLanguage,
    include_inactive: bool,
    typed: bool,
    operation: PinnedAuthorityOperation,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict[str, TabularCell], ...]]:
    """Return the exported movements' ids in file order, the file's headings and its rows keyed by heading.

    Every month of ``stamps`` is taken from what is kept for it, or read and
    kept when nothing current is. The movements that name an invoice or pay
    one are read by id and written out with ``invoices`` and ``paid_invoices``.
    """
    derived: dict[str, tuple[_KeptRow, ...]] = {}

    def derive(month: str) -> bytes:
        derived[month] = _month_rows(
            month,
            repository=repository,
            own_account_labels=own_account_labels,
            language=language,
            typed=typed,
            operation=operation,
        )
        return json.dumps(
            [
                [
                    filed.isoformat(),
                    transaction_id,
                    active,
                    converts,
                    linked,
                    [_stored_cell(cells[column]) for column in EXPORT_COLUMNS],
                ]
                for filed, transaction_id, active, converts, linked, cells in derived[month]
            ],
            separators=(",", ":"),
        ).encode("utf-8")

    months = current_month_results(
        stamps,
        kind=f"export-{language.value}-{'typed' if typed else 'text'}",
        inputs=content_hash_hex(
            {
                "form": _KEPT_FORM,
                "columns": EXPORT_COLUMNS,
                "authority": operation.generation.logical_generation,
                "accounts": sorted(own_account_labels.items()),
            }
        ),
        store=store,
        derive=derive,
    )
    kept: list[_KeptRow] = []
    for month, payload in months.items():
        rows = derived.get(month) or _kept_rows(payload)
        if rows is None:
            # What is kept is derived; a record this code cannot read is read again from the rows.
            rows = _month_rows(
                month,
                repository=repository,
                own_account_labels=own_account_labels,
                language=language,
                typed=typed,
                operation=operation,
            )
        kept.extend(rows)
    with_invoices = repository.load_by_ids(
        sorted(row[1] for row in kept if row[4] or row[1] in paid_invoices), operation=operation
    )

    def as_now(row: _KeptRow) -> _KeptRow:
        movement: Transaction | None = with_invoices.get(row[1])
        if movement is None:
            return row
        return (
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            export_row_cells(
                movement,
                invoices=invoices,
                paid=paid_invoices.get(movement.transaction_id, ()),
                own_account_labels=own_account_labels,
                language=language,
                typed=typed,
                authority=operation,
            ),
        )

    exported = sorted((as_now(row) for row in kept if include_inactive or row[2]), key=lambda row: (row[0], row[1]))
    headings, rows = export_table(
        (row[5] for row in exported),
        language=language,
        include_inactive=include_inactive,
        converts=any(row[3] for row in exported),
    )
    return tuple(row[1] for row in exported), headings, rows


__all__ = ["ExportRowsReader", "export_table_from_months"]
