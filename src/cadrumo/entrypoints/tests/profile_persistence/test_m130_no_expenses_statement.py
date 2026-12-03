"""A filer whose records leave a quarter's expenses without a figure can state there were none, and take it back.

The quarter is the one :mod:`.m130_unplaced_expense_support` keeps: box 01 is the
sale's base, 2.000,00, and the expenses before the simplified provision cannot be
placed, so box 02 and every box worked out from it hold no figure. Absent records
never become a zero on their own. The quarter's records hold an outgoing payment
(and, in the second scenario, received invoices no movement names), so the form
does not offer the statement that the period had no expenses: those records
contradict it, and the form says so, naming each received invoice by its number
and counting the movements. A statement already made (staged before the records
arrived) still stands for those expenses as a zero the filer stated and is shown
as such, and the boxes follow by hand:

* box 02 is the art. 30.2.ª provision alone, the published rate of the
  1.er trimestre's year on 2.000,00 (under the 2.000 euro cap);
* box 03 is 2.000,00 less box 02, with nothing to reduce under art. 32.1;
* box 04 is the art. 110.1.a rate of box 03; nothing was paid before (05) and
  nothing withheld (06), so box 07, 12, 14, 17 and 19 equal box 04, box 13 being
  0,00 for a prior net income of 13.000,00 and box 15 0,00 in a first quarter.

Withdrawing the statement leaves box 02 without a figure again. A figure typed over
the expenses is refused: they stay the records' own. Driven through the
production edit and calculation executors and the form loading service over real
encrypted storage, for every supported filing year of the registry envelope.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from ....adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditAdmittedV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.work_form_field_vocabulary import (
    ModeloFormBindingAddressV1,
    ModeloFormCasillaAddressV1,
    ModeloFormOrigin,
)
from ....application.modelo.work_form_models import ModeloFormField, ModeloWorkForm
from ....application.modelo.work_form_service import load_modelo_work_form
from ....core.absence_attestation_family import AbsenceAttestationFamily
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.formula_runtime_ops import resolve_parameter
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import InvoiceKind
from ...adapter_composition import profile_adapter_composition
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work
from .m130_unplaced_expense_support import (
    EXPENSES_BINDING,
    SALE_BASE,
    accrual_criterion,
    keep_unplaced_expense_quarter,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_FAMILY = AbsenceAttestationFamily.RENTA_ACTIVITY_EXPENSES_NONE
_EXPENSES_BOX = "gastos-deducibles-previos"
_CENT = Decimal("0.01")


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


def _expenses_field(form: ModeloWorkForm) -> ModeloFormField:
    return next(
        field
        for field in form.fields()
        if isinstance(field.address, ModeloFormCasillaAddressV1) and field.address.casilla_id == _EXPENSES_BOX
    )


def _rate(work: SeededOperatorWork, parameter_id: str) -> Decimal:
    year = work.work_unit.filing_year
    snapshot = work.operation.snapshot("130", filing_year=year, period="1T")
    parameter = next(item for item in snapshot.revision.parameters if item.id == parameter_id)
    return resolve_parameter(parameter, {"filing_period": date(year, 3, 31)})


def _intent(kind: ModeloEditBindingIntentKind, value: Decimal | None = None) -> ModeloBindingEditIntentV1:
    return ModeloBindingEditIntentV1(
        address=ModeloEditBindingAddressV1(binding_id=EXPENSES_BINDING), kind=kind, value=value
    )


def _offered(form: ModeloWorkForm) -> bool:
    return any(item.family is _FAMILY and EXPENSES_BINDING in item.binding_ids for item in form.carry_attestations)


def _withheld_reason(form: ModeloWorkForm) -> str:
    reasons = [item.reason_words for item in form.withheld_statements if item.family is _FAMILY]
    assert len(reasons) == 1
    return reasons[0]


def _keep_received_invoices(work: SeededOperatorWork, *numbers: str) -> None:
    """Store received invoices accruing in the quarter that no movement names."""
    year = work.work_unit.filing_year
    bucket_id = work.work_unit.bucket_id
    catalogue = work.ports.invoice_repository.load()
    invoices = dict(catalogue.invoices)
    for day, number in enumerate(numbers, start=3):
        invoice = build_catalogue_invoice(
            bucket_id=bucket_id,
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Proveedor SL",
            counterparty_tax_id="B00015016",
            counterparty_country="ES",
            invoice_number=number,
            issued_at=date(year, 2, day),
            taxable_base=Decimal("120.00"),
            iva_rate=Decimal("21"),
            currency="EUR",
            retention_amount=None,
            iva_category=None,
            rate_provider=build_catalogue_creation_ports(bucket_id=bucket_id).rate_provider,
        )
        invoices[invoice.invoice_id] = invoice
    work.ports.invoice_repository.save(catalogue.model_copy(update={"invoices": invoices}))


@pytest.mark.parametrize("year", _envelope_years())
def test_a_stated_zero_resolves_the_expenses_while_the_records_withhold_the_offer_and_say_why(
    tmp_path: Path, year: int
) -> None:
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
        keep_unplaced_expense_quarter(quarter)
        unknown = quarter.recalculate()
        unknown_form = _form(quarter)

        typed = quarter.apply(binding=(_intent(ModeloEditBindingIntentKind.SET_OVERRIDE_VALUE, Decimal("0")),))

        stated = quarter.apply(binding=(_intent(ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT),))
        resolved = quarter.require_head()
        stated_form = _form(quarter)

        withdrawn = quarter.apply(binding=(_intent(ModeloEditBindingIntentKind.REMOVE_OVERRIDE),))
        unknown_again = quarter.require_head()
        withdrawn_form = _form(quarter)

        provision_rate = _rate(quarter, "irpf.art-30-2-provision-rate")
        payment_rate = _rate(quarter, "irpf.direct_estimation_fractional_payment_rate")

    assert unknown.casilla_values["01"] == SALE_BASE
    assert _EXPENSES_BOX not in unknown.casilla_values
    assert "02" not in unknown.casilla_values
    # The quarter's own payment contradicts a statement that there were no expenses: not offered, and why.
    assert not _offered(unknown_form)
    assert "1 movimiento" in _withheld_reason(unknown_form)
    # The box the statement stands on is served at the binding the statement is submitted to, so a
    # frontend stages the served statement on the box the form draws.
    unknown_expenses = _expenses_field(unknown_form)
    assert unknown_expenses.edit_address == ModeloFormBindingAddressV1(binding_id=EXPENSES_BINDING)
    assert not unknown_expenses.takes_typed_value

    assert typed.refusal is not None

    assert stated.refusal is None
    provision = (SALE_BASE * provision_rate / 100).quantize(_CENT, ROUND_HALF_UP)
    net = SALE_BASE - provision
    payment = (net * payment_rate / 100).quantize(_CENT, ROUND_HALF_UP)
    values = resolved.casilla_values
    assert values[_EXPENSES_BOX] == Decimal("0")
    assert values["01"] == SALE_BASE
    assert values["02"] == provision
    assert values["03"] == net
    assert values["04"] == payment
    assert values["05"] == Decimal("0")
    assert values["13"] == Decimal("0")
    assert values["15"] == Decimal("0")
    for result_box in ("07", "12", "14", "17", "19"):
        assert values[result_box] == payment
    assert not _offered(stated_form)
    expenses = _expenses_field(stated_form)
    assert expenses.stated_absent is _FAMILY
    assert expenses.origin is ModeloFormOrigin.OVERRIDES_SOURCE
    # The stated zero is given back to the records at the same binding: the form offers it as a restore.
    assert expenses.restorable
    assert expenses.edit_address == ModeloFormBindingAddressV1(binding_id=EXPENSES_BINDING)

    assert withdrawn.refusal is None
    assert _EXPENSES_BOX not in unknown_again.casilla_values
    assert "02" not in unknown_again.casilla_values
    assert unknown_again.casilla_values["01"] == SALE_BASE
    assert not _offered(withdrawn_form)
    assert "1 movimiento" in _withheld_reason(withdrawn_form)


def test_received_invoices_no_movement_names_withhold_the_statement_and_are_named(tmp_path: Path) -> None:
    year = filing_year_envelope().years[-1]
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
        keep_unplaced_expense_quarter(quarter)
        _keep_received_invoices(quarter, "R-0007", "R-0008", "R-0009")
        head = quarter.recalculate()
        form = _form(quarter)

    assert _EXPENSES_BOX not in head.casilla_values
    assert not _offered(form)
    reason = _withheld_reason(form)
    for number in ("R-0007", "R-0008", "R-0009"):
        assert f"la factura recibida {number}" in reason
    assert "1 movimiento" in reason, reason
