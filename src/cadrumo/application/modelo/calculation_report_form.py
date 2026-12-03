"""Where the official form prints each casilla of a calculation report, and what its design fixes.

A calculation report is read beside the official model, so its rows follow the
model's own sequence: the edition's form layout lists the pages, parts and boxes
in the order the design prints them, which puts the bases and cuotas before the
result they settle. The heading of the part that prints a box is the heading the
workbench shows for it, in the report's language.

The layout also carries the boxes whose value the official design fixes, such as
the tipo a 303 prints beside each base. Their figure is the design's literal read
at the scale the export field declares, exactly as the workbench reads it, so the
report shows the rate the form prints rather than the engine's placeholder.

A revision without a usable layout keeps the registry's order under one heading.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from ...core.casilla_id import CasillaId
from ...core.external_constants import OutputLanguage
from ...domain.calculations.registry.modelo_localization import form_heading_edition_locale_key
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.calculations.registry.schema_form_layouts import (
    FormCellKind,
    FormFieldBlock,
    FormGridBlock,
    FormLayoutDefinition,
    FormSectionDefinition,
)
from .calculation_report import SECTION_OFF_FORM_LOCALE_KEY, SECTION_UNNAMED_LOCALE_KEY, report_catalogue_text
from .printed_boxes import printed_boxes
from .work_form_context import export_decimal_index
from .work_form_localization import localized_casilla_label, localized_heading
from .work_form_rates import read_design_value


@dataclass(frozen=True, slots=True)
class ReportFormPlacement:
    """Where one casilla sits in the printed sequence, and the heading of its part."""

    position: int
    section_heading: str


@dataclass(frozen=True, slots=True)
class ReportFormReading:
    """The printed sequence, numbers, part headings, served labels and design-fixed figures of one revision's form.

    ``placements`` and ``design_values`` are empty for a revision without a
    usable layout; ``labels`` holds the served label of every casilla that has
    one in the report's language. ``printed_numbers`` holds the number the form
    prints for each box; a working figure the form does not print has none, so
    no registry key stands in for a box number. ``off_form_heading`` heads the
    rows the form does not print, or every row when there is no layout.
    """

    placements: Mapping[CasillaId, ReportFormPlacement]
    printed_numbers: Mapping[CasillaId, str]
    design_values: Mapping[CasillaId, Decimal]
    labels: Mapping[CasillaId, str]
    off_form_heading: str


def _section_heading(
    modelo: str,
    layout: FormLayoutDefinition,
    section: FormSectionDefinition,
    *,
    fallback: str,
    language: OutputLanguage,
) -> str:
    return localized_heading(
        section.heading_key,
        section.official_heading,
        fallback,
        language,
        edition_key=form_heading_edition_locale_key(modelo, layout.revision_id, section.heading_key),
    ).text


def _design_literals(layout: FormLayoutDefinition) -> dict[CasillaId, tuple[str, int | None]]:
    """The literal and declared scale of every box the design fixes, by casilla."""
    literals: dict[CasillaId, tuple[str, int | None]] = {}
    for page in layout.pages:
        for section in page.sections:
            for block in section.blocks:
                if (
                    isinstance(block, FormFieldBlock)
                    and block.casilla_id is not None
                    and block.design_constant is not None
                ):
                    literals.setdefault(block.casilla_id, (block.design_constant, block.literal_decimals))
                elif isinstance(block, FormGridBlock):
                    for row in block.rows:
                        for cell in row.cells:
                            if (
                                cell.kind is FormCellKind.DESIGN_CONSTANT
                                and cell.casilla_id is not None
                                and cell.literal is not None
                            ):
                                literals.setdefault(cell.casilla_id, (cell.literal, cell.literal_decimals))
    return literals


def report_form_reading(
    snapshot: RegistrySnapshot,
    layout: FormLayoutDefinition | None,
    *,
    language: OutputLanguage,
    ejercicio: int,
) -> ReportFormReading:
    """Read the printed sequence, part headings, labels and design-fixed figures of ``snapshot``'s form.

    ``snapshot`` is the :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`
    of the edition the calculation was made under.

    A part whose heading neither the catalogue nor the design names takes the
    general heading, so no layout token reaches a page.

    Raises:
        CalculationSummaryChromeUnavailableError: The catalogue lacks a general
            heading in ``language``.
    """
    unnamed_heading = report_catalogue_text(SECTION_UNNAMED_LOCALE_KEY, language)
    labels: dict[CasillaId, str] = {}
    for casilla in snapshot.revision.casillas:
        label = localized_casilla_label(casilla, language, ejercicio=ejercicio)
        if label is not None:
            labels[casilla.id] = label.text
    printed_numbers = MappingProxyType(dict(printed_boxes(snapshot.revision, layout).numbers))
    if layout is None:
        return ReportFormReading(
            placements=MappingProxyType({}),
            printed_numbers=printed_numbers,
            design_values=MappingProxyType({}),
            labels=MappingProxyType(labels),
            off_form_heading=unnamed_heading,
        )
    sections = {(page.id, section.id): section for page in layout.pages for section in page.sections}
    modelo = str(snapshot.modelo.id)
    headings: dict[tuple[str, str], str] = {}
    placements: dict[CasillaId, ReportFormPlacement] = {}
    for position, (casilla_id, address) in enumerate(layout.casilla_sections().items()):
        if address not in headings:
            headings[address] = _section_heading(
                modelo, layout, sections[address], fallback=unnamed_heading, language=language
            )
        placements[casilla_id] = ReportFormPlacement(position=position, section_heading=headings[address])
    decimals = export_decimal_index(snapshot.revision)
    design_values: dict[CasillaId, Decimal] = {}
    for casilla_id, (literal, literal_decimals) in _design_literals(layout).items():
        value = read_design_value(
            literal, literal_decimals if literal_decimals is not None else decimals.get(casilla_id)
        )
        if value is not None:
            design_values[casilla_id] = value
    return ReportFormReading(
        placements=MappingProxyType(placements),
        printed_numbers=printed_numbers,
        design_values=MappingProxyType(design_values),
        labels=MappingProxyType(labels),
        off_form_heading=report_catalogue_text(SECTION_OFF_FORM_LOCALE_KEY, language),
    )


__all__ = [
    "ReportFormPlacement",
    "ReportFormReading",
    "report_form_reading",
]
