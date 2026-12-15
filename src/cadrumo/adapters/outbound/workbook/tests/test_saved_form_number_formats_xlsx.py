"""Every box on a saved 303's form sheet shows its figure in the format of its own declared type.

The figures are synthetic and stated by hand: a 1.000,00 € base taxed at the
design's 21 % tipo gives 210,00 €; 500,00 € at a saved 21 % gives 105,00 €;
the State's share is 100 % of a 681,00 € result. A rate cell holds the fraction
and shows the percentage, so ``21 %`` is the number 0,21 and never ``2100 %``.
A box the design fixes as a file constant of zeros (the 303's 151 and 17) is a
placeholder, not a rate: its cell stays empty, with no number and no format.
"""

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
    ReviewAmount,
    ReviewCalculationLifecycle,
    ReviewContribution,
    ReviewSnapshotContent,
    ReviewSourceKind,
    seal_review_snapshot,
)
from .....application.modelo.work_form_context import export_decimal_index
from .....application.storage.calc_sheets.records import TabName
from .....application.storage.calc_sheets.review_labels import ReviewWorkbookLabels
from .....application.storage.calc_sheets.review_workbook import build_review_workbook
from .....core.external_constants import OutputLanguage
from .....domain.calculations.registry.authority import bundled_indexed_authority
from .....domain.calculations.registry.schema import RegistrySnapshot
from .....domain.calculations.registry.schema_form_layouts import (
    FormCellKind,
    FormFieldBlock,
    FormGridBlock,
    FormLayoutDefinition,
)
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.modelos.calculation_revision import CalculationRevisionState
from .....domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from ..calc_sheets_xlsx import materialize_export_plan

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_PERCENT = '[$-C0A]0"\N{NO-BREAK SPACE}"%'
_EUROS = '[$-C0A]#,##0.00" €"'

#: Hand-stated saved figures by box. A box an edition does not declare is left out of that edition; where
#: the edition's design fixes a box (such as 08 or 17), the form shows the design's figure or its placeholder.
_SAVED: dict[str, Decimal] = {
    "07": Decimal("1000.00"),
    "08": Decimal("21"),
    "09": Decimal("210.00"),
    "165": Decimal("500.00"),
    "166": Decimal("21"),
    "167": Decimal("105.00"),
    "153": Decimal("200.00"),
    "154": Decimal("5"),
    "155": Decimal("10.00"),
    "16": Decimal("300.00"),
    "17": Decimal("0"),
    "18": Decimal("0.00"),
    "65": Decimal("100"),
    "66": Decimal("681.00"),
}

#: What each named box's cell holds and how it shows, worked out by hand from ``_SAVED`` and the design's tipos.
_EXPECTED: dict[str, tuple[float, str]] = {
    "08": (0.21, _PERCENT),
    "65": (1, _PERCENT),
    "66": (681, _EUROS),
    "153": (200, _EUROS),
    "165": (500, _EUROS),
    "166": (0.21, _PERCENT),
    "167": (105, _EUROS),
    "16": (300, _EUROS),
}

#: Boxes some editions fix as the file constant ``00000``: a placeholder the file always carries, never a rate.
_PLACEHOLDER_BOXES = ("151", "17")


def _unscaled_zero_constants(layout: FormLayoutDefinition) -> set[str]:
    """The boxes the layout fixes with a literal of zeros alone and no declared scale of its own.

    Where the edition's export field emits the box with implied decimals, the
    file carries the box's own figure and the zeros read as one; only a box the
    record design fixes as a bare constant is a placeholder.
    """
    fixed: set[str] = set()
    for page in layout.pages:
        for section in page.sections:
            for block in section.blocks:
                if (
                    isinstance(block, FormFieldBlock)
                    and block.casilla_id is not None
                    and block.design_constant is not None
                    and block.literal_decimals is None
                    and set(block.design_constant) == {"0"}
                ):
                    fixed.add(block.casilla_id)
                elif isinstance(block, FormGridBlock):
                    fixed.update(
                        cell.casilla_id
                        for row in block.rows
                        for cell in row.cells
                        if cell.kind is FormCellKind.DESIGN_CONSTANT
                        and cell.casilla_id is not None
                        and cell.literal is not None
                        and cell.literal_decimals is None
                        and set(cell.literal) == {"0"}
                    )
    return fixed


def _review(snapshot: RegistrySnapshot, generation: str, year: int, period: str) -> ReviewSnapshotContent:
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=generation)
    declared = {str(casilla.id): casilla for casilla in snapshot.revision.casillas}
    saved = {box: value for box, value in _SAVED.items() if box in declared}
    return ReviewSnapshotContent(
        schema_version=2,
        selection=CalculationReviewSelection(
            profile_id=UUID(int=1),
            work_unit_id="b" * 64,
            calculation_revision_id="c" * 64,
            modelo="303",
            filing_year=year,
            period=period,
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
        amounts=tuple(
            ReviewAmount(
                amount_id=f"amount-{box}",
                casilla_id=box,
                value=value,
                unit=str(declared[box].data_type),
                currency="EUR",
                rounding="0.01 HALF_UP",
                contribution_ids=("entered",),
            )
            for box, value in saved.items()
        ),
        contributions=(
            ReviewContribution(contribution_id="entered", kind=ReviewSourceKind.MANUAL_INPUT, source_id="f"),
        ),
    )


def _box_cells(sheet: Worksheet, printed: set[str]) -> dict[str, list[Cell | MergedCell]]:
    """Each printed box number on the form sheet and the figure cell beside it."""
    cells: dict[str, list[Cell | MergedCell]] = {}
    for row_number, values in enumerate(sheet.iter_rows(values_only=True), 1):
        for column_number, value in enumerate(values, 1):
            if isinstance(value, str) and value in printed:
                cells.setdefault(value, []).append(sheet.cell(row=row_number, column=column_number + 1))
    return cells


@pytest.mark.parametrize("period", ["1T", "4T"])
@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_saved_303_form_formats_each_box_by_its_own_type(year: int, period: str) -> None:
    with bundled_indexed_authority().operation() as operation:
        snapshot = operation.snapshot("303", filing_year=year, period=period)
        # A calculation saves its edition's separately published form with it, as the calculation does.
        layout = operation.form_layout("303", snapshot.revision.id)
        assert layout is not None
        snapshot = snapshot.model_copy(
            update={"revision": snapshot.revision.model_copy(update={"form_layouts": (layout,)})}
        )
        review = seal_review_snapshot(_review(snapshot, operation.pin().logical_generation, year, period))
        plan = build_review_workbook(
            review,
            publication_id=UUID(int=9),
            exported_at=datetime(year, 12, 31, tzinfo=UTC),
            label=ReviewWorkbookLabels(OutputLanguage.ES),
            language=OutputLanguage.ES,
            authority=operation,
        )
    sheet = load_workbook(BytesIO(materialize_export_plan(plan)))[TabName.FORM.value]
    casillas = {str(casilla.id): casilla for casilla in snapshot.revision.casillas}
    box_of = {
        placement.box_number: str(placement.casilla_id)
        for placement in snapshot.revision.form_layouts[0].placements
        if placement.box_number is not None and placement.box_number
    }
    shown = _box_cells(sheet, set(box_of))
    assert shown, "the form sheet prints no box"

    # Every printed figure carries its own box's format: a rate a percentage of its fraction, money in euros.
    for number, cells in shown.items():
        casilla = casillas[box_of[number]]
        for cell in cells:
            if not isinstance(cell.value, int | float):
                continue
            if str(casilla.data_type) == "ratio":
                assert cell.number_format.endswith('"\N{NO-BREAK SPACE}"%'), (number, cell.number_format)
                assert cell.value <= 1, (number, cell.value)
            elif str(casilla.data_type) == "money":
                assert cell.number_format == _EUROS, (number, cell.number_format)
            else:
                assert "%" not in cell.number_format, (number, cell.number_format)

    # The boxes the 303 export showed shifted, each by hand.
    for number, expected in _EXPECTED.items():
        if number not in shown:
            continue
        actual = [(cell.value, cell.number_format) for cell in shown[number]]
        assert actual == [expected], (number, actual)

    # A placeholder box of the design is left empty, as the editor form shows it: no figure and no rate claimed.
    placeholders = _unscaled_zero_constants(layout) - set(export_decimal_index(snapshot.revision))
    for number in placeholders & set(_PLACEHOLDER_BOXES):
        actual = [(cell.value, cell.number_format) for cell in shown[number]]
        assert actual == [(None, "General")], (number, actual)
