"""The summary a person reads first when they open a review package.

A review package travels to the operator's gestor or accountant. Its other
members are the filing file in AEAT's design and the machine records Cadrumo
reads back to check the package; none of them is meant to be read by a person.
This module writes the one member that is: the modelo, period and state in
words, who the return belongs to and when the package was prepared, every box
the calculation set with its printed number and value, and the movements the
return rests on in date order, each named by its date, description, invoice
number and counterparty. It carries no internal identifier.

Everything is written in the language the worker's catalogue renders in, the
operator's own.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, Field

from ...core.external_constants import UTF_8_ENCODING, OutputLanguage
from ...core.i18n.render import tr
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.models import Invoice
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.invoice_fingerprint import InvoiceFingerprintSnapshot
from ...domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow, LedgerFilingEvidence
from ...domain.modelos.work_unit import WorkUnit
from ...domain.transactions.enums import TransactionDirection
from .calculation_report import local_calculation_report_notice
from .calculation_summary_presentation import REVISION_STATE_LOCALE_KEYS
from .value_presentation import date_words, format_casilla_value, group_decimal_text, money_words
from .work_form_localization import localized_casilla_label
from .work_form_wording import modelo_title, period_words
from .work_review import build_modelo_work_review_casillas

if TYPE_CHECKING:
    from ...core.casilla_id import CasillaId
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from ...domain.calculations.registry.schema_surfaces import CasillaDefinition
    from .work_review import ModeloWorkReviewCasilla

_LINE_END: Final[str] = "\r\n"
"""Windows line ends, so the plain editor a gestor opens it in shows its lines."""

_EUR: Final[str] = "EUR"

_DIRECTION_LOCALE_KEYS: Final[Mapping[str, str]] = {
    TransactionDirection.INCOMING.value: "application.modelo.review_package_summary.direction_incoming",
    TransactionDirection.OUTGOING.value: "application.modelo.review_package_summary.direction_outgoing",
    TransactionDirection.INTERNAL_TRANSFER.value: (
        "application.modelo.review_package_summary.direction_internal_transfer"
    ),
}


class ReviewPackageTaxpayer(BaseModel):
    """Whose return the package carries, as the filing file names them."""

    model_config = STRICT_FROZEN_CONFIG

    tax_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=256)


class ReviewPackageSummary(BaseModel):
    """The summary member: its file name and its text, both in the operator's language."""

    model_config = STRICT_FROZEN_CONFIG

    file_name: str = Field(min_length=1)
    text: str = Field(min_length=1)

    def encoded(self) -> bytes:
        """The member bytes as the archive stores them."""
        return self.text.encode(UTF_8_ENCODING)


def review_package_summary(
    *,
    revision: CalculationRevision,
    work_unit: WorkUnit,
    invoices: Mapping[str, Invoice],
    taxpayer: ReviewPackageTaxpayer | None,
    built_at: datetime,
    notes: str,
    draft_file_name: str,
    language: OutputLanguage,
    operation: PinnedAuthorityOperation,
) -> ReviewPackageSummary:
    """Write the summary for one sealed revision.

    ``invoices`` is the profile's invoice catalogue by id: a movement linked to
    an invoice is named by that invoice's number and counterparty. ``taxpayer``
    is ``None`` when the profile declares no identity, and the summary then
    names nobody rather than an identifier.
    """
    locale = language.value
    modelo = str(work_unit.modelo)
    lines = [
        tr("application.modelo.review_package_summary.title", modelo=modelo_title(modelo, language), locale=locale),
        "",
        tr(
            "application.modelo.review_package_summary.period",
            period=period_words(work_unit.period, language),
            locale=locale,
        ),
        tr(
            "application.modelo.review_package_summary.state",
            state=tr(REVISION_STATE_LOCALE_KEYS[revision.state], locale=locale),
            locale=locale,
        ),
    ]
    if taxpayer is not None:
        lines.append(
            tr(
                "application.modelo.review_package_summary.taxpayer",
                name=taxpayer.name,
                tax_id=taxpayer.tax_id,
                locale=locale,
            )
        )
    local = built_at.astimezone()
    lines.append(
        tr(
            "application.modelo.review_package_summary.prepared",
            date=date_words(local.date(), language),
            time=local.strftime("%H:%M"),
            locale=locale,
        )
    )
    if notes:
        lines.append(tr("application.modelo.review_package_summary.notes", notes=notes, locale=locale))
    lines.extend(("", local_calculation_report_notice(language), ""))
    snapshot = _revision_snapshot(work_unit, operation=operation)
    casillas = build_modelo_work_review_casillas(snapshot=snapshot, revision=revision, operation=operation)
    definitions = {casilla.id: casilla for casilla in snapshot.revision.casillas}
    lines.extend(_casilla_lines(casillas, definitions=definitions, work_unit=work_unit, language=language))
    lines.append("")
    lines.extend(_evidence_lines(revision.ledger_filing_evidence, casillas, invoices=invoices, language=language))
    lines.extend(_invoice_lines(revision.invoice_fingerprint, invoices=invoices, language=language))
    lines.extend(
        (
            "",
            tr("application.modelo.review_package_summary.files_heading", locale=locale),
            tr("application.modelo.review_package_summary.files_draft", file=draft_file_name, locale=locale),
            tr("application.modelo.review_package_summary.files_machine", locale=locale),
        )
    )
    return ReviewPackageSummary(
        file_name=tr("application.modelo.review_package_summary.file_name", locale=locale),
        text=_LINE_END.join(lines) + _LINE_END,
    )


def _revision_snapshot(work_unit: WorkUnit, *, operation: PinnedAuthorityOperation) -> RegistrySnapshot:
    """The registry snapshot at the grade the period's year reaches, as the calculation report reads it."""
    modelo = str(work_unit.modelo)
    filing_year = work_unit.period.filing_year
    period = work_unit.period.registry_token
    return operation.snapshot(
        modelo,
        filing_year=filing_year,
        period=period,
        grade=operation.reachable_authority_grade(modelo, filing_year=filing_year, period=period),
    )


def _casilla_lines(
    casillas: tuple[ModeloWorkReviewCasilla, ...],
    *,
    definitions: Mapping[CasillaId, CasillaDefinition],
    work_unit: WorkUnit,
    language: OutputLanguage,
) -> list[str]:
    locale = language.value
    lines = [tr("application.modelo.review_package_summary.casillas_heading", locale=locale)]
    for casilla in casillas:
        value = casilla.value
        if value is None:
            continue
        definition = definitions.get(casilla.casilla_id)
        localized = (
            None
            if definition is None
            else localized_casilla_label(definition, language, ejercicio=work_unit.period.filing_year)
        )
        label = casilla.label if localized is None else localized.text
        lines.append(
            tr(
                "application.modelo.review_package_summary.casilla_line",
                number=casilla.number,
                label=label,
                value=format_casilla_value(value, data_type=casilla.data_type, language=language),
                locale=locale,
            )
        )
    if len(lines) == 1:
        lines.append(tr("application.modelo.review_package_summary.casillas_none", locale=locale))
    return lines


def _evidence_lines(
    evidence: LedgerFilingEvidence | None,
    casillas: tuple[ModeloWorkReviewCasilla, ...],
    *,
    invoices: Mapping[str, Invoice],
    language: OutputLanguage,
) -> list[str]:
    locale = language.value
    lines = [tr("application.modelo.review_package_summary.evidence_heading", locale=locale)]
    rows = () if evidence is None else evidence.rows
    if not rows:
        lines.append(tr("application.modelo.review_package_summary.evidence_none", locale=locale))
    for row in sorted(rows, key=lambda row: (row.booked_date, row.description)):
        lines.append(" · ".join(_evidence_parts(row, invoices=invoices, language=language)))
    manual = () if evidence is None else evidence.manual_entries
    if manual:
        numbers = {casilla.casilla_id: casilla for casilla in casillas}
        lines.extend(("", tr("application.modelo.review_package_summary.manual_heading", locale=locale)))
        for entry in manual:
            casilla = numbers.get(entry.casilla_id)
            number = entry.casilla_id if casilla is None else casilla.number
            value = entry.value if casilla is None else _manual_value(entry.value, casilla.data_type, language)
            if entry.note:
                lines.append(
                    tr(
                        "application.modelo.review_package_summary.manual_line_note",
                        number=number,
                        value=value,
                        note=entry.note,
                        locale=locale,
                    )
                )
            else:
                lines.append(
                    tr(
                        "application.modelo.review_package_summary.manual_line",
                        number=number,
                        value=value,
                        locale=locale,
                    )
                )
    return lines


def _invoice_lines(
    fingerprint: InvoiceFingerprintSnapshot | None, *, invoices: Mapping[str, Invoice], language: OutputLanguage
) -> list[str]:
    """The invoices the revision was calculated from, by date, each by its number, counterparty and total."""
    rows = () if fingerprint is None else fingerprint.rows
    if not rows:
        return []
    locale = language.value
    found = sorted(
        (invoice for invoice in (invoices.get(row.invoice_id) for row in rows) if invoice is not None),
        key=lambda invoice: (invoice.issued_at, _invoice_number(invoice)),
    )
    lines = ["", tr("application.modelo.review_package_summary.invoices_heading", locale=locale)]
    lines.extend(
        " · ".join(
            (
                date_words(invoice.issued_at, language),
                tr("application.modelo.review_package_summary.invoice", number=_invoice_number(invoice), locale=locale),
                invoice.counterparty_name,
                _money_text(invoice.grand_total, invoice.currency, language),
            )
        )
        for invoice in found
    )
    missing = len(rows) - len(found)
    if missing:
        lines.append(tr("application.modelo.review_package_summary.invoices_missing", count=missing, locale=locale))
    return lines


def _evidence_parts(row: LedgerEvidenceRow, *, invoices: Mapping[str, Invoice], language: OutputLanguage) -> list[str]:
    locale = language.value
    parts = [_date_text(row.booked_date, language)]
    direction = _DIRECTION_LOCALE_KEYS.get(row.direction)
    if direction is not None:
        parts.append(tr(direction, locale=locale))
    if row.description:
        parts.append(row.description)
    invoice = None if row.invoice_id is None else invoices.get(row.invoice_id)
    if invoice is not None:
        parts.append(
            tr("application.modelo.review_package_summary.invoice", number=_invoice_number(invoice), locale=locale)
        )
    elif row.invoice_id is not None:
        parts.append(tr("application.modelo.review_package_summary.invoice_missing", locale=locale))
    counterparty = invoice.counterparty_name if invoice is not None else row.counterparty
    if counterparty is not None and counterparty:
        parts.append(counterparty)
    parts.append(_amount_text(row, language))
    return parts


def _invoice_number(invoice: Invoice) -> str:
    """The number as the invoice prints it, its series first unless the number already starts with it."""
    series = invoice.series
    if series is not None and not invoice.invoice_number.startswith(series):
        return f"{series} {invoice.invoice_number}"
    return invoice.invoice_number


def _amount_text(row: LedgerEvidenceRow, language: OutputLanguage) -> str:
    if row.currency != _EUR and row.value_in_eur is not None:
        return f"{money_words(row.value_in_eur, language)} ({_money_text(row.amount, row.currency, language)})"
    return _money_text(row.amount, row.currency, language)


def _money_text(amount: Decimal, currency: str, language: OutputLanguage) -> str:
    if currency == _EUR:
        return money_words(amount, language)
    return f"{group_decimal_text(f'{amount:.2f}', language) or amount} {currency}"


def _date_text(text: str, language: OutputLanguage) -> str:
    try:
        return date_words(date.fromisoformat(text[:10]), language)
    except ValueError:
        return text


def _manual_value(value: str, data_type: str, language: OutputLanguage) -> str:
    try:
        number = Decimal(value)
    except InvalidOperation:
        return value
    if not number.is_finite():
        return value
    return format_casilla_value(number, data_type=data_type, language=language)


__all__ = ["ReviewPackageSummary", "ReviewPackageTaxpayer", "review_package_summary"]
