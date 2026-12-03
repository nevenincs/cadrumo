"""Every string a calculation summary's pages and its CSV show, decided once.

A calculation summary is the report rendered for a person: the same facts and
casilla rows, set in the report's language with the chrome a reader
needs to read them. This module decides exactly which words and figures appear;
the PDF adapter decides only where they go on the page, and the CSV serialiser
only which column holds them. Keeping the three apart is what lets a verifier
holding nothing but the file re-derive the text a genuine summary shows and
compare it with the page, without a renderer.

Everything here is a pure function of the report. The report already carries
each row's value in words, the served label, the heading of the form part that
prints the box and its sources by date, so nothing here formats a figure or reads
the registry. No identifier, digest or registry token is shown: those travel only
inside the file, in the embedded report, the signed statement and the document
properties.

Three value states stay three different texts, not three colours of one: a
proven zero prints as a formatted zero, an absent value and a not-applicable one
each print their own words. A local calculation is never presented as an AEAT
value: the local-calculation statement the report carries is shown on the first
page and again in every footer.

See Also:
    :mod:`cadrumo.application.modelo.calculation_report`:
        The report this module presents.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel, Field

from ...core.external_constants import OutputLanguage
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.time.clock import MADRID_TZ
from ...domain.calculations.registry.schema_input_kind import InputKind
from ...domain.filing.schema import ModeloValueKind
from ...domain.filing.software_identity import AeatSoftwareIdentityGrade
from ...domain.modelos.calculation_revision import CalculationRevisionState
from ...domain.modelos.verification_report import VerificationCompletenessStatus
from .calculation_report import (
    CalculationReportRowRole,
    CalculationReportValueState,
    ModeloCalculationReport,
    ModeloCalculationReportRow,
    ModeloCalculationReportSourceLine,
    report_catalogue_text,
)
from .source_policy import BINDING_SOURCE_FAMILIES, SourceFamily, source_policy
from .value_presentation import date_words
from .work_form_field_vocabulary import ModeloFormOrigin
from .work_form_scalar_values import holds_zero
from .work_form_wording import (
    FILED_LOCALE_KEYS,
    HELD_ZERO_LOCALE_KEYS,
    modelo_title,
    origin_source_words_key,
    origin_words_key,
    period_words,
)

TITLE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.title"
NOTICE_TITLE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.notice_title"
IDENTITY_DEVELOPMENT_MOCK_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.identity_development_mock"
IDENTITY_REVIEWED_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.identity_reviewed"
IDENTITY_NONE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.identity_none"
FACT_MODELO_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_modelo"
FACT_PERIOD_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_period"
FACT_REVISION_STATE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_revision_state"
FACT_VERIFICATION_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_verification"
FACT_FILING_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_filing"
FACT_EXPORTED_AT_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_exported_at"
FACT_TAXPAYER_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_taxpayer"
FACT_NOTICE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_notice"
FACT_SOFTWARE_IDENTITY_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.fact_software_identity"
EXPORTED_AT_VALUE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.exported_at_value"
VERIFICATION_NONE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.verification_none"
FILING_RECORDED_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.filing_recorded"
FILING_NONE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.filing_none"
LEGEND_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.legend"
COLUMN_SECTION_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_section"
COLUMN_CASILLA_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_casilla"
COLUMN_CONCEPT_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_concept"
COLUMN_AMOUNT_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_amount"
COLUMN_ORIGIN_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_origin"
COLUMN_FACT_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_fact"
COLUMN_FACT_VALUE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_fact_value"
COLUMN_DATE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_date"
COLUMN_DETAIL_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_detail"
COLUMN_ACCEPTED_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_accepted"
COLUMN_SOURCES_SAID_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_sources_said"
COLUMN_REASON_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.column_reason"
SOURCES_HEADING_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.sources_heading"
SOURCES_MOVEMENTS_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.sources_movements"
SOURCES_INVOICES_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.sources_invoices"
SOURCES_NO_LEDGER_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.sources_no_ledger"
SOURCES_NONE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.sources_none"
SOURCES_INVOICES_MISSING_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.sources_invoices_missing"
RESOLUTIONS_HEADING_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.resolutions_heading"
RESOLUTION_VALUE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.resolution_value"
SIGNATURE_MEANING_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.signature_meaning"
FOOTER_NOTICE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.footer_notice"
PAGE_COUNTER_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.page_counter"
FIXED_BY_DESIGN_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.origin_fixed_by_design"

REVISION_STATE_LOCALE_KEYS: Final[Mapping[CalculationRevisionState, str]] = MappingProxyType(
    {
        CalculationRevisionState.BORRADOR: "application.modelo.calculation_summary.state_borrador",
        CalculationRevisionState.VERIFICADO_COMPLETO: (
            "application.modelo.calculation_summary.state_verificado_completo"
        ),
        CalculationRevisionState.PRESENTADO: "application.modelo.calculation_summary.state_presentado",
        CalculationRevisionState.PRESENTADO_SUPERSEDIDO: (
            "application.modelo.calculation_summary.state_presentado_supersedido"
        ),
        CalculationRevisionState.DESCARTADO: "application.modelo.calculation_summary.state_descartado",
    },
)
"""The label each revision state is shown with; total over the state axis."""

VERIFICATION_OUTCOME_LOCALE_KEYS: Final[Mapping[VerificationCompletenessStatus, str]] = MappingProxyType(
    {
        VerificationCompletenessStatus.COMPLETE: "application.modelo.calculation_summary.verification_complete",
        VerificationCompletenessStatus.INCOMPLETE: "application.modelo.calculation_summary.verification_incomplete",
        VerificationCompletenessStatus.BLOCKED: "application.modelo.calculation_summary.verification_blocked",
    },
)
"""The label each verification verdict is shown with; total over the verdict axis."""

ROW_ORIGIN_LOCALE_KEYS: Final[Mapping[CalculationReportRowRole, str]] = MappingProxyType(
    {
        CalculationReportRowRole.COMPUTED: "application.modelo.calculation_summary.origin_computed",
        CalculationReportRowRole.SUBTOTAL: "application.modelo.calculation_summary.origin_subtotal",
        CalculationReportRowRole.RESULT: "application.modelo.calculation_summary.origin_result",
        CalculationReportRowRole.INFORMATIONAL: "application.modelo.calculation_summary.origin_informational",
        CalculationReportRowRole.PROJECTION_ONLY: "application.modelo.calculation_summary.origin_projection_only",
    },
)
"""How each derived row's role is said in words, as the CSV states how a figure was obtained.

Total over every role but :attr:`CalculationReportRowRole.INPUT`: a supplied
figure says who supplied it instead, through :data:`INPUT_ORIGIN_LOCALE_KEYS`.
"""

_ENTERED_ORIGIN_LOCALE_KEY: Final[str] = origin_words_key(ModeloFormOrigin.ENTERED)
_OVERRIDES_ORIGIN_LOCALE_KEY: Final[str] = origin_words_key(ModeloFormOrigin.OVERRIDES_SOURCE)
_IMPORTED_ORIGIN_LOCALE_KEY: Final[str] = origin_words_key(ModeloFormOrigin.IMPORTED)
_HELD_ZERO_ORIGIN_LOCALE_KEY: Final[str] = HELD_ZERO_LOCALE_KEYS[ModeloFormOrigin.OPTIONAL_EMPTY]
_UNENTERED_ORIGIN_LOCALE_KEY: Final[str] = FILED_LOCALE_KEYS[ModeloFormOrigin.DEFAULT_TO_CONFIRM]
_NOT_IMPORTED_ORIGIN_LOCALE_KEY: Final[str] = origin_words_key(ModeloFormOrigin.NOT_IMPORTED_YET)
_NOT_APPLICABLE_ORIGIN_LOCALE_KEY: Final[str] = origin_words_key(ModeloFormOrigin.NOT_APPLICABLE)
_SOURCED_ORIGIN_LOCALE_KEYS: Final[Mapping[SourceFamily, str]] = MappingProxyType(
    {family: origin_source_words_key(ModeloFormOrigin.IMPORTED, family) for family in BINDING_SOURCE_FAMILIES}
)
"""The form's words for a figure one kind of source supplied, such as "from your records"."""
_SOURCED_ZERO_ORIGIN_LOCALE_KEYS: Final[Mapping[SourceFamily, str]] = MappingProxyType(
    {
        SourceFamily.RECORDS: "application.modelo.calculation_summary.origin_source_zero.records",
        SourceFamily.REGISTERS: "application.modelo.calculation_summary.origin_source_zero.registers",
        SourceFamily.PROFILE: "application.modelo.calculation_summary.origin_source_zero.profile",
        SourceFamily.EARLIER_FILINGS: "application.modelo.calculation_summary.origin_source_zero.earlier_filings",
        SourceFamily.AEAT_DRAFT: "application.modelo.calculation_summary.origin_source_zero.aeat_draft",
        SourceFamily.YOUR_ENTRIES: "application.modelo.calculation_summary.origin_source_zero.your_entries",
        SourceFamily.FIXED_BY_DESIGN: "application.modelo.calculation_summary.origin_source_zero.fixed_by_design",
    }
)
"""Words for a zero a source holds nothing for, naming the kind of source that was read."""
_UNSOURCED_ZERO_ORIGIN_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.origin_source_zero.unknown"
INPUT_ORIGIN_LOCALE_KEYS: Final[tuple[str, ...]] = (
    _ENTERED_ORIGIN_LOCALE_KEY,
    _OVERRIDES_ORIGIN_LOCALE_KEY,
    _IMPORTED_ORIGIN_LOCALE_KEY,
    _HELD_ZERO_ORIGIN_LOCALE_KEY,
    _UNENTERED_ORIGIN_LOCALE_KEY,
    _NOT_IMPORTED_ORIGIN_LOCALE_KEY,
    _NOT_APPLICABLE_ORIGIN_LOCALE_KEY,
    *_SOURCED_ORIGIN_LOCALE_KEYS.values(),
    *_SOURCED_ZERO_ORIGIN_LOCALE_KEYS.values(),
    _UNSOURCED_ZERO_ORIGIN_LOCALE_KEY,
)
"""The words a supplied figure can carry, the ones the declaration's own form shows beside a box."""


class CalculationSummaryFact(BaseModel):
    """One labelled fact of the summary: a label and its value, both words."""

    model_config = STRICT_FROZEN_CONFIG

    label: str = Field(min_length=1)
    value: str = Field(min_length=1)


class CalculationSummaryRow(BaseModel):
    """One casilla row as it reads on the page."""

    model_config = STRICT_FROZEN_CONFIG

    #: The number the form prints, or empty for a working figure the form does not print.
    casilla_number: str
    label: str
    #: Empty when the calculation holds no figure for the box.
    value_text: str
    value_state: CalculationReportValueState
    row_role: CalculationReportRowRole


class CalculationSummarySection(BaseModel):
    """One part of the official form: its heading and its rows, in printed order."""

    model_config = STRICT_FROZEN_CONFIG

    heading: str = Field(min_length=1)
    rows: tuple[CalculationSummaryRow, ...] = Field(min_length=1)


class CalculationSummarySourceGroup(BaseModel):
    """One statement about what the calculation rests on, and the dated items it introduces."""

    model_config = STRICT_FROZEN_CONFIG

    intro: str = Field(min_length=1)
    items: tuple[CalculationSummaryFact, ...] = ()


class CalculationSummaryPresentation(BaseModel):
    """Every string the summary's pages show, in the report's language.

    ``page_counter_template`` is the catalogue's own template with ``{page}`` and
    ``{pages}`` still open, because only the layout knows how many pages there
    are; :meth:`page_counter` closes it.
    """

    model_config = STRICT_FROZEN_CONFIG

    language: OutputLanguage
    brand: str = Field(min_length=1)
    title: str = Field(min_length=1)
    subtitle: str = Field(min_length=1)
    notice_title: str = Field(min_length=1)
    notice_body: str = Field(min_length=1)
    software_identity_notice: str = Field(min_length=1)
    facts: tuple[CalculationSummaryFact, ...]
    legend: str = Field(min_length=1)
    column_casilla: str = Field(min_length=1)
    column_concept: str = Field(min_length=1)
    column_amount: str = Field(min_length=1)
    sections: tuple[CalculationSummarySection, ...]
    sources_heading: str = Field(min_length=1)
    sources: tuple[CalculationSummarySourceGroup, ...] = Field(min_length=1)
    resolutions_heading: str = ""
    resolutions: tuple[CalculationSummaryFact, ...] = ()
    """The acceptances of source disagreements the report lists, as a label and a statement each; none if none."""
    signature_meaning: str = Field(min_length=1)
    footer_notice: str = Field(min_length=1)
    page_counter_template: str = Field(min_length=1)

    def page_counter(self, page: int, pages: int) -> str:
        """Return the ``page n of N`` text for one page."""
        return self.page_counter_template.format(page=page, pages=pages)


def _text(translation_key: str, language: OutputLanguage, /, **values: object) -> str:
    template = report_catalogue_text(translation_key, language)
    return template.format(**values) if values else template


def _sections(report: ModeloCalculationReport) -> tuple[CalculationSummarySection, ...]:
    """Group consecutive rows sharing a form part, keeping the printed order."""
    grouped: list[tuple[str, list[CalculationSummaryRow]]] = []
    for row in report.rows:
        presented = CalculationSummaryRow(
            casilla_number=row.printed_number or "",
            label=row.label,
            value_text=row.value_text,
            value_state=row.value_state,
            row_role=row.row_role,
        )
        if grouped and grouped[-1][0] == row.section_heading:
            grouped[-1][1].append(presented)
        else:
            grouped.append((row.section_heading, [presented]))
    return tuple(CalculationSummarySection(heading=heading, rows=tuple(rows)) for heading, rows in grouped)


def calculation_summary_resolutions(report: ModeloCalculationReport) -> tuple[CalculationSummaryFact, ...]:
    """One labelled statement for each applied resolution, in the order the report lists them."""
    language = report.header.report_language
    return tuple(
        CalculationSummaryFact(
            label=item.subject,
            value=_text(
                RESOLUTION_VALUE_LOCALE_KEY,
                language,
                accepted=item.accepted_text,
                sources=item.sources_text,
                reason=" ".join(item.reason.split()),
            ),
        )
        for item in report.credit_resolutions
    )


def calculation_summary_sources(report: ModeloCalculationReport) -> tuple[CalculationSummarySourceGroup, ...]:
    """What the calculation rests on: its movements, or the words that it has none, and its invoices."""
    language = report.header.report_language
    sources = report.header.sources
    groups: list[CalculationSummarySourceGroup] = []

    def items(lines: tuple[ModeloCalculationReportSourceLine, ...]) -> tuple[CalculationSummaryFact, ...]:
        return tuple(CalculationSummaryFact(label=line.date_text, value=line.text) for line in lines)

    if sources.movements:
        groups.append(
            CalculationSummarySourceGroup(
                intro=_text(SOURCES_MOVEMENTS_LOCALE_KEY, language), items=items(sources.movements)
            )
        )
    if sources.invoices or sources.invoices_missing:
        intro_key = SOURCES_INVOICES_LOCALE_KEY if sources.movements else SOURCES_NO_LEDGER_LOCALE_KEY
        groups.append(CalculationSummarySourceGroup(intro=_text(intro_key, language), items=items(sources.invoices)))
    if sources.invoices_missing:
        groups.append(
            CalculationSummarySourceGroup(
                intro=_text(SOURCES_INVOICES_MISSING_LOCALE_KEY, language, count=sources.invoices_missing)
            )
        )
    if not groups:
        groups.append(CalculationSummarySourceGroup(intro=_text(SOURCES_NONE_LOCALE_KEY, language)))
    return tuple(groups)


def _software_identity_notice(grade: AeatSoftwareIdentityGrade | None, language: OutputLanguage) -> str:
    if grade is AeatSoftwareIdentityGrade.DEVELOPMENT_MOCK:
        # The embedded report certifies the grade, not current registry identity
        # values. Standalone verification must reconstruct only those facts.
        return _text(IDENTITY_DEVELOPMENT_MOCK_LOCALE_KEY, language)
    if grade is AeatSoftwareIdentityGrade.REVIEWED:
        return _text(IDENTITY_REVIEWED_LOCALE_KEY, language)
    return _text(IDENTITY_NONE_LOCALE_KEY, language)


def exported_at_words(moment: datetime, language: OutputLanguage) -> str:
    """An export instant in Spain's civil time, as ``language`` writes a date; every export says it this way."""
    local = moment.astimezone(MADRID_TZ)
    return _text(EXPORTED_AT_VALUE_LOCALE_KEY, language, date=date_words(local.date(), language), time=f"{local:%H:%M}")


def calculation_summary_facts(report: ModeloCalculationReport) -> tuple[CalculationSummaryFact, ...]:
    """The labelled facts the first page shows: state, verification, filing, export time and taxpayer."""
    header = report.header
    language = header.report_language
    return (
        CalculationSummaryFact(
            label=_text(FACT_REVISION_STATE_LOCALE_KEY, language),
            value=_text(REVISION_STATE_LOCALE_KEYS[header.calculation_revision_state], language),
        ),
        CalculationSummaryFact(
            label=_text(FACT_VERIFICATION_LOCALE_KEY, language),
            value=(
                _text(VERIFICATION_NONE_LOCALE_KEY, language)
                if header.verification_outcome is None
                else _text(VERIFICATION_OUTCOME_LOCALE_KEYS[header.verification_outcome], language)
            ),
        ),
        CalculationSummaryFact(
            label=_text(FACT_FILING_LOCALE_KEY, language),
            value=_text(
                FILING_NONE_LOCALE_KEY if header.filing_record_id is None else FILING_RECORDED_LOCALE_KEY, language
            ),
        ),
        CalculationSummaryFact(
            label=_text(FACT_EXPORTED_AT_LOCALE_KEY, language),
            value=exported_at_words(report.header.exported_at, language),
        ),
        CalculationSummaryFact(
            label=_text(FACT_TAXPAYER_LOCALE_KEY, language),
            value=f"{header.taxpayer_tax_id} · {header.taxpayer_name}",
        ),
    )


def calculation_summary_document_facts(report: ModeloCalculationReport) -> tuple[CalculationSummaryFact, ...]:
    """Every labelled fact a standalone document states: the modelo and period, the page facts and the notices."""
    header = report.header
    language = header.report_language
    return (
        CalculationSummaryFact(
            label=_text(FACT_MODELO_LOCALE_KEY, language), value=modelo_title(str(header.modelo), language)
        ),
        CalculationSummaryFact(
            label=_text(FACT_PERIOD_LOCALE_KEY, language), value=period_words(header.period, language)
        ),
        *calculation_summary_facts(report),
        CalculationSummaryFact(
            label=_text(FACT_SOFTWARE_IDENTITY_LOCALE_KEY, language),
            value=_software_identity_notice(header.software_identity_grade, language),
        ),
        CalculationSummaryFact(label=_text(FACT_NOTICE_LOCALE_KEY, language), value=header.local_calculation_notice),
    )


def calculation_summary_row_origin(row: ModeloCalculationReportRow, language: OutputLanguage, *, entered: bool) -> str:
    """How one row's figure was obtained, in the report's language: a role, or the design that fixes it.

    A figure supplied to the calculation says who supplied it, in the words the
    declaration's own form uses: the filer when ``entered``, a source when one
    fed the box, and otherwise that nobody entered it, so a zero nobody gave
    never reads as the filer's own figure.
    """
    if row.fixed_by_design:
        return _text(FIXED_BY_DESIGN_LOCALE_KEY, language)
    if row.row_role is not CalculationReportRowRole.INPUT:
        return _text(ROW_ORIGIN_LOCALE_KEYS[row.row_role], language)
    return _text(_input_origin_key(row, entered=entered), language)


def _input_origin_key(row: ModeloCalculationReportRow, *, entered: bool) -> str:
    """The form's words for where a supplied figure came from, read from the saved calculation alone.

    Only a sealed calculation is reported, and verification refuses one whose
    required box nobody typed, so a box nobody entered is one the filer could
    leave: holding zero, it says so. A box a source fills names the kind of
    source its trace records, and a zero says that source held nothing for it,
    so a zero nothing supplied never reads as an imported figure. A box no
    source filled says so.
    """
    bound = row.declared_input_kind is InputKind.BOUND
    if entered or (bound and row.realised_kind is ModeloValueKind.LITERAL):
        return _OVERRIDES_ORIGIN_LOCALE_KEY if bound else _ENTERED_ORIGIN_LOCALE_KEY
    if bound:
        return _bound_origin_key(row)
    return _HELD_ZERO_ORIGIN_LOCALE_KEY if holds_zero(row.value) else _UNENTERED_ORIGIN_LOCALE_KEY


def _bound_origin_key(row: ModeloCalculationReportRow) -> str:
    """Where a figure a source fed came from: the one kind of source its trace names, else a source in general."""
    if row.value_state is CalculationReportValueState.NOT_APPLICABLE:
        return _NOT_APPLICABLE_ORIGIN_LOCALE_KEY
    if row.value_state is CalculationReportValueState.ABSENT:
        return _NOT_IMPORTED_ORIGIN_LOCALE_KEY
    families = {source_policy(trace.resolved_binding_source).family for trace in row.source_provenance}
    family = next(iter(families)) if len(families) == 1 else None
    if holds_zero(row.value):
        return _UNSOURCED_ZERO_ORIGIN_LOCALE_KEY if family is None else _SOURCED_ZERO_ORIGIN_LOCALE_KEYS[family]
    return _IMPORTED_ORIGIN_LOCALE_KEY if family is None else _SOURCED_ORIGIN_LOCALE_KEYS[family]


def build_calculation_summary_presentation(
    report: ModeloCalculationReport,
    *,
    brand: str,
) -> CalculationSummaryPresentation:
    """Decide every string of ``report``'s summary pages, in the report's language.

    Args:
        report: The report being presented. Its language selects the chrome.
        brand: The product name set in the page's brand rule.

    Raises:
        CalculationSummaryChromeUnavailableError: The catalogue lacks a string
            the summary must show in the report's language.
    """
    header = report.header
    language = header.report_language
    return CalculationSummaryPresentation(
        language=language,
        brand=brand,
        title=_text(TITLE_LOCALE_KEY, language, modelo=modelo_title(str(header.modelo), language)),
        subtitle=period_words(header.period, language),
        notice_title=_text(NOTICE_TITLE_LOCALE_KEY, language),
        notice_body=header.local_calculation_notice,
        software_identity_notice=_software_identity_notice(header.software_identity_grade, language),
        facts=calculation_summary_facts(report),
        legend=_text(LEGEND_LOCALE_KEY, language),
        column_casilla=_text(COLUMN_CASILLA_LOCALE_KEY, language),
        column_concept=_text(COLUMN_CONCEPT_LOCALE_KEY, language),
        column_amount=_text(COLUMN_AMOUNT_LOCALE_KEY, language),
        sections=_sections(report),
        sources_heading=_text(SOURCES_HEADING_LOCALE_KEY, language),
        sources=calculation_summary_sources(report),
        resolutions_heading=_text(RESOLUTIONS_HEADING_LOCALE_KEY, language) if report.credit_resolutions else "",
        resolutions=calculation_summary_resolutions(report),
        signature_meaning=_text(SIGNATURE_MEANING_LOCALE_KEY, language),
        footer_notice=_text(FOOTER_NOTICE_LOCALE_KEY, language),
        page_counter_template=_text(PAGE_COUNTER_LOCALE_KEY, language),
    )


__all__ = [
    "INPUT_ORIGIN_LOCALE_KEYS",
    "REVISION_STATE_LOCALE_KEYS",
    "ROW_ORIGIN_LOCALE_KEYS",
    "VERIFICATION_OUTCOME_LOCALE_KEYS",
    "CalculationSummaryFact",
    "CalculationSummaryPresentation",
    "CalculationSummaryRow",
    "CalculationSummarySection",
    "CalculationSummarySourceGroup",
    "build_calculation_summary_presentation",
    "calculation_summary_document_facts",
    "calculation_summary_facts",
    "calculation_summary_resolutions",
    "calculation_summary_row_origin",
    "calculation_summary_sources",
    "exported_at_words",
]
