"""Saved comparison plans preserve exact detail and readable localized presentation."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from ....core.external_constants import OutputLanguage
from ...storage.calc_sheets.records import TabName
from ..reconciliation_export import build_modelo_reconciliation_export_plan
from ..reconciliation_export_labels import ReconciliationWorkbookLabels
from ..reconciliation_list_operation import (
    ModeloReconciliationHistoryProjection,
    ModeloReconciliationListEntryProjection,
)
from ..reconciliation_records import ModeloReconciliationAdvisory, ModeloReconciliationDiffKind
from .reconciliation_fixture import RECONCILIATION_PROFILE_FIXTURE, reconciliation_history_entry_fixture

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def reconciliation_projection_fixture() -> ModeloReconciliationHistoryProjection:
    entry = reconciliation_history_entry_fixture(event_id="a" * 64)
    difference = entry.diffs[0].model_copy(
        update={
            "diff_kind": ModeloReconciliationDiffKind.TOTAL,
            "legal_refs": ("saved-law",),
            "source_refs": ("saved-source",),
            "work_unit_value": "100.000",
            "evidence_value": "",
        }
    )
    entry = entry.model_copy(
        update={
            "diffs": (difference,),
            "advisory_count": 1,
            "advisories": (
                ModeloReconciliationAdvisory(
                    code="totals_not_reconciled",
                    message="=not a spreadsheet formula",
                    context={"reason": "missing_evidence"},
                ),
            ),
        }
    )
    return ModeloReconciliationHistoryProjection(
        profile_id=RECONCILIATION_PROFILE_FIXTURE,
        reconciliation_count=1,
        reconciliations=(ModeloReconciliationListEntryProjection.from_history_entry(entry),),
    )


def reconciliation_plan_fixture(projection: ModeloReconciliationHistoryProjection):
    return build_modelo_reconciliation_export_plan(
        projection,
        publication_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        exported_at=datetime(2026, 10, 7, tzinfo=UTC),
        label=lambda key: key,
    )


def test_export_refuses_missing_detail_and_profile_substitution() -> None:
    projection = reconciliation_projection_fixture()
    with pytest.raises(ValueError, match="incomplete"):
        reconciliation_plan_fixture(
            projection.model_copy(
                update={"reconciliations": (projection.reconciliations[0].model_copy(update={"diffs": ()}),)}
            )
        )
    with pytest.raises(ValueError):
        reconciliation_plan_fixture(
            projection.model_copy(update={"profile_id": UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")})
        )


def test_empty_history_is_an_exportable_empty_review() -> None:
    plan = reconciliation_plan_fixture(
        ModeloReconciliationHistoryProjection(
            profile_id=RECONCILIATION_PROFILE_FIXTURE, reconciliation_count=0, reconciliations=()
        )
    )
    assert len(plan.value_cells) == 18
    assert plan.formula_cells == ()


def test_human_review_names_comparisons_and_differences_in_words_without_identifiers() -> None:
    projection = reconciliation_projection_fixture()
    plan = build_modelo_reconciliation_export_plan(
        projection,
        publication_id=UUID(int=1),
        exported_at=datetime(2026, 10, 7, tzinfo=UTC),
        label=ReconciliationWorkbookLabels(OutputLanguage.ES),
    )
    cells = {(cell.address.tab, cell.address.a1): cell.value for cell in plan.value_cells}
    record = cells[TabName.FORM, "A2"]
    assert record == "2026-03-10 12:00 UTC"
    assert cells[TabName.FORM, "B2"] == "2026-03-10 12:00 UTC"
    assert cells[TabName.FORM, "F2"] == "Hay diferencias"
    assert cells[TabName.FORM, "G2"] == "Justificante"
    assert cells[TabName.FORM, "H2"] == "receipt.pdf"
    assert cells[TabName.DETALLE, "A2"] == record
    assert cells[TabName.DETALLE, "B2"] == "Total presentado"
    assert cells[TabName.DETALLE, "C2"] == "Importe a ingresar"
    assert cells[TabName.DETALLE, "F2"] == "El importe a ingresar no coincide con tu cálculo."
    assert cells[TabName.EVIDENCIA, "B2"] == (
        "El total presentado no se comparó con tu cálculo; "
        "el resultado solo cubre a quién y a qué corresponde el documento."
    )
    assert TabName.PROVENANCE not in plan.tabs
    entry = projection.reconciliations[0]
    visible = " ".join(str(cell.value) for cell in plan.value_cells)
    for hidden in (entry.event_id[:8], entry.work_unit_id[:8], entry.actor, "synthetic", "saved-law", "saved-source"):
        assert hidden not in visible
    for token in ("mismatches", "justificante", "total_ingresar_mismatch", "totals_not_reconciled", "missing_evidence"):
        assert token not in visible
    widths = {width.column: width.width for width in plan.column_widths if width.tab is TabName.FORM}
    assert len(widths) == 10


def test_a_casilla_difference_is_named_by_its_number_and_an_unknown_reason_still_reads_as_words() -> None:
    projection = reconciliation_projection_fixture()
    entry = projection.reconciliations[0]
    casilla = entry.diffs[0].model_copy(
        update={"diff_kind": ModeloReconciliationDiffKind.CASILLA, "field_name": "27", "kind": "future_token"}
    )
    projection = projection.model_copy(update={"reconciliations": (entry.model_copy(update={"diffs": (casilla,)}),)})
    plan = build_modelo_reconciliation_export_plan(
        projection,
        publication_id=UUID(int=1),
        exported_at=datetime.fromtimestamp(1_780_000_000, UTC),
        label=ReconciliationWorkbookLabels(OutputLanguage.ES),
    )
    cells = {(cell.address.tab, cell.address.a1): cell.value for cell in plan.value_cells}
    assert cells[TabName.DETALLE, "C2"] == "Casilla 27"
    assert cells[TabName.DETALLE, "F2"] == "El valor guardado y el del documento no coinciden."
