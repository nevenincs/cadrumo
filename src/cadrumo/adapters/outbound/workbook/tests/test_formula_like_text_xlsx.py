"""Text that looks like a formula stays text in the delivered workbook.

The workbook is read back through ``openpyxl`` and its sheet XML: a literal value
must be a string cell with no ``<f>`` element, and a formula-like one also carries
the hidden quote prefix so a spreadsheet program keeps it as text when the person
edits the cell or saves the sheet onward as CSV.
"""

from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from .....application.storage.calc_sheets.records import (
    SheetCellAddress,
    SheetExportPlan,
    SheetGuideContent,
    SheetTemplatePreviewMetadata,
    SheetValueCell,
    TabName,
)
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_covering
from ..calc_sheets_xlsx import materialize_export_plan

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_INJECTION = '=IMPORTXML("https://example.invalid", "x")'


def _plan(*texts: str) -> SheetExportPlan[SheetTemplatePreviewMetadata]:
    return SheetExportPlan[SheetTemplatePreviewMetadata](
        metadata=SheetTemplatePreviewMetadata(
            kind="template_preview",
            modelo_id="232",
            revision_id=revision_covering("232", _YEAR).id,
            preview_year=_YEAR,
            preview_period="0A",
            template_digest="a" * 64,
            engine_version="test",
            title="Ejemplo ficticio",
            exported_at=datetime(_YEAR, 10, 6, tzinfo=UTC),
        ),
        human_presentation=True,
        tabs=(TabName.FORM,),
        value_cells=tuple(
            SheetValueCell(address=SheetCellAddress.at(TabName.FORM, row, 1), value=text, role="operator_input")
            for row, text in enumerate(texts, start=1)
        ),
        guide=SheetGuideContent(title="Ejemplo ficticio", paragraphs=("No válido para presentar.",)),
    )


def test_formula_like_text_is_written_as_quoted_text_and_plain_text_is_untouched() -> None:
    payload = materialize_export_plan(_plan(_INJECTION, "@SUM(A1)", "-12.50", "Ingresos"))

    sheet = load_workbook(BytesIO(payload))[TabName.FORM.value]
    cells = [sheet.cell(row=row, column=1) for row in range(1, 5)]
    with ZipFile(BytesIO(payload)) as archive:
        sheets_xml = "\n".join(
            archive.read(name).decode("utf-8") for name in archive.namelist() if name.startswith("xl/worksheets/")
        )

    assert [cell.value for cell in cells] == [_INJECTION, "@SUM(A1)", "-12.50", "Ingresos"]
    assert [cell.data_type for cell in cells] == ["s", "s", "s", "s"]
    assert [cell.quotePrefix for cell in cells] == [True, True, False, False]
    assert "<f>" not in sheets_xml
