"""Real workbook serialization of the shared saved-review plan."""

from datetime import UTC, datetime
from io import BytesIO
from uuid import UUID

import pytest
from openpyxl import load_workbook

from .....application.export.review_snapshot import ReviewSnapshotContent, seal_review_snapshot
from .....application.storage.calc_sheets.review_labels import ReviewWorkbookLabels
from .....application.storage.calc_sheets.review_workbook import build_review_workbook
from .....application.storage.calc_sheets.tests.review_fixture import review_label, review_snapshot
from .....core.external_constants import OutputLanguage
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from ..calc_sheets_xlsx import materialize_export_plan

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]


def test_review_serialization_preserves_literals_dates_values_and_editable_notes(
    operation: PinnedAuthorityOperation,
) -> None:
    plan = build_review_workbook(
        review_snapshot(),
        publication_id=UUID(int=2),
        exported_at=datetime(2026, 10, 5, tzinfo=UTC),
        label=review_label,
        language=OutputLanguage.ES,
        authority=operation,
    )
    payload = materialize_export_plan(plan)
    workbook = load_workbook(BytesIO(payload))
    assert workbook.sheetnames == ["Guía", "Cálculos", "Detalle", "Procedencia", "Evidencia", "Entradas"]
    assert workbook["Cálculos"]["D5"].value == 25.2
    assert workbook["Cálculos"]["B5"].value == "29"
    assert workbook["Detalle"]["D5"].data_type == "s"
    assert workbook["Detalle"]["D5"].value == '=IMPORTXML("https://example.invalid", "x")'
    assert workbook["Detalle"]["A5"].value == datetime(2026, 1, 12)
    assert workbook["Detalle"]["A4"].value == "Booked date"
    assert workbook["Detalle"]["G5"].value == 145.2
    assert workbook["Detalle"].freeze_panes == "B5"
    assert workbook["Entradas"].protection.sheet is False
    assert workbook["Entradas"]["B5"].fill.fgColor.rgb == "FFFFF8E1"
    assert materialize_export_plan(plan) == payload


def test_ledger_materialization_has_no_fake_modelo_metadata(operation: PinnedAuthorityOperation) -> None:
    plan = build_review_workbook(
        review_snapshot(ledger_only=True),
        publication_id=UUID(int=2),
        exported_at=datetime(2026, 10, 5, tzinfo=UTC),
        label=review_label,
        language=OutputLanguage.ES,
        authority=operation,
    )
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)))
    assert "Cálculos" not in workbook.sheetnames
    assert workbook.properties.title == "Ledger"


def test_spanish_review_file_reads_as_words_with_no_identifier_or_digest(operation: PinnedAuthorityOperation) -> None:
    """Open the produced file: headings and values are words, linked records are named, no id or digest remains."""
    snapshot = review_snapshot()
    original = snapshot.ledger_rows[0]
    row = type(original).model_validate(
        {
            **original.model_dump(),
            "direction": "OUTGOING",
            "business_classification": "BUSINESS",
            "lifecycle_state": "ACTIVE",
            "description": "Material de oficina",
            "counterparty": "Papelería Sol",
            "invoice_id": "9" * 64,
        }
    )
    content = ReviewSnapshotContent.model_validate(
        {**snapshot.model_dump(exclude={"snapshot_digest"}), "ledger_rows": (row,)}
    )
    sealed = seal_review_snapshot(content)
    plan = build_review_workbook(
        sealed,
        publication_id=UUID(int=2),
        exported_at=datetime.fromtimestamp(1_780_000_000, UTC),
        label=ReviewWorkbookLabels(OutputLanguage.ES),
        language=OutputLanguage.ES,
        invoice_names={"9" * 64: "F-12 · Papelería Sol · 2026-01-10"},
        authority=operation,
    )
    workbook = load_workbook(BytesIO(materialize_export_plan(plan)))
    detalle = workbook["Detalle"]
    headers = [cell.value for cell in detalle[4]]
    values = dict(zip(headers, (cell.value for cell in detalle[5]), strict=True))
    assert headers[:4] == ["Fecha contable", "Fecha valor", "Descripción", "Contraparte"]
    assert values["Entrada o salida"] == "Salida"
    assert values["Clasificación empresarial"] == "Empresarial"
    assert values["Estado"] == "Activo"
    assert values["Factura vinculada"] == "F-12 · Papelería Sol · 2026-01-10"
    assert values["Resultados guardados"] == "Casilla 29"
    calculos = workbook["Cálculos"]
    assert [cell.value for cell in calculos[4]] == [
        "Apartado",
        "Casilla",
        "Concepto",
        "Importe",
        "Cómo se obtuvo",
        "Nota del cálculo",
    ]
    text = " ".join(str(cell.value) for sheet in workbook for line in sheet for cell in line if cell.value is not None)
    for hidden in ("9" * 12, "1" * 12, "f" * 12, "c" * 12, "e" * 12, sealed.snapshot_digest[:12], "invoice-1"):
        assert hidden not in text
    for token in ("OUTGOING", "BUSINESS", "ACTIVE", "ledger_row", "missing"):
        assert token not in text.split()
