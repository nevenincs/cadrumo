"""What a calculation rests on, in words a person can check against their own papers.

Core type: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.

A sealed revision records the ledger movements its capture read and, for a
return built from invoices, the invoices it read. Their stored forms are
fingerprints and ids; this module names each one the way the person knows it: a
movement by its date, direction, description, invoice number, counterparty and
amount, an invoice by its date, number, counterparty and total. An
invoice-sourced return has no ledger movements by design, so its report lists
the invoices instead of an empty capture. No id or digest is written.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Final

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...domain.invoices.models import Invoice
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow
from ...domain.transactions.enums import TransactionDirection
from .calculation_report import ModeloCalculationReportSourceLine, ModeloCalculationReportSources
from .value_presentation import date_words, group_decimal_text, money_words

_EUR: Final[str] = "EUR"
_PART_SEPARATOR: Final[str] = " · "
_INVOICE_LOCALE_KEY: Final[str] = "application.modelo.calculation_sources.invoice"
_INVOICE_MISSING_LOCALE_KEY: Final[str] = "application.modelo.calculation_sources.invoice_missing"
_DIRECTION_LOCALE_KEYS: Final[Mapping[str, str]] = MappingProxyType(
    {
        TransactionDirection.INCOMING.value: "application.modelo.calculation_sources.direction_incoming",
        TransactionDirection.OUTGOING.value: "application.modelo.calculation_sources.direction_outgoing",
        TransactionDirection.INTERNAL_TRANSFER.value: (
            "application.modelo.calculation_sources.direction_internal_transfer"
        ),
    }
)


def invoice_number_text(invoice: Invoice) -> str:
    """The number as the invoice prints it, its series first unless the number already starts with it."""
    series = invoice.series
    if series is not None and not invoice.invoice_number.startswith(series):
        return f"{series} {invoice.invoice_number}"
    return invoice.invoice_number


def money_text(amount: Decimal, currency: str, language: OutputLanguage) -> str:
    """An amount in euros as a box writes money, or in another currency with its code."""
    if currency == _EUR:
        return money_words(amount, language)
    return f"{group_decimal_text(f'{amount:.2f}', language) or amount} {currency}"


def _date_text(text: str, language: OutputLanguage) -> str:
    try:
        return date_words(date.fromisoformat(text[:10]), language)
    except ValueError:
        return text


def _movement_amount(row: LedgerEvidenceRow, language: OutputLanguage) -> str:
    if row.currency != _EUR and row.value_in_eur is not None:
        return f"{money_words(row.value_in_eur, language)} ({money_text(row.amount, row.currency, language)})"
    return money_text(row.amount, row.currency, language)


def _movement_line(
    row: LedgerEvidenceRow, *, invoices: Mapping[str, Invoice], language: OutputLanguage
) -> ModeloCalculationReportSourceLine:
    locale = language.value
    parts: list[str] = []
    direction = _DIRECTION_LOCALE_KEYS.get(row.direction)
    if direction is not None:
        parts.append(tr(direction, locale=locale))
    if row.description:
        parts.append(row.description)
    invoice = None if row.invoice_id is None else invoices.get(row.invoice_id)
    if invoice is not None:
        parts.append(tr(_INVOICE_LOCALE_KEY, number=invoice_number_text(invoice), locale=locale))
    elif row.invoice_id is not None:
        parts.append(tr(_INVOICE_MISSING_LOCALE_KEY, locale=locale))
    counterparty = invoice.counterparty_name if invoice is not None else row.counterparty
    if counterparty is not None and counterparty.strip():
        parts.append(counterparty)
    parts.append(_movement_amount(row, language))
    return ModeloCalculationReportSourceLine(
        date_text=_date_text(row.booked_date, language), text=_PART_SEPARATOR.join(parts)
    )


def _invoice_line(invoice: Invoice, *, language: OutputLanguage) -> ModeloCalculationReportSourceLine:
    return ModeloCalculationReportSourceLine(
        date_text=date_words(invoice.issued_at, language),
        text=_PART_SEPARATOR.join(
            (
                tr(_INVOICE_LOCALE_KEY, number=invoice_number_text(invoice), locale=language.value),
                invoice.counterparty_name,
                money_text(invoice.grand_total, invoice.currency, language),
            )
        ),
    )


def calculation_report_sources(
    revision: CalculationRevision, *, invoices: Mapping[str, Invoice], language: OutputLanguage
) -> ModeloCalculationReportSources:
    """Name the movements and invoices ``revision`` was calculated from, each by date.

    ``revision`` is the sealed :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`
    whose capture and invoice fingerprint are read.

    ``invoices`` is the profile's invoice catalogue by id. An invoice the
    revision read and the catalogue no longer holds is counted, not named.
    """
    evidence = revision.ledger_filing_evidence
    movements = () if evidence is None else evidence.rows
    fingerprint = revision.invoice_fingerprint
    read = () if fingerprint is None else fingerprint.rows
    found = sorted(
        (invoice for invoice in (invoices.get(row.invoice_id) for row in read) if invoice is not None),
        key=lambda invoice: (invoice.issued_at, invoice_number_text(invoice)),
    )
    return ModeloCalculationReportSources(
        movements=tuple(
            _movement_line(row, invoices=invoices, language=language)
            for row in sorted(movements, key=lambda row: (row.booked_date, row.description))
        ),
        invoices=tuple(_invoice_line(invoice, language=language) for invoice in found),
        invoices_missing=len(read) - len(found),
    )


__all__ = ["calculation_report_sources", "invoice_number_text", "money_text"]
