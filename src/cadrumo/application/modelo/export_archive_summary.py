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
    ModeloCalculationReportSourceLine,
    ModeloCalculationReportSources,
    local_calculation_report_notice,
)
from .calculation_report_sources import calculation_report_sources
from .calculation_summary_presentation import REVISION_STATE_LOCALE_KEYS
from .value_presentation import date_words, format_casilla_value
from .work_form_localization import localized_casilla_label
from .work_form_wording import modelo_title, period_words
from .work_review import build_modelo_work_review_casillas

if TYPE_CHECKING:
    from ...core.casilla_id import CasillaId
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from ...domain.calculations.registry.schema_surfaces import CasillaDefinition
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
    definitions = {casilla.id: casilla for casilla in snapshot.revision.casillas}
    lines.extend(_casilla_lines(casillas, definitions=definitions, work_unit=work_unit, language=language))
    lines.append("")
    sources = calculation_report_sources(revision, invoices=invoices, language=language)
    lines.extend(_movement_lines(sources, revision.ledger_filing_evidence, casillas, language=language))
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
    casillas: tuple[ModeloWorkReviewCasilla, ...],
    *,
    definitions: Mapping[CasillaId, CasillaDefinition],
    work_unit: WorkUnit,
    language: OutputLanguage,
) -> list[str]:
    locale = language.value
    lines = [tr("application.modelo.export_archive_summary.casillas_heading", locale=locale)]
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
                "application.modelo.export_archive_summary.casilla_line",
                number=casilla.number,
                label=label,
                value=format_casilla_value(value, data_type=casilla.data_type, language=language),
                locale=locale,
            )
        )
    if len(lines) == 1:
        lines.append(tr("application.modelo.export_archive_summary.casillas_none", locale=locale))
    return lines


def _source_line(line: ModeloCalculationReportSourceLine) -> str:
    return f"{line.date_text}{_PART_SEPARATOR}{line.text}"


def _movement_lines(
    sources: ModeloCalculationReportSources,
    evidence: LedgerFilingEvidence | None,
    casillas: tuple[ModeloWorkReviewCasilla, ...],
    *,
    language: OutputLanguage,
) -> list[str]:
    """The movements the return rests on, by date, then the values entered by hand."""
    locale = language.value
    lines = [tr("application.modelo.export_archive_summary.evidence_heading", locale=locale)]
    if not sources.movements:
        lines.append(tr("application.modelo.export_archive_summary.evidence_none", locale=locale))
    lines.extend(_source_line(line) for line in sources.movements)
    manual = () if evidence is None else evidence.manual_entries
    if manual:
        numbers = {casilla.casilla_id: casilla for casilla in casillas}
        lines.extend(("", tr("application.modelo.export_archive_summary.manual_heading", locale=locale)))
        for entry in manual:
            casilla = numbers.get(entry.casilla_id)
            number = entry.casilla_id if casilla is None else casilla.number
            value = entry.value if casilla is None else _manual_value(entry.value, casilla.data_type, language)
            if entry.note:
                lines.append(
                    tr(
                        "application.modelo.export_archive_summary.manual_line_note",
                        number=number,
                        value=value,
                        note=entry.note,
                        locale=locale,
                    )
                )
            else:
                lines.append(
                    tr(
                        "application.modelo.export_archive_summary.manual_line",
                        number=number,
                        value=value,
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


def _manual_value(value: str, data_type: str, language: OutputLanguage) -> str:
    try:
        number = Decimal(value)
    except InvalidOperation:
        return value
    if not number.is_finite():
        return value
    return format_casilla_value(number, data_type=data_type, language=language)


__all__ = ["ExportArchiveSummary", "ExportArchiveTaxpayer", "export_archive_summary"]
