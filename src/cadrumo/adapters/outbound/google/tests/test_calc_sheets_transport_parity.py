"""One plan, two transports, the same cells: online payload against offline workbook.

The export decision allows two transports and forbids either of them adding
structure the plan does not declare. This gate holds them to that offline, with no
Google call: the online ``values.batchUpdate`` payload is assembled in memory and
compared, cell by cell, against the ``.xlsx`` payload the offline materializer
produces from the same plan.

It lives beside the online adapter because the payload assembly it reads is that
adapter's own, and it consumes the offline materializer through its public
function. Numeric display values and literal strings compare directly, while an online
blank matches a cell the offline workbook left empty.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook

from .....application.storage.calc_sheets.engine import build_export_plan
from .....application.storage.calc_sheets.records import (
    SheetCellAddress,
    SheetExportPlan,
    SheetGuideContent,
    SheetTemplatePreviewMetadata,
    SheetValueCell,
    TabName,
)
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_covering
from .....domain.calculations.registry.tests.published_authority import published_snapshot
from ...workbook.calc_sheets_xlsx import materialize_export_plan
from ..calc_sheets_apply import developer_metadata_pairs, plan_value_payload
from ..calc_sheets_apply_values import (
    build_formula_data,
    written_cell_values,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_COVERED = [("130", _YEAR, "1T", date(_YEAR, 4, 1)), ("303", _YEAR, "1T", date(_YEAR, 4, 1))]


def test_human_template_preview_preserves_zero_and_blank_without_technical_metadata() -> None:
    plan = SheetExportPlan[SheetTemplatePreviewMetadata](
        metadata=SheetTemplatePreviewMetadata(
            kind="template_preview",
            modelo_id="232",
            revision_id=revision_covering("232", _YEAR).id,
            preview_year=_YEAR,
            preview_period="0A",
            template_digest="a" * 64,
            engine_version="test",
            title=f"Modelo 232 · Ejemplo ficticio {_YEAR}",
            exported_at=datetime(_YEAR, 10, 6, tzinfo=UTC),
        ),
        human_presentation=True,
        tabs=(TabName.FORM,),
        value_cells=tuple(
            SheetValueCell(address=SheetCellAddress.at(TabName.FORM, row, 1), value=value, role="operator_input")
            for row, value in enumerate(("Ejemplo ficticio", Decimal(0), None), start=1)
        ),
        guide=SheetGuideContent(title="Ejemplo ficticio", paragraphs=("No válido para presentar.",)),
    )
    online_values = written_cell_values(plan_value_payload(plan))
    offline_values = _offline_cell_values(materialize_export_plan(plan))
    assert all(offline_values.get(address, "") == value for address, value in online_values.items())
    assert offline_values == {"'Modelo'!A1": "Ejemplo ficticio", "'Modelo'!A2": 0}
    assert developer_metadata_pairs(plan) == []


def _plan(modelo: str, year: int, period: str, on: date, *, authority: GovernedFactSource) -> SheetExportPlan:
    return build_export_plan(published_snapshot(modelo, filing_year=year, period=period, on=on), authority=authority)


def _offline_cell_values(payload: bytes) -> dict[str, object]:
    """Read every filled cell of an offline workbook, keyed by qualified address."""
    book = load_workbook(BytesIO(payload))
    values: dict[str, object] = {}
    for title in book.sheetnames:
        sheet = book[title]
        tab = TabName(title)
        for row in sheet.iter_rows():
            for cell in row:
                if cell.value is None:
                    continue
                values[SheetCellAddress.at(tab, cell.row, cell.column).qualified()] = cell.value
    return values


@pytest.mark.parametrize(("modelo", "year", "period", "on"), _COVERED)
def test_offline_workbook_writes_exactly_the_online_payload_cells(
    modelo: str, year: int, period: str, on: date, operation: PinnedAuthorityOperation
) -> None:
    plan = _plan(modelo, year, period, on, authority=operation)
    online_payload = plan_value_payload(plan) + build_formula_data(plan.formula_cells)
    online_values = written_cell_values(online_payload)
    online_addresses = frozenset(online_values)

    offline_values = _offline_cell_values(materialize_export_plan(plan))

    # Nothing the online transport would write is missing or different offline.
    assert all(offline_values.get(address, "") == value for address, value in online_values.items())
    # And nothing the plan does not declare appears offline: no extra tab, no
    # extra metadata row, no cell the online workbook would not have.
    assert set(offline_values) <= online_addresses


@pytest.mark.parametrize(("modelo", "year", "period", "on"), _COVERED)
def test_both_transports_carry_the_same_formula_at_the_same_address(
    modelo: str, year: int, period: str, on: date, operation: PinnedAuthorityOperation
) -> None:
    plan = _plan(modelo, year, period, on, authority=operation)
    online_formulas = written_cell_values(build_formula_data(plan.formula_cells))

    offline_values = _offline_cell_values(materialize_export_plan(plan))
    offline_formulas = {
        address: value for address, value in offline_values.items() if isinstance(value, str) and value.startswith("=")
    }

    assert online_formulas
    assert offline_formulas == online_formulas


@pytest.mark.parametrize(("modelo", "year", "period", "on"), _COVERED)
def test_both_transports_create_the_same_tabs(
    modelo: str, year: int, period: str, on: date, operation: PinnedAuthorityOperation
) -> None:
    plan = _plan(modelo, year, period, on, authority=operation)

    book = load_workbook(BytesIO(materialize_export_plan(plan)))

    # The online adapter creates its spreadsheet with exactly this tab list.
    assert book.sheetnames == [tab.value for tab in plan.tabs]
