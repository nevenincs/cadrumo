"""A quarter whose records contradict "no expenses" neither offers nor takes that statement, and names them.

The quarter is the one :mod:`.m130_unplaced_expense_support` keeps: box 01 is the
sale's base, 2.000,00, and the expenses before the simplified provision cannot be
placed, because the quarter holds an outgoing payment the expenses source cannot
place; in the second scenario it also holds received invoices no movement names.
So box 02 and every box worked out from it hold no figure: absent records never
become a zero on their own, and records that exist are not answered by saying
there were none. One rule, kept by the edit: the statement that the period had
no expenses is refused while such records exist, its check names each received
invoice by its number and counts the other records, and the form, mirroring it,
does not offer the statement and serves the same reason. A figure typed over the
expenses is refused too: they stay the records' own. Driven through the
production edit, check and calculation executors and the form loading service
over real encrypted storage, for every supported filing year of the registry
envelope.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.modelo.edit_contract import ModeloEditMutationFamily
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditAdmittedV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
    ModeloEditPreflightEvaluatedV1,
    ModeloEditSubmissionV1,
)
from ....application.modelo.edit_preflight import preflight_modelo_edit
from ....application.modelo.edit_review_wording import review_findings
from ....application.modelo.records_none_contradiction import (
    RECORDS_CONTRADICT_ABSENCE,
    records_none_binding_sources,
)
from ....application.modelo.work_form_field_vocabulary import (
    ModeloFormBindingAddressV1,
    ModeloFormCasillaAddressV1,
)
from ....application.modelo.work_form_models import ModeloFormField, ModeloWorkForm
from ....application.modelo.work_form_service import load_modelo_work_form
from ....core.absence_attestation_family import AbsenceAttestationFamily
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tax_id_format import runtime_tax_id_format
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


def _check_words(work: SeededOperatorWork) -> str:
    """The blocking words the edit's check serves for the statement that the quarter had no expenses."""
    submission = ModeloEditSubmissionV1(
        baseline=work.baseline(),
        mutation_family=ModeloEditMutationFamily.CALCULATE,
        binding_intents=(_intent(ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT),),
    )
    snapshot = work.operation.snapshot("130", filing_year=work.work_unit.filing_year, period="1T")
    review = preflight_modelo_edit(
        submission,
        work_catalogue=work.ports.work_unit_repository.load(),
        calculation_catalogue=work.ports.calculation_repository.load(operation=work.operation),
        tax_id_format=runtime_tax_id_format(authority=work.operation),
        prior_carry_bindings=frozenset(),
        records_none_sources=records_none_binding_sources(snapshot.revision.bindings),
    )
    assert isinstance(review, ModeloEditPreflightEvaluatedV1), review
    (blocking,) = [item for item in review_findings(review.findings, OutputLanguage.ES) if item.blocking]
    assert blocking.code == RECORDS_CONTRADICT_ABSENCE
    return blocking.words


def _keep_received_invoices(work: SeededOperatorWork, *numbers: str, operation: PinnedAuthorityOperation) -> None:
    """Store received invoices accruing in the quarter that no movement names."""
    year = work.work_unit.filing_year
    bucket_id = work.work_unit.bucket_id
    catalogue = work.ports.invoice_repository.load(operation=operation)
    invoices = dict(catalogue.invoices)
    for day, number in enumerate(numbers, start=3):
        with bundled_indexed_authority().operation() as operation:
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
                rate_provider=build_catalogue_creation_ports(bucket_id=bucket_id, operation=operation).rate_provider,
                operation=operation,
            )
        invoices[invoice.invoice_id] = invoice
    work.ports.invoice_repository.save(catalogue.model_copy(update={"invoices": invoices}), operation=operation)


@pytest.mark.parametrize("year", _envelope_years())
def test_the_statement_the_records_contradict_is_refused_by_the_edit_and_withheld_by_the_form(
    tmp_path: Path, year: int, *, operation: PinnedAuthorityOperation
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
        keep_unplaced_expense_quarter(quarter, operation=operation)
        unknown = quarter.recalculate()
        unknown_form = _form(quarter)
        checked = _check_words(quarter)

        typed = quarter.apply(binding=(_intent(ModeloEditBindingIntentKind.SET_OVERRIDE_VALUE, Decimal("0")),))
        stated = quarter.apply(binding=(_intent(ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT),))
        after = quarter.require_head()

    assert unknown.casilla_values["01"] == SALE_BASE
    assert _EXPENSES_BOX not in unknown.casilla_values
    assert "02" not in unknown.casilla_values
    # The quarter's own payment contradicts a statement that there were no expenses: not offered, and why.
    assert not _offered(unknown_form)
    assert "1 movimiento" in _withheld_reason(unknown_form)
    unknown_expenses = _expenses_field(unknown_form)
    assert unknown_expenses.edit_address == ModeloFormBindingAddressV1(binding_id=EXPENSES_BINDING)
    assert not unknown_expenses.takes_typed_value
    assert not unknown_expenses.statements

    # The check blocks the statement, naming the record; the edit refuses it and records nothing.
    assert "1 movimiento" in checked
    assert typed.refusal is not None
    assert stated.refusal is not None
    assert after.calculation_revision_id == unknown.calculation_revision_id
    assert _EXPENSES_BOX not in after.casilla_values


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
        keep_unplaced_expense_quarter(quarter, operation=pinned_operation_for_tests())
        _keep_received_invoices(quarter, "R-0007", "R-0008", "R-0009", operation=pinned_operation_for_tests())
        head = quarter.recalculate()
        form = _form(quarter)
        checked = _check_words(quarter)
        stated = quarter.apply(binding=(_intent(ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT),))

    assert stated.refusal is not None
    for number in ("R-0007", "R-0008", "R-0009"):
        assert f"la factura recibida {number}" in checked
    assert _EXPENSES_BOX not in head.casilla_values
    assert not _offered(form)
    reason = _withheld_reason(form)
    for number in ("R-0007", "R-0008", "R-0009"):
        assert f"la factura recibida {number}" in reason
    assert "1 movimiento" in reason, reason
