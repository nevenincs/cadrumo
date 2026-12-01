"""The ledger export file: the grid's columns, worded for the person and anyone they give it to.

The file is read by people, such as the person's gestor. Its headings are the
ledger grid's column names, each stored token is said by the word the grid
shows for it, dates and figures are written as the window writes them in the
requested language, and the linked invoice is named by its series and number
with the counterparty's NIF where that invoice states one. It carries no
internal identifier: no profile, movement, invoice, attachment or evidence id,
and nothing about which command or actor stored a row.

A token the catalogue has no word for is written as the token itself, never as
a guess, so an unworded value stays visible rather than blank. A value the
movement does not state, such as a counterparty its invoice does not name
either, is a blank cell, as every missing value is.

The EUR value column appears only when some movement is in another currency;
it then holds every row's figure in euros, a euro movement's own amount
included, so the column sums.

A workbook takes figures as numbers and dates as dates, so a spreadsheet sums
and sorts them; the workbook's spreadsheet shows them in its own language.
Text files write them in the requested language's marks.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Final

from ...core.external_constants import DEFAULT_CURRENCY, OutputLanguage
from ...core.i18n.render import lookup_translation, tr
from ...domain.invoices.models import Invoice
from ...domain.transactions.enums import takes_business_share
from ...domain.transactions.models import Transaction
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
    language: OutputLanguage,
    include_inactive: bool,
    typed: bool,
) -> tuple[tuple[str, ...], tuple[dict[str, TabularCell], ...]]:
    """Return the file's headings and one row per movement, keyed by heading.

    ``invoices`` is the profile's invoice catalogue by id; a movement linked to
    an invoice the catalogue does not hold names none. ``typed`` keeps figures
    as numbers and dates as dates, for a workbook; otherwise both are written
    in ``language``.
    """
    converts = any(transaction.raw.currency != DEFAULT_CURRENCY for transaction in transactions)
    columns = tuple(
        (column, key)
        for column, key in _COLUMNS
        if (include_inactive or column != _LIFECYCLE_COLUMN) and (converts or column != _EUR_COLUMN)
    )
    headings = tuple(tr(key, locale=language.value) for _, key in columns)
    rows = tuple(
        {heading: cells[column] for (column, _), heading in zip(columns, headings, strict=True)}
        for cells in (
            _cells(transaction, invoices=invoices, language=language, typed=typed) for transaction in transactions
        )
    )
    return headings, rows


def readable_sheet_title(language: OutputLanguage) -> str:
    """The workbook sheet's name: the grid's name for the movements."""
    return tr(_SHEET_LOCALE_KEY, locale=language.value)


def _cells(
    transaction: Transaction, *, invoices: Mapping[str, Invoice], language: OutputLanguage, typed: bool
) -> dict[str, TabularCell]:
    raw = transaction.raw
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
        "counterparty": counterparty,
        "tax_id": (invoice.counterparty_tax_id or "") if invoice is not None else "",
        "counterparty_country": transaction.counterparty_country or "",
        "source_jurisdiction": transaction.source_jurisdiction or "",
        "direction": _word("desktop.ledger.direction.", transaction.direction.value.lower(), language),
        "amount": money(raw.amount),
        "currency": raw.currency,
        "eur": money(raw.amount if raw.currency == DEFAULT_CURRENCY else transaction.value_in_eur),
        "classification": _classification(transaction, language),
        "category": _word("desktop.ledger.category.", transaction.category_id, language),
        "irpf_category": _word("desktop.ledger.irpf_category.", transaction.irpf_category, language),
        "iva_category": _word(
            "desktop.ledger.iva_category.",
            transaction.iva_category.value if transaction.iva_category is not None else None,
            language,
        ),
        "taxable_base": money(transaction.taxable_base),
        "iva_rate": _fraction_as_percent(transaction.iva_rate, language),
        "iva_amount": money(transaction.iva_amount),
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


__all__ = ["readable_export_table", "readable_sheet_title"]
