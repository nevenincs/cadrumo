"""A calculated Modelo 100 saves as the review workbook, its result as the hand derivation states it.

The 100's saved form lists the rows behind some boxes (the activity's stock
book, the properties, the activity's asset disposals) in a row-set block beside
the box itself. Such a column shows the box's rows, not the box, so the form
counts the box once, as the registry does, rather than refusing the workbook.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from uuid import UUID

import pytest
from openpyxl import load_workbook
from pydantic import BaseModel
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.secure_objects_fixture import secure_objects
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.calculation_review_xlsx_operation import (
    CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
    CalculationReviewXlsxExecutionResult,
    CalculationReviewXlsxExecutor,
    CalculationReviewXlsxRequest,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.storage.calc_sheets.records import TabName
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.operations import OperationEffect, profile_operation_subject
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.entrypoints.calculation_review_xlsx_operation_composition import build_calculation_review_xlsx_ports

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.retencion_soportada_seed import seed_payer_certificate
from ....core.retencion_soportada import RetencionSoportadaClase
from .m130_m100_annual_support import (
    BUCKET_ID,
    TAX_ID,
    YEAR,
    import_official_m130_result_observation,
    seed_prior_year_m100,
)
from .test_e2e_ledger_m130_quarters_to_m100_annual import (
    M100_ACTIVITY_KEY,
    M100_ACTIVITY_KEY_CASILLA,
    _seed_taxpayer_profile,
    calculate_m100_annual,
    persist_autonoma_style_ledger,
)
from .test_saved_calculation_review_export import _context

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]
__all__ = ["secure_objects"]

_RESULTADO_DECLARACION: CasillaId = validated_casilla_id("0670")
_SALARY_GROSS = Decimal("30000.00")
_SALARY_WITHHOLDING = Decimal("4500.00")
_M130_PAID_BY_QUARTER = {
    "1T": Decimal("300.00"),
    "2T": Decimal("360.00"),
    "3T": Decimal("400.00"),
    "4T": Decimal("460.00"),
}

# Hand derivation for this single Madrid resident, original return of the exercise the support module fixes.
# Trabajo: 30000.00 gross, no social security stated, less 2000.00 otros gastos (LIRPF art. 19.2.f); the
# art. 20 reduction ends at a 19747.50 net, so 28000.00. Actividad (estimación directa simplificada):
# 12000.00 - 2400.00 - 5 % of 9600.00 = 9120.00 (RIRPF art. 30.2.4.a). Base liquidable general 37120.00.
# Estatal (LIRPF art. 63.1): 1182.75 + 930.00 + 2250.00 + 1920.00 x 18,5 % = 4717.95, less 5550.00 x 9,5 %
# = 527.25 on the mínimo personal (art. 57): 4190.70.
# Autonómica (Madrid, DL 1/2010 art. 1, scale for the exercise in AEAT Manual Renta Parte 1): 3841.42 +
# (37120.00 - 35425.68) x 17,40 % = 4136.23, less 5956.65 x 8,50 % = 506.32 on the Madrid mínimo: 3629.91.
# Cuota líquida 7820.61, less 4500.00 salary withholding and 1520.00 paid in the four 130 quarters:
# 1800.61 to pay.
_EXPECTED_RESULT = Decimal("1800.61")


@pytest.fixture
def bucket_id() -> str:
    return BUCKET_ID


def test_m100_review_workbook_is_saved_with_the_hand_derived_result(
    secure_objects: SecureObjectRepository, tmp_path: Path
) -> None:
    _seed_taxpayer_profile()
    persist_autonoma_style_ledger(secure_objects, operation=pinned_operation_for_tests())
    seed_prior_year_m100(secure_objects)
    seed_payer_certificate(
        operation=published_authority_operation(),
        taxpayer_tax_id=TAX_ID,
        ejercicio=YEAR,
        payer_tax_id="B00010082",
        income_class=RetencionSoportadaClase.TRABAJO,
        retencion=_SALARY_WITHHOLDING,
        importe_integro_dinerario=_SALARY_GROSS,
    )
    for period, paid in _M130_PAID_BY_QUARTER.items():
        import_official_m130_result_observation(secure_objects, period=period, c19_value=paid)
    annual = calculate_m100_annual(secure_objects, text_casilla_inputs={M100_ACTIVITY_KEY_CASILLA: M100_ACTIVITY_KEY})
    assert Decimal(annual.casilla_values[_RESULTADO_DECLARACION]) == _EXPECTED_RESULT

    profile_id = UUID(BUCKET_ID)
    output = tmp_path / "modelo-100.xlsx"
    request = OperationRequest[BaseModel](
        definition_id=CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=CalculationReviewXlsxRequest(
            profile_id=profile_id, calculation_revision_id=annual.calculation_revision_id, output_path=str(output)
        ),
    )
    with bundled_indexed_authority().operation() as current:
        context, events, operands = _context(request, current)
        asyncio.run(CalculationReviewXlsxExecutor(build_calculation_review_xlsx_ports).execute(request, context))
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert isinstance(operands.value, CalculationReviewXlsxExecutionResult)
    assert operands.value.result.title.startswith("Modelo 100 · ")

    workbook = load_workbook(BytesIO(output.read_bytes()))
    assert TabName.FORM.value in workbook.sheetnames
    sheet = workbook[TabName.CALCULOS.value]
    amount = [cell.value for cell in sheet[4]].index("Importe") + 1
    printed = [
        sheet.cell(row=row, column=amount).value
        for row in range(5, sheet.max_row + 1)
        if sheet.cell(row=row, column=2).value == _RESULTADO_DECLARACION
    ]
    assert len(printed) == 1, printed
    assert isinstance(printed[0], int | float)
    assert Decimal(str(printed[0])) == _EXPECTED_RESULT
