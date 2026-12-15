"""Every box of every saved form a review workbook draws shows its figure in its own type's format.

Each numeric box of each modelo's form is saved with a synthetic nonzero
figure: 1.234,56 € for money, 15,25 for a rate, 3 for a count, 1,5 for any
other figure. The workbook's form sheet must show money in euros, and a rate
the registry reads on a scale of 100 (a tipo medio "x 100", such as the 100's
0534 and 0535) as that same percentage: the cell holds the fraction 0,1525
under a percent format, so the spreadsheet's ``%`` never multiplies a figure
already multiplied by 100. A figure whose scale the registry does not declare
never takes a multiplying percent format.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from uuid import UUID

import pytest
from openpyxl import load_workbook
from openpyxl.cell.cell import Cell, MergedCell
from openpyxl.worksheet.worksheet import Worksheet

from .....application.export.review_form_data import ReviewFormValue, ReviewSavedForm
from .....application.export.review_snapshot import (
    CalculationReviewSelection,
    ReviewCalculationLifecycle,
    ReviewSnapshotContent,
    seal_review_snapshot,
)
from .....application.modelo.edit_value_grammar import ratio_unit
from .....application.storage.calc_sheets.records import TabName
from .....application.storage.calc_sheets.review_labels import ReviewWorkbookLabels
from .....application.storage.calc_sheets.review_workbook import build_review_workbook
from .....core.authority_grade import RegistryAuthorityGrade
from .....core.external_constants import OutputLanguage
from .....core.period import Period, PeriodError
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.calculations.registry.errors import RegistrySnapshotError, RegistryValidationError
from .....domain.calculations.registry.schema import RegistrySnapshot
from .....domain.calculations.registry.schema_surfaces import CasillaDefinition
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.modelos.calculation_revision import CalculationRevisionState
from .....domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from ..calc_sheets_xlsx import materialize_export_plan

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_EUROS = '[$-C0A]#,##0.00" €"'
_MONEY = Decimal("1234.56")
_RATE = Decimal("15.25")
_FRACTION = Decimal("0.1525")
_COUNT = Decimal(3)
_FIGURE = Decimal("1.5")
#: A ``%`` outside a quoted literal: the spreadsheet multiplies the cell's number by 100 to show it.
_MULTIPLYING_PERCENT = re.compile(r'%(?=(?:[^"]*"[^"]*")*[^"]*$)')


def _rate_scale(casilla: CasillaDefinition) -> Decimal | None:
    """The figure a rate box's percentage is divided by to give its fraction, or ``None`` when undeclared."""
    maximum = None if casilla.constraints is None else casilla.constraints.max_value
    if ratio_unit(str(casilla.data_type), maximum) is None:
        return None
    return Decimal(100) if maximum == 100 else Decimal(1)


def _saved_figure(casilla: CasillaDefinition) -> Decimal | None:
    data_type = str(casilla.data_type)
    if data_type == "money":
        return _MONEY
    if data_type == "ratio":
        scale = _rate_scale(casilla)
        return _FIGURE if scale is None else _RATE if scale == 100 else _FRACTION
    if data_type == "integer":
        return _COUNT
    if data_type == "decimal":
        return _FIGURE
    return None


def _snapshot_with_form(operation: PinnedAuthorityOperation, modelo_id: str, year: int) -> RegistrySnapshot | None:
    """The calculation-grade snapshot of ``year``'s first period with its saved form, or None when it has none."""
    revisions = operation.modelo_directory(modelo_id).revisions
    periods = dict.fromkeys(period for meta in revisions for period in meta.period_selector.periods_for_year(year))
    for period in periods:
        try:
            Period.from_year_and_code(year, period)
            snapshot = operation.snapshot(
                modelo_id, filing_year=year, period=period, grade=RegistryAuthorityGrade.CALCULATION
            )
        except (PeriodError, RegistrySnapshotError, RegistryValidationError):
            continue
        layout = operation.snapshot_form_layout(snapshot)
        if layout is None:
            return None
        return snapshot.model_copy(
            update={"revision": snapshot.revision.model_copy(update={"form_layouts": (layout,)})}
        )
    return None


def _form_sheet(
    snapshot: RegistrySnapshot, generation: str, saved: dict[str, Decimal], *, authority: PinnedAuthorityOperation
) -> Worksheet:
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=generation)
    review = seal_review_snapshot(
        ReviewSnapshotContent(
            schema_version=2,
            selection=CalculationReviewSelection(
                profile_id=UUID(int=1),
                work_unit_id="b" * 64,
                calculation_revision_id="c" * 64,
                modelo=snapshot.modelo.id,
                filing_year=snapshot.filing_year,
                period=snapshot.period,
                registry_snapshot_ref=snapshot.snapshot_ref,
                authority_generation=generation,
                registry_digest=rendering.registry_digest,
            ),
            calculation_lifecycle=ReviewCalculationLifecycle(
                state=CalculationRevisionState.BORRADOR, is_current_calculation=True, is_current_filing=False
            ),
            saved_form=ReviewSavedForm(
                rendering=rendering,
                scalars=tuple(ReviewFormValue(id=box, value=value) for box, value in saved.items()),
                bindings=(),
                contexts=(),
                records=(),
            ),
        )
    )
    plan = build_review_workbook(
        review,
        publication_id=UUID(int=snapshot.filing_year),
        exported_at=datetime(snapshot.filing_year + 1, 6, 30, tzinfo=UTC),
        label=ReviewWorkbookLabels(OutputLanguage.ES),
        language=OutputLanguage.ES,
        authority=authority,
    )
    return load_workbook(BytesIO(materialize_export_plan(plan)))[TabName.FORM.value]


def _box_cells(sheet: Worksheet, printed: set[str]) -> dict[str, list[Cell | MergedCell]]:
    """Each printed box number on the form sheet and the figure cell beside it."""
    cells: dict[str, list[Cell | MergedCell]] = {}
    for row_number, values in enumerate(sheet.iter_rows(values_only=True), 1):
        for column_number, value in enumerate(values, 1):
            if isinstance(value, str) and value in printed:
                cells.setdefault(value, []).append(sheet.cell(row=row_number, column=column_number + 1))
    return cells


def _shown_formats(
    snapshot: RegistrySnapshot, generation: str, *, authority: PinnedAuthorityOperation
) -> list[tuple[CasillaDefinition, Decimal, object, str]]:
    """Each numeric box printed on the form, its saved figure, and the cell's value and format."""
    casillas = {str(casilla.id): casilla for casilla in snapshot.revision.casillas}
    saved = {box: figure for box, casilla in casillas.items() if (figure := _saved_figure(casilla)) is not None}
    sheet = _form_sheet(snapshot, generation, saved, authority=authority)
    printing: dict[str, set[str]] = {}
    for placement in snapshot.revision.form_layouts[0].placements:
        if placement.box_number is not None:
            printing.setdefault(placement.box_number, set()).add(str(placement.casilla_id))
    # A number printed for more than one box (a repeated row's columns) cannot say which box a cell is.
    box_of = {
        number: next(iter(boxes))
        for number, boxes in printing.items()
        if len(boxes) == 1 and next(iter(boxes)) in saved
    }
    return [
        (casillas[box_of[number]], saved[box_of[number]], cell.value, cell.number_format)
        for number, cells in _box_cells(sheet, set(box_of)).items()
        for cell in cells
        if isinstance(cell.value, int | float)
    ]


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_every_box_of_every_saved_form_shows_its_own_type(year: int) -> None:
    checked: set[str] = set()
    wrong: list[tuple[str, str, str, object, str]] = []
    with bundled_indexed_authority().operation() as operation:
        generation = operation.pin().logical_generation
        for modelo_id in operation.modelo_ids():
            snapshot = _snapshot_with_form(operation, modelo_id, year)
            if snapshot is None:
                continue
            for casilla, figure, value, pattern in _shown_formats(snapshot, generation, authority=operation):
                checked.add(modelo_id)
                data_type = str(casilla.data_type)
                multiplies = _MULTIPLYING_PERCENT.search(pattern) is not None
                if data_type == "money":
                    correct = pattern == _EUROS and Decimal(str(value)) == figure
                elif data_type == "ratio" and _rate_scale(casilla) is not None:
                    # A percent format only ever holds a fraction (the saved rate, or the one the design prints),
                    # so it never multiplies a figure already multiplied by 100.
                    correct = abs(Decimal(str(value))) <= 1 if multiplies else Decimal(str(value)) == figure
                else:
                    correct = not multiplies
                if not correct:
                    wrong.append((modelo_id, str(casilla.id), data_type, value, pattern))
    assert not wrong, wrong
    assert {"100", "303"} <= checked, sorted(checked)


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_the_100_tipos_medios_show_the_figure_their_formula_multiplies_by_100(year: int) -> None:
    """[0534] = [0532] x 100 / [0505]: a tipo medio of 15,25 shows 15,25 %, never 1525 %."""
    with bundled_indexed_authority().operation() as operation:
        snapshot = _snapshot_with_form(operation, "100", year)
        assert snapshot is not None
        shown = {
            str(casilla.id): (value, pattern)
            for casilla, _figure, value, pattern in _shown_formats(
                snapshot, operation.pin().logical_generation, authority=operation
            )
        }
    for box in ("0534", "0535"):
        assert shown[box] == (0.1525, '[$-C0A]0.00"\N{NO-BREAK SPACE}"%'), (box, shown[box])
    # The cuota diferencial, the result and the result to pay or refund are amounts, shown in euros.
    for box in ("0610", "0670", "RESINGDEV"):
        if box in shown:
            assert shown[box] == (1234.56, _EUROS), (box, shown[box])
    assert {"0610", "0670"} <= set(shown)
