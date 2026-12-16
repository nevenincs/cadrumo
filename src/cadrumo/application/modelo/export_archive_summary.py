"""The summary a person reads first when they open an export archive.

The archive holds this summary and the filing file in AEAT's design. This
module writes the summary: the modelo, period and state in words, who the
return belongs to and when the archive was prepared, every box the
calculation set with its printed number and value, and the movements the
return rests on in date order, each named by its date, description, invoice
number and counterparty. It carries no internal identifier.

Everything is written in the language the worker's catalogue renders in, the
operator's own.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, Field

from ...core.external_constants import UTF_8_ENCODING, OutputLanguage
from ...core.i18n.render import tr
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.models import Invoice
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.ledger_filing_snapshot import LedgerFilingEvidence
from ...domain.modelos.work_unit import WorkUnit
from .calculation_report import (
    CalculationReportValueState,
    ModeloCalculationReportRow,
    ModeloCalculationReportSourceLine,
    ModeloCalculationReportSources,
    calculation_report_rows,
    casilla_value_words,
    entered_casilla_ids,
    local_calculation_report_notice,
)
from .calculation_report_form import report_form_reading
from .calculation_report_sources import calculation_report_sources
from .calculation_summary_presentation import REVISION_STATE_LOCALE_KEYS
from .settlement_casilla import declaration_result_casillas
from .value_presentation import date_words
from .work_form_scalar_values import holds_zero
from .work_form_wording import modelo_title, period_words
from .work_review import build_modelo_work_review_casillas

if TYPE_CHECKING:
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from .work_review import ModeloWorkReviewCasilla

_LINE_END: Final[str] = "\r\n"
"""Windows line ends, so every plain text editor shows its lines."""

_PART_SEPARATOR: Final[str] = " · "


class ExportArchiveTaxpayer(BaseModel):
    """Whose return the archive carries, as the filing file names them."""

    model_config = STRICT_FROZEN_CONFIG

    tax_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=256)


class ExportArchiveSummary(BaseModel):
    """The summary member: its file name and its text, both in the operator's language."""

    model_config = STRICT_FROZEN_CONFIG

    file_name: str = Field(min_length=1)
    text: str = Field(min_length=1)

    def encoded(self) -> bytes:
        """The member bytes as the archive stores them."""
        return self.text.encode(UTF_8_ENCODING)


#: A hand-entered value's line, by whether the form prints the box and whether a note goes with it.
_MANUAL_LINE_LOCALE_KEYS: Final[Mapping[tuple[bool, bool], str]] = MappingProxyType(
    {
        (True, False): "application.modelo.export_archive_summary.manual_line",
        (True, True): "application.modelo.export_archive_summary.manual_line_note",
        (False, False): "application.modelo.export_archive_summary.manual_line_unnumbered",
        (False, True): "application.modelo.export_archive_summary.manual_line_unnumbered_note",
    }
)


def export_archive_summary(
    *,
    revision: CalculationRevision,
    work_unit: WorkUnit,
    invoices: Mapping[str, Invoice],
    taxpayer: ExportArchiveTaxpayer | None,
    built_at: datetime,
    notes: str,
    filing_file_name: str,
    language: OutputLanguage,
    snapshot: RegistrySnapshot,
    operation: PinnedAuthorityOperation,
) -> ExportArchiveSummary:
    """Write the summary for one sealed revision, its boxes read from ``snapshot``.

    Core types: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`,
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.

    ``filing_file_name`` is the name the archive gives the filing file.
    ``invoices`` is the profile's invoice catalogue by id: a movement linked to
    an invoice is named by that invoice's number and counterparty. ``taxpayer``
    is ``None`` when the profile declares no identity, and the summary then
    names nobody rather than an identifier.
    """
    locale = language.value
    modelo = str(work_unit.modelo)
    lines = [
        tr("application.modelo.export_archive_summary.title", modelo=modelo_title(modelo, language), locale=locale),
        "",
        tr(
            "application.modelo.export_archive_summary.period",
            period=period_words(work_unit.period, language),
            locale=locale,
        ),
        tr(
            "application.modelo.export_archive_summary.state",
            state=tr(REVISION_STATE_LOCALE_KEYS[revision.state], locale=locale),
            locale=locale,
        ),
    ]
    if taxpayer is not None:
        lines.append(
            tr(
                "application.modelo.export_archive_summary.taxpayer",
                name=taxpayer.name,
                tax_id=taxpayer.tax_id,
                locale=locale,
            )
        )
    local = built_at.astimezone()
    lines.append(
        tr(
            "application.modelo.export_archive_summary.prepared",
            date=date_words(local.date(), language),
            time=local.strftime("%H:%M"),
            locale=locale,
        )
    )
    if notes:
        lines.append(tr("application.modelo.export_archive_summary.notes", notes=notes, locale=locale))
    lines.extend(("", local_calculation_report_notice(language), ""))
    casillas = build_modelo_work_review_casillas(snapshot=snapshot, revision=revision, operation=operation)
    form = report_form_reading(
        snapshot,
        operation.snapshot_form_layout(snapshot),
        language=language,
        ejercicio=work_unit.period.filing_year,
    )
    rows = calculation_report_rows(casillas, form=form, language=language)
    entered = frozenset(entered_casilla_ids(revision, rows))
    result = declaration_result_casillas(modelo, snapshot.revision, authority=operation)
    stated = entered if result is None else entered | frozenset(result.casilla_ids)
    lines.extend(_casilla_lines(rows, stated=stated, language=language))
    lines.append("")
    sources = calculation_report_sources(revision, invoices=invoices, language=language)
    lines.extend(
        _movement_lines(sources, revision.ledger_filing_evidence, casillas, rows, entered=entered, language=language)
    )
    lines.extend(_invoice_lines(sources, language=language))
    lines.extend(
        (
            "",
            tr("application.modelo.export_archive_summary.files_heading", locale=locale),
            tr("application.modelo.export_archive_summary.files_filing", file=filing_file_name, locale=locale),
        )
    )
    return ExportArchiveSummary(
        file_name=tr("application.modelo.export_archive_summary.file_name", locale=locale),
        text=_LINE_END.join(lines) + _LINE_END,
    )


def _casilla_lines(
    rows: tuple[ModeloCalculationReportRow, ...], *, stated: frozenset[str], language: OutputLanguage
) -> list[str]:
    """The printed boxes that state something, in the form's order, named and worded as the report does.

    AEAT's record design fills every numeric box it leaves empty with zeros, so
    a zero nobody typed says nothing the filing file does not. ``stated`` holds
    the boxes whose zero still says something: one the filer typed, and the
    declaration's result, which a filer reads first whatever it is. The summary
    then says the rest are zero.
    """
    locale = language.value
    lines = [tr("application.modelo.export_archive_summary.casillas_heading", locale=locale)]
    unstated = False
    for row in rows:
        if row.printed_number is None or row.value_state is not CalculationReportValueState.VALUE:
            continue
        if holds_zero(row.value) and row.casilla_id not in stated:
            unstated = True
            continue
        lines.append(
            tr(
                "application.modelo.export_archive_summary.casilla_line",
                number=row.printed_number,
                label=row.label,
                value=row.value_text,
                locale=locale,
            )
        )
    if len(lines) == 1 and not unstated:
        lines.append(tr("application.modelo.export_archive_summary.casillas_none", locale=locale))
    if unstated:
        lines.append(tr("application.modelo.export_archive_summary.casillas_rest_zero", locale=locale))
    return lines


def _source_line(line: ModeloCalculationReportSourceLine) -> str:
    return f"{line.date_text}{_PART_SEPARATOR}{line.text}"


def _movement_lines(
    sources: ModeloCalculationReportSources,
    evidence: LedgerFilingEvidence | None,
    casillas: tuple[ModeloWorkReviewCasilla, ...],
    rows: tuple[ModeloCalculationReportRow, ...],
    *,
    entered: frozenset[str],
    language: OutputLanguage,
) -> list[str]:
    """The movements the return rests on, by date, then the values the filer typed.

    The filing's fact basis also lists the figures sources fed the calculation;
    those rest on the movements and invoices above, not on the filer's hand.
    """
    locale = language.value
    lines = [tr("application.modelo.export_archive_summary.evidence_heading", locale=locale)]
    if not sources.movements:
        lines.append(tr("application.modelo.export_archive_summary.evidence_none", locale=locale))
    lines.extend(_source_line(line) for line in sources.movements)
    manual = () if evidence is None else tuple(e for e in evidence.manual_entries if e.casilla_id in entered)
    if manual:
        by_id = {casilla.casilla_id: casilla for casilla in casillas}
        shown = {row.casilla_id: row for row in rows}
        lines.extend(("", tr("application.modelo.export_archive_summary.manual_heading", locale=locale)))
        for entry in manual:
            casilla = by_id.get(entry.casilla_id)
            row = shown.get(entry.casilla_id)
            value = entry.value if casilla is None else _manual_value(entry.value, casilla, language)
            # A working figure the form does not print goes by its concept, never by a registry key.
            numbered = row is not None and row.printed_number is not None
            lines.append(
                tr(
                    _MANUAL_LINE_LOCALE_KEYS[numbered, bool(entry.note)],
                    number=row.printed_number if row is not None else "",
                    label=row.label if row is not None else casilla.label if casilla is not None else "",
                    value=value,
                    note=entry.note or "",
                    locale=locale,
                )
            )
    return lines


def _invoice_lines(sources: ModeloCalculationReportSources, *, language: OutputLanguage) -> list[str]:
    """The invoices the revision was calculated from, by date, and how many the catalogue no longer holds."""
    if not sources.invoices and not sources.invoices_missing:
        return []
    locale = language.value
    lines = ["", tr("application.modelo.export_archive_summary.invoices_heading", locale=locale)]
    lines.extend(_source_line(line) for line in sources.invoices)
    if sources.invoices_missing:
        lines.append(
            tr(
                "application.modelo.export_archive_summary.invoices_missing",
                count=sources.invoices_missing,
                locale=locale,
            )
        )
    return lines


def _manual_value(value: str, casilla: ModeloWorkReviewCasilla, language: OutputLanguage) -> str:
    try:
        number = Decimal(value)
    except InvalidOperation:
        return value
    if not number.is_finite():
        return value
    return casilla_value_words(number, casilla, language=language)


__all__ = ["ExportArchiveSummary", "ExportArchiveTaxpayer", "export_archive_summary"]
