"""A first-quarter Modelo 130 prints its earlier-quarter payments box as the zero the calculation proves.

Box 05 carries the payments of the year's earlier quarters. The first quarter
has none, so the calculation holds the box at zero by the carry's own
definition and refuses a stated figure for it. The form serves that zero as
worked out, with its printed amount, never as a box left blank: a declaration
recorded as filed shows it as 0,00, and the box takes no edit. Driven over real encrypted storage through
the production calculation and edit executors and the form loading service,
for every supported filing year of the registry envelope.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditAdmittedV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.work_form_field_vocabulary import (
    ModeloFormCasillaAddressV1,
    ModeloFormEditability,
    ModeloFormOrigin,
)
from ....application.modelo.work_form_models import ModeloWorkForm
from ....application.modelo.work_form_service import load_modelo_work_form
from ....application.modelo.work_form_wording import field_value_text
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...adapter_composition import profile_adapter_composition
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work
from .m130_unplaced_expense_support import SALE_BASE, accrual_criterion, keep_unplaced_expense_quarter

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_EARLIER_PAYMENTS_BOX = "05"
_EARLIER_NEGATIVE_RESULTS_BOX = "15"
_PRIOR_NET_INCOME = "irpf.previous_year_economic_activity_net_income"


def _envelope_years() -> tuple[int, ...]:
    return tuple(filing_year_envelope().years)


def _form(work: SeededOperatorWork) -> ModeloWorkForm:
    admission = work.admit()
    assert isinstance(admission, ModeloEditAdmittedV1)
    return load_modelo_work_form(
        work.work_unit.bucket_id,
        work.work_unit.modelo,
        work.work_unit.filing_year,
        work.work_unit.period,
        operation=work.operation,
        work_unit_repository=work.ports.work_unit_repository,
        calculation_repository=work.ports.calculation_repository,
        verification_repository=work.ports.verification_repository,
        admission=admission,
        language=OutputLanguage.ES,
    ).form


@pytest.mark.parametrize("year", _envelope_years())
def test_the_first_quarter_prints_its_earlier_payments_as_a_worked_out_zero(tmp_path: Path, year: int) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=year, period_code="1T") as quarter,
    ):
        applied = quarter.apply(
            binding=(
                ModeloBindingEditIntentV1(
                    address=ModeloEditBindingAddressV1(binding_id=_PRIOR_NET_INCOME),
                    kind=ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,
                    value=Decimal("13000"),
                ),
            )
        )
        assert applied.refusal is None
        head = quarter.recalculate()
        form = _form(quarter)

    assert head.casilla_values[_EARLIER_PAYMENTS_BOX] == Decimal("0")
    box = next(field for field in form.fields() if field.box == _EARLIER_PAYMENTS_BOX)
    assert box.origin is ModeloFormOrigin.CALCULATED
    assert box.held_zero
    # No figure is taken for it, so the box is edited nowhere, never at the carry's binding.
    assert box.editability is ModeloFormEditability.NOT_WRITABLE
    assert isinstance(box.address, ModeloFormCasillaAddressV1)
    assert box.edit_address == box.address
    text = field_value_text(box, OutputLanguage.ES, period=form.period)
    assert text is not None and text.startswith("0,00")


@pytest.mark.parametrize("year", _envelope_years())
def test_the_first_quarter_prints_its_earlier_negative_results_as_zero_with_its_expenses_unknown(
    tmp_path: Path, year: int
) -> None:
    # Box 15 is the least of the year's undeducted earlier negative results and box 14 when positive. A first
    # quarter has no earlier result, so that least is 0,00 whatever box 14 would hold once box 02 is known.
    with (
        profile_adapter_composition(),
        seeded_operator_work(
            tmp_path,
            modelo="130",
            filing_year=year,
            period_code="1T",
            estimation_regime="directa_simplificada",
            extra_facts=(accrual_criterion(year),),
        ) as quarter,
    ):
        keep_unplaced_expense_quarter(quarter, operation=pinned_operation_for_tests())
        head = quarter.recalculate()
        form = _form(quarter)

    assert head.casilla_values["01"] == SALE_BASE
    for unknown in ("02", "03", "04", "07", "12", "14", "17", "19"):
        assert unknown not in head.casilla_values
    assert head.casilla_values[_EARLIER_NEGATIVE_RESULTS_BOX] == Decimal("0")
    box = next(field for field in form.fields() if field.box == _EARLIER_NEGATIVE_RESULTS_BOX)
    assert box.origin is ModeloFormOrigin.CALCULATED
    assert box.editability is ModeloFormEditability.CALCULATED
    text = field_value_text(box, OutputLanguage.ES, period=form.period)
    assert text is not None and text.startswith("0,00")
