"""How a calculation report reads the official form: printed order, part headings and design-fixed rates.

Every supported filing year is enumerated from the registry envelope and read
through the published authority, so each Modelo 303 edition answers for itself
whether its design prints the IVA rates beside the bases.
"""

from __future__ import annotations

import re
from decimal import Decimal

import pytest

from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_form_layouts import (
    FormCellKind,
    FormFieldBlock,
    FormGridBlock,
    FormLayoutDefinition,
)
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..calculation_report import SECTION_OFF_FORM_LOCALE_KEY, SECTION_UNNAMED_LOCALE_KEY, report_catalogue_text
from ..calculation_report_form import ReportFormReading, report_form_reading

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_M303 = "303"
_RATE_BOXES = ("02", "05", "08")
# The super-reduced, reduced and general IVA rates the official Modelo 303
# design prints beside the bases in boxes 01, 04 and 07.
_PRINTED_RATES = {"02": Decimal("4.00"), "05": Decimal("10.00"), "08": Decimal("21.00")}
_BOX_NUMBER = re.compile(r"\d{1,4}[A-Z]?")
# Registry shorthand a person cannot read: "4pct" for a rate, "RG" for the
# regimen general, "ops" and "excl" abbreviations, an English "tier".
# A printed part number such as "Devengo (2)" or "5. Régimen general".
_FORM_PART_NUMBER = re.compile(r"\(\d+\)|^\d+\.\s")
_REGISTRY_NOTATION = re.compile(r"\dpct\b|\bRG\b|\bops\b|\bexcl\b|\btier\b")


# The record design's shorthand: "RS - 4T", "Reg. Deducc. Diferenc.", "Base impon.", "Cuota deduc.".
_DESIGN_ABBREVIATION = re.compile(
    r"\bRS - |\b(?:Reg|Deducc|Diferenc|ded|deduc|impon|Operac|Adquisic|intracomun|Compensac|rég)\."
)


def _design_constant_boxes(layout: FormLayoutDefinition) -> set[str]:
    boxes: set[str] = set()
    for page in layout.pages:
        for section in page.sections:
            for block in section.blocks:
                if (
                    isinstance(block, FormFieldBlock)
                    and block.design_constant is not None
                    and block.casilla_id is not None
                ):
                    boxes.add(block.casilla_id)
                elif isinstance(block, FormGridBlock):
                    boxes.update(
                        cell.casilla_id
                        for row in block.rows
                        for cell in row.cells
                        if cell.kind is FormCellKind.DESIGN_CONSTANT and cell.casilla_id is not None
                    )
    return boxes


def _form_303(operation: PinnedAuthorityOperation, year: int) -> tuple[ReportFormReading, bool]:
    period = Period.from_year_and_code(year, "1T").registry_token
    selected = operation.revision_for_context(_M303, filing_year=year, period=period)
    snapshot = operation.snapshot(
        _M303,
        filing_year=year,
        period=period,
        revision_id=selected.id,
        grade=selected.effective_authority_grade,
    )
    layout = operation.form_layout(_M303, selected.id)
    design_rates = layout is not None and bool(set(_RATE_BOXES) & _design_constant_boxes(layout))
    return report_form_reading(snapshot, layout, language=OutputLanguage.ES, ejercicio=year), design_rates


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_303_shows_the_rate_its_own_design_prints(operation: PinnedAuthorityOperation, year: int) -> None:
    """An edition whose design prints the rates shows exactly those; one that does not leaves them to the calculation."""
    form, design_rates = _form_303(operation, year)

    if design_rates:
        assert {box: form.design_values[box] for box in _RATE_BOXES} == _PRINTED_RATES
    else:
        assert not set(_RATE_BOXES) & set(form.design_values)


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_303_reads_in_printed_order_under_worded_part_headings(
    operation: PinnedAuthorityOperation, year: int
) -> None:
    """The bases precede their cuotas, and every part is headed in words rather than a layout token."""
    form, _ = _form_303(operation, year)

    positions = {casilla: placement.position for casilla, placement in form.placements.items()}
    assert positions["01"] < positions["03"]
    assert positions["07"] < positions["09"]
    assert len(set(positions.values())) == len(positions)
    for placement in form.placements.values():
        assert placement.section_heading.strip()
        assert "_" not in placement.section_heading
        # The form numbers its parts on paper; the report heads them in words alone.
        assert not _FORM_PART_NUMBER.search(placement.section_heading), placement.section_heading
    assert form.labels["01"].strip()
    assert form.off_form_heading == report_catalogue_text(SECTION_OFF_FORM_LOCALE_KEY, OutputLanguage.ES)


def test_a_revision_without_a_layout_keeps_one_general_heading(operation: PinnedAuthorityOperation) -> None:
    """No layout means no placements, no design figures, and the general heading for every row."""
    year = filing_year_envelope().years[-1]
    period = Period.from_year_and_code(year, "1T").registry_token
    selected = operation.revision_for_context(_M303, filing_year=year, period=period)
    snapshot = operation.snapshot(
        _M303, filing_year=year, period=period, revision_id=selected.id, grade=selected.effective_authority_grade
    )

    form = report_form_reading(snapshot, None, language=OutputLanguage.EN, ejercicio=year)

    assert not form.placements
    assert not form.design_values
    assert form.labels
    assert form.off_form_heading == report_catalogue_text(SECTION_UNNAMED_LOCALE_KEY, OutputLanguage.EN)


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_303_names_its_boxes_by_printed_number_and_served_words(
    operation: PinnedAuthorityOperation, year: int
) -> None:
    """Only a box the form prints carries a number, and no served Spanish label reads in registry shorthand."""
    form, _ = _form_303(operation, year)

    assert form.printed_numbers["01"] == "01"
    assert all(_BOX_NUMBER.fullmatch(number) for number in form.printed_numbers.values())
    assert [label for label in form.labels.values() if _REGISTRY_NOTATION.search(label)] == []
    assert [label for label in form.labels.values() if _DESIGN_ABBREVIATION.search(label)] == []
