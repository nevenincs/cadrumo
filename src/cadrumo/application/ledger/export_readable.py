"""The ledger export file: the grid's columns, worded for the person who reads it.

The file is read by people. Its headings are the
ledger grid's column names, each stored token is said by the word the grid
shows for it, dates and figures are written as the window writes them in the
requested language, and the linked invoice is named by its series and number
with the counterparty's NIF where that invoice states one. It carries no
internal identifier: no profile, movement, invoice, attachment or evidence id,
and nothing about which command or actor stored a row.

A movement that pays invoices takes its IVA columns from them, because the
invoice is the IVA source a 303 declares from and the movement is its payment
evidence: the IVA category and the counterparty's country the invoices
declare, the rate their lines carry at their devengo date, and the base and
cuota in euros. A cell is filled only where it says one thing true of that
movement: the category, country and rate where every invoice agrees, the base
and cuota only where the movement alone pays each invoice and every line has
the one rate, so summing the column never counts an invoice twice nor merges
two rates. Otherwise the cell is blank. Such a movement's own figures are not
written, since no calculation reads them.

A token the catalogue has no word for is written as the token itself, never as
a guess, so an unworded value stays visible rather than blank. A value the
movement does not state, such as a counterparty its invoice does not name
either, is a blank cell, as every missing value is.

A movement bound to an own account names it by the account's label and masked
number, never by its whole number or its identity; a movement bound to none has
a blank account cell.

A text cell a spreadsheet program would read as a formula, because it starts
with ``=``, ``+``, ``-``, ``@``, a tab or a carriage return, is written with a
leading apostrophe in a text file and with the cell's hidden quote prefix in a
workbook, so a description such as ``-`` or ``=SUM(A1)`` is never evaluated.
Removing one leading apostrophe gives the stored text back. A plain number such
as ``-12.50`` keeps no mark.

The EUR value column appears only when some movement is in another currency;
it then holds every row's figure in euros, a euro movement's own amount
included, so the column sums.

A workbook takes figures as numbers and dates as dates, so a spreadsheet sums
and sorts them; the workbook's spreadsheet shows them in its own language.
Text files write them in the requested language's marks.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from ...core.external_constants import DEFAULT_CURRENCY, OutputLanguage
from ...core.i18n.render import lookup_translation, tr
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.invoices.enums import iva_rate_percentage
from ...domain.invoices.models import Invoice
from ...domain.transactions.enums import takes_business_share
from ...domain.transactions.models import Transaction
from ..aggregation.invoice_devengo import resolve_invoice_devengo
from ..export.tabular import TabularCell
from ..modelo.edit_value_grammar import ModeloEditRatioUnit
from ..modelo.value_presentation import date_words, format_casilla_value, money_figure

#: Each column and the catalogue key of its heading, in file order. The
#: headings are the grid's own column and field names, so the file and the
#: window name a column the same way. The operation and Renta accrual dates
#: are written only where the movement states them.
_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("date", "desktop.ledger.column.date"),
    ("description", "desktop.ledger.column.description"),
    ("account", "desktop.ledger.column.account"),
    ("counterparty", "desktop.ledger.column.counterparty"),
    ("tax_id", "desktop.ledger.export.tsv.tax_id"),
    ("counterparty_country", "desktop.ledger.field.counterparty_country"),
    ("source_jurisdiction", "desktop.ledger.inspector.source_jurisdiction"),
    ("direction", "desktop.ledger.column.direction"),
    ("amount", "desktop.ledger.column.amount"),
    ("currency", "desktop.ledger.export.tsv.currency"),
    ("eur", "desktop.ledger.column.eur"),
    ("classification", "desktop.ledger.column.classification"),
    ("category", "desktop.ledger.column.category"),
    ("irpf_category", "desktop.ledger.column.irpf_category"),
    ("iva_category", "desktop.ledger.column.iva_category"),
    ("taxable_base", "desktop.ledger.column.taxable_base"),
    ("iva_rate", "desktop.ledger.column.iva_rate"),
    ("iva_amount", "desktop.ledger.column.iva_amount"),
    ("invoice", "desktop.ledger.column.invoice"),
    ("operation_date", "desktop.ledger.field.operation_date"),
    ("accrual_date", "desktop.ledger.field.accrual_date"),
    ("lifecycle", "desktop.ledger.column.lifecycle"),
    ("notes", "desktop.ledger.column.notes"),
)
#: Only an export that takes archived, set-aside or split movements says each
#: row's state; otherwise every row is active and the column says nothing.
_LIFECYCLE_COLUMN: Final[str] = "lifecycle"
#: Only an export with a movement in another currency has a figure to convert.
_EUR_COLUMN: Final[str] = "eur"
_MIXED_SHARE_LOCALE_KEY: Final[str] = "desktop.ledger.classification.mixed_share"
_SHEET_LOCALE_KEY: Final[str] = "desktop.ledger.section.movements"


def readable_export_table(
    transactions: tuple[Transaction, ...],
    *,
    invoices: Mapping[str, Invoice],
    paid_invoices: Mapping[str, Sequence[Invoice]],
    own_account_labels: Mapping[str, str],
    language: OutputLanguage,
    include_inactive: bool,
    typed: bool,
    authority: GovernedFactSource,
) -> tuple[tuple[str, ...], tuple[dict[str, TabularCell], ...]]:
    """Return the file's headings and one row per movement, keyed by heading.

    ``invoices`` is the profile's invoice catalogue by id; a movement linked to
    an invoice the catalogue does not hold names none. ``paid_invoices`` maps
    each movement that is an invoice's payment to the invoices it pays, each
    with every movement that pays it. ``own_account_labels`` names each
    registered own account distinctly, the only way the file names one; a
    movement bound to none has a blank account cell. ``typed`` keeps figures
    as numbers and dates as dates, for a workbook; otherwise both are written
    in ``language``.
    """
    cells = tuple(
        export_row_cells(
            transaction,
            invoices=invoices,
            paid=paid_invoices.get(transaction.transaction_id, ()),
            own_account_labels=own_account_labels,
            language=language,
            typed=typed,
            authority=authority,
        )
        for transaction in transactions
    )
    return export_table(
        cells,
        language=language,
        include_inactive=include_inactive,
        converts=any(movement_converts(transaction) for transaction in transactions),
    )


def movement_converts(transaction: Transaction) -> bool:
    """Whether a movement is in another currency than the euro, which gives the file its euro column."""
    return transaction.raw.currency != DEFAULT_CURRENCY


def export_table(
    cells: Iterable[Mapping[str, TabularCell]], *, language: OutputLanguage, include_inactive: bool, converts: bool
) -> tuple[tuple[str, ...], tuple[dict[str, TabularCell], ...]]:
    """Return the file's headings and its rows keyed by heading, from each movement's cells by column.

    ``cells`` holds, per movement, what :func:`export_row_cells` returns.
    ``converts`` states whether any movement of the file converts to euros.
    """
    columns = tuple(
        (column, key)
        for column, key in _COLUMNS
        if (include_inactive or column != _LIFECYCLE_COLUMN) and (converts or column != _EUR_COLUMN)
    )
    headings = tuple(tr(key, locale=language.value) for _, key in columns)
    return headings, tuple(
        {heading: row[column] for (column, _), heading in zip(columns, headings, strict=True)} for row in cells
    )


def readable_sheet_title(language: OutputLanguage) -> str:
    """The workbook sheet's name: the grid's name for the movements."""
    return tr(_SHEET_LOCALE_KEY, locale=language.value)


@dataclass(frozen=True, slots=True)
class _IvaFacts:
    """A movement's IVA columns, each ``None`` where nothing true can be written."""

    category: str | None
    country: str | None
    rate: Decimal | None
    base: Decimal | None
    cuota: Decimal | None


def _own_iva_facts(transaction: Transaction) -> _IvaFacts:
    return _IvaFacts(
        category=transaction.iva_category.value if transaction.iva_category is not None else None,
        country=transaction.counterparty_country,
        rate=transaction.iva_rate,
        base=transaction.taxable_base,
        cuota=transaction.iva_amount,
    )


def _only[T](values: Sequence[T | None]) -> T | None:
    """The one value every entry states, or ``None`` when one is missing or two differ."""
    if not values or any(value is None for value in values):
        return None
    distinct = set(values)
    return next(iter(distinct)) if len(distinct) == 1 else None


def _paid_iva_facts(transaction_id: str, paid: Sequence[Invoice], *, authority: GovernedFactSource) -> _IvaFacts:
    """The IVA of the invoices a movement pays, as the 303 reads their lines."""
    lines = tuple(
        (invoice, line, resolve_invoice_devengo(invoice).devengo_date) for invoice in paid for line in invoice.lines
    )
    rate = _only([iva_rate_percentage(line.iva_rate, devengo, authority=authority) for _, line, devengo in lines])
    bases = [invoice.line_amount_eur(line.subtotal) for invoice, line, _ in lines]
    cuotas = [invoice.line_amount_eur(line.iva_amount) for invoice, line, _ in lines]
    sole_payment = all(invoice.linked_transaction_ids == (transaction_id,) for invoice in paid)
    sums = sole_payment and rate is not None
    return _IvaFacts(
        category=_only([invoice.iva_category.value if invoice.iva_category is not None else None for invoice in paid]),
        country=_only([invoice.counterparty_country for invoice in paid]),
        rate=rate,
        base=_total(bases) if sums else None,
        cuota=_total(cuotas) if sums else None,
    )


def _total(amounts: Sequence[Decimal | None]) -> Decimal | None:
    if any(amount is None for amount in amounts):
        return None
    return sum((amount for amount in amounts if amount is not None), Decimal("0"))


def export_row_cells(
    transaction: Transaction,
    *,
    invoices: Mapping[str, Invoice],
    paid: Sequence[Invoice],
    own_account_labels: Mapping[str, str],
    language: OutputLanguage,
    typed: bool,
    authority: GovernedFactSource,
) -> dict[str, TabularCell]:
    """Return one movement's cells by column, every column of the file among them.

    A movement that names no invoice and pays none reads neither ``invoices``
    nor ``paid`` nor ``authority``.
    """
    raw = transaction.raw
    iva = (
        _paid_iva_facts(transaction.transaction_id, paid, authority=authority) if paid else _own_iva_facts(transaction)
    )
    invoice = invoices.get(transaction.invoice_id) if transaction.invoice_id is not None else None
    counterparty = raw.display_counterparty or (invoice.counterparty_name if invoice is not None else "")

    def money(value: Decimal | None) -> TabularCell:
        if typed and value is not None:
            return value
        return "" if value is None else money_figure(value, language)

    def day(value: date | None) -> TabularCell:
        if value is None:
            return ""
        return value if typed else date_words(value, language)

    return {
        "date": day(raw.value_date or raw.booked_date),
        "description": raw.description,
        "account": "" if transaction.own_account_id is None else own_account_labels.get(transaction.own_account_id, ""),
        "counterparty": counterparty,
        "tax_id": (invoice.counterparty_tax_id or "") if invoice is not None else "",
        "counterparty_country": iva.country or "",
        "source_jurisdiction": transaction.source_jurisdiction or "",
        "direction": _word("desktop.ledger.direction.", transaction.direction.value.lower(), language),
        "amount": money(raw.amount),
        "currency": raw.currency,
        "eur": money(raw.amount if raw.currency == DEFAULT_CURRENCY else transaction.value_in_eur),
        "classification": _classification(transaction, language),
        "category": _word("desktop.ledger.category.", transaction.category_id, language),
        "irpf_category": _word("desktop.ledger.irpf_category.", transaction.irpf_category, language),
        "iva_category": _word("desktop.ledger.iva_category.", iva.category, language),
        "taxable_base": money(iva.base),
        "iva_rate": _fraction_as_percent(iva.rate, language),
        "iva_amount": money(iva.cuota),
        "invoice": _invoice_name(invoice),
        "operation_date": day(transaction.operation_date),
        "accrual_date": day(transaction.accrual_date),
        "lifecycle": _word("desktop.ledger.lifecycle.", transaction.lifecycle_state.value.lower(), language),
        "notes": transaction.notes,
    }


def _word(prefix: str, token: str | None, language: OutputLanguage) -> str:
    """The grid's word for a stored token, or the token itself when the catalogue has none."""
    if token is None or token == "":
        return ""
    return lookup_translation(f"{prefix}{token}", locale=language.value) or token


def _classification(transaction: Transaction, language: OutputLanguage) -> str:
    """Say the classification as the grid does, with the business share where the classification takes one."""
    classification = transaction.business_classification
    share = transaction.business_pct
    if takes_business_share(classification) and share is not None:
        return tr(_MIXED_SHARE_LOCALE_KEY, locale=language.value, share=_fraction_as_percent(share, language))
    return _word("desktop.ledger.classification.", classification.value.lower(), language)


def _fraction_as_percent(value: Decimal | None, language: OutputLanguage) -> str:
    if value is None:
        return ""
    return format_casilla_value(value, data_type="ratio", language=language, ratio_unit=ModeloEditRatioUnit.FRACTION)


def _invoice_name(invoice: Invoice | None) -> str:
    """An invoice by its series and number, the series left out where the number already starts with it."""
    if invoice is None:
        return ""
    series = invoice.series
    if series is not None and not invoice.invoice_number.startswith(series):
        return f"{series} {invoice.invoice_number}"
    return invoice.invoice_number


EXPORT_COLUMNS: Final[tuple[str, ...]] = tuple(column for column, _ in _COLUMNS)
"""Every column a movement's cells are keyed by, in the file's order."""

__all__ = [
    "EXPORT_COLUMNS",
    "export_row_cells",
    "export_table",
    "movement_converts",
    "readable_export_table",
    "readable_sheet_title",
]
