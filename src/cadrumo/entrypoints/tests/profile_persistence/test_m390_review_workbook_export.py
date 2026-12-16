"""A calculated Modelo 390 exports as the review workbook, its figures as the calculation states them.

The 390's first page asks for declarant statements no box carries (the monthly
refund register, the group of entities and its number). A saved review form has
no input sheet to read their labels from, so the form names them itself rather
than refusing the whole workbook.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from uuid import UUID

import pytest
from openpyxl import load_workbook
from pydantic import BaseModel

from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.secure_objects_fixture import secure_objects
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.calculation_review_xlsx_operation import (
    CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
    CalculationReviewXlsxExecutionResult,
    CalculationReviewXlsxExecutor,
    CalculationReviewXlsxRequest,
    build_calculation_review_xlsx_definition,
)
from cadrumo.application.modelo.calculation_report import calculation_report_rows, entered_casilla_ids
from cadrumo.application.modelo.calculation_report_form import report_form_reading
from cadrumo.application.modelo.export_archive_summary import export_archive_summary
from cadrumo.application.modelo.tests.filed_observation_fixture import persist_filed_revision_observation
from cadrumo.application.modelo.work_review import build_modelo_work_review_casillas
from cadrumo.application.operations.error_detail import build_operation_error_detail
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.storage.calc_sheets.errors import CalcSheetsEngineError
from cadrumo.application.storage.calc_sheets.records import TabName
from cadrumo.application.storage.calc_sheets.review_labels import ReviewWorkbookLabels
from cadrumo.application.storage.calc_sheets.review_workbook import build_review_workbook
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationEffect, profile_operation_subject
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.modelo_localization import binding_label_text
from cadrumo.domain.calculations.registry.schema_base import CasillaDataType
from cadrumo.domain.calculations.registry.schema_form_layouts import FormFieldBlock
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.modelos.calculation_revision import CalculationRevision
from cadrumo.entrypoints.calculation_review_snapshot_composition import load_calculation_review_snapshot
from cadrumo.entrypoints.calculation_review_xlsx_operation_composition import build_calculation_review_xlsx_ports
from cadrumo.entrypoints.tests.profile_persistence.m303_annual_ledger_support import (
    BUCKET_ID,
    YEAR,
    persist_year_of_invoices,
)

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from .m303_m390_chain_support import (
    QUARTER_ORDER,
    bucket_id,
    calculate_m303_quarter_revision,
    calculate_m390_annual,
    store_profile,
)
from .test_saved_calculation_review_export import _context

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

__all__ = ["bucket_id", "secure_objects"]


def _calculated_m390(
    secure_objects: SecureObjectRepository, *, year: int, operation: PinnedAuthorityOperation
) -> CalculationRevision:
    """Four calculated and recorded 303 quarters of ``year`` folded into its annual 390."""
    persist_year_of_invoices(secure_objects, filing_year=year, authority=operation, operation=operation)
    filed_at = datetime(year + 1, 1, 20, 12, 0, tzinfo=UTC)
    for period in QUARTER_ORDER:
        work_unit, revision = calculate_m303_quarter_revision(
            secure_objects, period=period, filing_year=year, calculated_at=filed_at, operation=operation
        )
        persist_filed_revision_observation(
            revision=revision,
            work_unit=work_unit,
            repository=CalculationObservationRepository(objects=secure_objects),
            captured_at=filed_at,
            result_disposition=ResultDisposition.INGRESO,
            iva_compensation_history_repository=IvaCompensationHistoryRepository(),
        )
    return calculate_m390_annual(secure_objects, filing_year=year, operation=operation)


def test_m390_review_workbook_is_saved_with_the_calculated_figures(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    store_profile(secure_objects)
    annual = _calculated_m390(secure_objects, year=YEAR, operation=operation)
    profile_id = UUID(BUCKET_ID)
    output = tmp_path / f"modelo-390-{YEAR}-0A.xlsx"
    payload = CalculationReviewXlsxRequest(
        profile_id=profile_id, calculation_revision_id=annual.calculation_revision_id, output_path=str(output)
    )
    request = OperationRequest[BaseModel](
        definition_id=CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=payload,
    )
    with bundled_indexed_authority().operation() as current:
        context, events, operands = _context(request, current)
        asyncio.run(CalculationReviewXlsxExecutor(build_calculation_review_xlsx_ports).execute(request, context))
        baseline = load_calculation_review_snapshot(
            annual.calculation_revision_id, profile_id=profile_id, operation=current
        )
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert isinstance(operands.value, CalculationReviewXlsxExecutionResult)
    assert operands.value.result.title.startswith("Modelo 390 · ")

    # Each figure the Cálculos sheet prints beside a box is that box's calculated amount.
    assert baseline.saved_form is not None
    saved = baseline.saved_form.rendering.registry_snapshot.revision
    money = {casilla.id for casilla in saved.casillas if casilla.data_type is CasillaDataType.MONEY}
    by_box: dict[str, set[Decimal]] = {}
    for placement in saved.form_layouts[0].placements:
        if placement.box_number is not None and placement.casilla_id in money:
            value = annual.casilla_values.get(placement.casilla_id)
            if value is not None:
                by_box.setdefault(str(placement.box_number), set()).add(Decimal(value))
    sheet = load_workbook(BytesIO(output.read_bytes()))[TabName.CALCULOS.value]
    header = [cell.value for cell in sheet[4]]
    amount = header.index("Importe") + 1
    printed: dict[str, Decimal] = {}
    for row in range(5, sheet.max_row + 1):
        box, figure = sheet.cell(row=row, column=2).value, sheet.cell(row=row, column=amount).value
        if box in by_box and isinstance(figure, int | float):
            assert Decimal(str(figure)) in by_box[str(box)], (box, figure, by_box[str(box)])
            printed[str(box)] = Decimal(str(figure))
    assert printed
    # Every box the calculation gives a figure other than zero is printed with it.
    assert {box for box, values in by_box.items() if values - {Decimal(0)}} <= {
        box for box, figure in printed.items() if figure != 0
    }
    assert any(figure != 0 for figure in printed.values())
    plan = build_review_workbook(
        baseline,
        publication_id=UUID(int=390),
        exported_at=datetime(YEAR + 1, 1, 30, tzinfo=UTC),
        label=ReviewWorkbookLabels(OutputLanguage.ES),
        language=OutputLanguage.ES,
        authority=operation,
    )
    # The first page's declarant statements read under their own words on the form.
    form_text = {cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM}
    assert binding_label_text("390", "modelo-390.page_1.sujeto-pasivo-registro-de-devolucion-mensual", locale="es") in (
        form_text
    )


def test_every_390_edition_names_each_form_statement_no_box_carries() -> None:
    """A form statement with no owning box is named by its own label in every year the registry supports."""
    authority = published_authority_operation()
    for year in filing_year_envelope().years:
        revision = authority.snapshot(
            "390", filing_year=year, period="0A", grade=RegistryAuthorityGrade.CALCULATION
        ).revision
        layout = authority.form_layout("390", revision.id)
        assert layout is not None, year
        owners: dict[str, int] = {}
        for casilla in revision.casillas:
            if casilla.binding is not None:
                owners[casilla.binding] = owners.get(casilla.binding, 0) + 1
        statements = [
            block.binding_id
            for page in layout.pages
            for section in page.sections
            for block in section.blocks
            if isinstance(block, FormFieldBlock) and block.binding_id is not None and owners.get(block.binding_id) != 1
        ]
        assert statements, year
        unnamed = [binding for binding in statements if binding_label_text("390", binding, locale="es") == binding]
        assert not unnamed, (year, unnamed)


def test_a_review_workbook_that_cannot_be_built_says_why() -> None:
    """The export serves its refusal's sentence, in plain words, rather than a bare 'not done'."""
    definition = build_calculation_review_xlsx_definition(build_calculation_review_xlsx_ports)
    assert definition.public_error_detail
    detail = build_operation_error_detail(CalcSheetsEngineError("internal reason"))
    assert detail is not None and detail.refusal_words is not None
    assert "internal reason" not in detail.refusal_words
    for jargon in ("motor", "plan de exportación", "irresoluble"):
        assert jargon not in detail.refusal_words, jargon


def test_m390_boxes_fed_by_invoices_are_not_entered_by_hand(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """The 390's invoice-fed boxes reach the calculation as inputs, yet nobody typed them."""
    store_profile(secure_objects)
    annual = _calculated_m390(secure_objects, year=YEAR, operation=operation)
    assert annual.rendering_snapshot is not None
    snapshot = annual.rendering_snapshot.registry_snapshot
    with bundled_indexed_authority().operation() as current:
        casillas = build_modelo_work_review_casillas(snapshot=snapshot, revision=annual, operation=current)
        form = report_form_reading(
            snapshot, current.form_layout("390", snapshot.revision.id), language=OutputLanguage.ES, ejercicio=YEAR
        )
    rows = calculation_report_rows(casillas, form=form, language=OutputLanguage.ES)
    bound = {row.casilla_id for row in rows if row.declared_input_kind is InputKind.BOUND}
    fed = bound & {key for key, value in annual.input_values_by_casilla_id.items() if value not in {"", "0"}}
    assert fed
    assert not fed & set(entered_casilla_ids(annual, rows))


def test_m390_summary_lists_the_boxes_that_state_something(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """The archive summary prints each figure once and leaves out zeros nobody stated.

    AEAT's record design zero-fills every numeric box left empty, so such a zero
    says nothing; the summary says the remaining boxes are zero instead. The
    territorial split (box 87) is filled only by a filer taxed by several
    administrations, and the prorrata rows (box 118) only by one applying the
    prorrata rule, so a common-territory filer without prorrata sees neither.
    """
    store_profile(secure_objects)
    annual = _calculated_m390(secure_objects, year=YEAR, operation=operation)
    assert annual.rendering_snapshot is not None
    unit = (
        WorkUnitCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects).load().work_units[annual.work_unit_id]
    )
    with bundled_indexed_authority().operation() as current:
        summary = export_archive_summary(
            revision=annual,
            work_unit=unit,
            invoices={},
            taxpayer=None,
            built_at=datetime(YEAR + 1, 1, 30, tzinfo=UTC),
            notes="",
            filing_file_name="modelo-390.txt",
            language=OutputLanguage.ES,
            snapshot=annual.rendering_snapshot.registry_snapshot,
            operation=current,
        )
    lines = summary.text.splitlines()
    boxes = [line for line in lines if line.startswith("Casilla ")]
    numbers = [line.split(" ", 2)[1] for line in boxes]
    assert boxes
    assert len(numbers) == len(set(numbers)), numbers
    assert not [line for line in boxes if re.search(r": 0(,00)?(\s?[€%])?$", line)], boxes
    assert "87" not in numbers and "118" not in numbers
    assert any(line.startswith("Casilla 05 · ") and line.endswith("46.000,00\N{NO-BREAK SPACE}€") for line in boxes), (
        boxes
    )
    assert "Las demás casillas de la declaración valen cero." in lines
    # Nothing here was typed by hand: every figure came from the ledger and the quarters.
    assert "Datos introducidos a mano" not in lines
