"""A Modelo 130 figure worked out from a box the calculation could not read stays unworked too.

Worked by hand, third quarter, estimación directa simplificada, under accrual: one issued
invoice of base 2.000,00 and one received invoice of base 100,00, both with 21 % IVA, and
last year's net activity income above the casilla 13 ceiling, so casilla 13 is zero.

* Both invoices placed: casilla 01 is 2.000,00 and the expenses before the provision are
  100,00, whether the payment states that base itself or only links the received
  invoice that states it (RD 1619/2012 art. 6). RIRPF art. 30.2.ª puts 5 % of the net
  income "excluido este concepto" into box 02: 5 % of 1.900,00 is 95,00, far below the
  2.000 euro cap. Box 02 is 195,00, box 03 1.805,00, box 04 20 % of it, 361,00, and
  with nothing before it box 19 is 361,00.
* The received invoice has no ledger row, so nothing says its category or business share: it is
  left out and named, and holds no box. The expenses before the provision are 0,00, the
  provision is 5 % of 2.000,00, 100,00, box 02 is 100,00, box 03 1.900,00, box 04 20 % of it,
  380,00, and with nothing before it box 19 is 380,00.
* Both imputation criteria are stated for the year: the income cannot be placed in it, so box
  01 and the retenciones handed to box 06 are withheld and named. The agrarian boxes 08
  and 10 admit only rows tagged with an agrarian activity, and there are none, so they
  are a plain zero with no warning.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.tests.renta_ledger_support import ledger_expense_transaction
from cadrumo.application.modelo.calculation_bucket_actions import (
    BucketAggregationCalculationResult,
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus, operation_performed_role
from cadrumo.domain.invoices.models import Invoice, InvoiceLine, derive_invoice_id
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.schema import InvoiceKind
from cadrumo.domain.modelos.calculation_revision_sources import CalculationNoteSentence
from cadrumo.domain.transactions.models import TransactionCatalogue
from cadrumo.domain.user_profile.tests.imputation_criterion_facts import conflicting_criterion_facts
from cadrumo.domain.user_profile.tests.profile_creation_authority import profile_creation_context_for_test
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from cadrumo.entrypoints.adapter_composition_work_ports import build_calculation_action_ports
from cadrumo.entrypoints.tests.profile_persistence.test_verify_accrued_invoice_drift import (
    _BUCKET,
    _CRITERION,
    _T0,
    _YEAR,
    _facts,
    _record_prior_year_renta,
)

from ....domain.calculations.registry.authority import PinnedAuthorityOperation

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_SUPPLIER = "B00015024"
_PRIOR_CARRIES = {
    "modelo-130-resultados-negativos-anteriores": Decimal("0"),
    "modelo-130-pagos-fraccionados-anteriores": Decimal("0"),
}
_INCOME_BINDING = "modelo-130-actividad-economica-ingresos-cumulative"
_WITHHOLDING_BINDING = "modelo-130-actividad-economica-retenciones-cumulative"
_AGRARIAN_BINDINGS = frozenset({"modelo-130-volumen-ingresos-agrario", "modelo-130-retenciones-agrarias"})


def _invoice(
    kind: InvoiceKind, number: str, *, on: date, base: Decimal, party: str, authority: GovernedFactSource
) -> Invoice:
    iva = (base * Decimal("0.21")).quantize(Decimal("0.01"))
    return Invoice(
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        invoice_id=derive_invoice_id(
            kind=kind,
            invoice_number=number,
            issued_at=on,
            counterparty_tax_id=party,
            currency="EUR",
            grand_total=base + iva,
        ),
        bucket_id=_BUCKET,
        kind=kind,
        invoice_number=number,
        issued_at=on,
        operation_date=on,
        operation_date_role=operation_performed_role(authority=authority),
        counterparty_name="CONTRAPARTE SL",
        counterparty_tax_id=party,
        counterparty_country="ES",
        base_total=base,
        iva_total=iva,
        grand_total=base + iva,
        currency="EUR",
        lines=(
            InvoiceLine(
                description="Servicio",
                quantity=Decimal("1"),
                unit_price=base,
                subtotal=base,
                iva_rate=IvaRate.from_registry("RATE_21"),
                iva_amount=iva,
            ),
        ),
        payment_status=PaymentStatus.PENDING,
    )


def _issued(authority: GovernedFactSource) -> Invoice:
    return _invoice(
        InvoiceKind.ISSUED,
        "V-001",
        on=date(_YEAR, 8, 1),
        base=Decimal("2000.00"),
        party="B00015016",
        authority=authority,
    )


def _received(authority: GovernedFactSource) -> Invoice:
    return _invoice(
        InvoiceKind.RECEIVED,
        "R-001",
        on=date(_YEAR, 8, 2),
        base=Decimal("100.00"),
        party=_SUPPLIER,
        authority=authority,
    )


@dataclass(frozen=True)
class _Quarter:
    result: BucketAggregationCalculationResult

    def box(self, casilla_id: str) -> Decimal | None:
        return self.result.revision.casilla_values.get(casilla_id)

    def flagged_bindings(self) -> dict[str, str | None]:
        return {
            str(diagnostic.binding_id): diagnostic.casilla_id
            for diagnostic in self.result.source_diagnostics
            if diagnostic.reason == "unresolved_binding" and diagnostic.binding_id is not None
        }


def _calculate(
    tmp_path: Path,
    *,
    criterion: str = "devengo",
    criterion_facts: tuple[UserProfileFact, ...] = (),
    expense_row: bool,
    row_states_base: bool = True,
    authority: GovernedFactSource,
    operation: PinnedAuthorityOperation,
) -> _Quarter:
    facts = _facts(criterion, "directa_simplificada")
    if criterion_facts:
        facts = (*(fact for fact in facts if fact.path != _CRITERION), *criterion_facts)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        seed_test_profile_record(
            create_user_profile_record(
                setup_state=ProfileSetupState.COMPLETE,
                profile_id=_BUCKET,
                facts=facts,
                created_at=_T0,
                updated_at=_T0,
                context=profile_creation_context_for_test(),
            )
        )
        objects = profile.repository
        _record_prior_year_renta(objects)
        received = _received(authority=authority)
        if expense_row:
            row = ledger_expense_transaction(
                "proveedor-agosto",
                amount=received.grand_total,
                booked_date=date(_YEAR, 8, 2),
                value_date=date(_YEAR, 8, 2),
                taxable_base=received.base_total if row_states_base else None,
                iva_rate=Decimal("0.21") if row_states_base else None,
                iva_amount=received.iva_total if row_states_base else None,
            ).model_copy(update={"invoice_id": received.invoice_id})
            received = received.model_copy(
                update={"linked_transaction_ids": (row.transaction_id,), "payment_status": PaymentStatus.PAID}
            )
            TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects).save(
                TransactionCatalogue.from_transactions((row,), authority=operation), operation=operation
            )
        InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).save(
            build_invoice_catalogue((_issued(authority=authority), received)), operation=operation
        )
        with bundled_indexed_authority().operation() as operation:
            revision_id = operation.snapshot("130", filing_year=_YEAR, period="3T").revision.id
            work_unit = create_work_unit(
                bucket_id=_BUCKET,
                modelo="130",
                filing_year=_YEAR,
                period=Period.from_year_and_code(_YEAR, "3T"),
                revision_id=revision_id,
                ports=WorkLifecyclePorts(
                    work_unit_repository=WorkUnitCatalogueRepository(objects=objects),
                    bucket_event_repository=BucketEventHistoryRepository(objects=objects),
                ),
                operation=operation,
                clock=_T0,
            )
            return _Quarter(
                calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                    work_unit.work_unit_id,
                    ports=build_calculation_action_ports(bucket_id=_BUCKET, operation=operation),
                    clock=datetime(_YEAR + 1, 4, 20, tzinfo=UTC),
                    binding_values=_PRIOR_CARRIES,
                )
            )


@pytest.fixture(params=[True, False], ids=["movement-states-base", "base-from-linked-invoice"])
def placed(request: pytest.FixtureRequest, tmp_path: Path, operation: PinnedAuthorityOperation) -> Iterator[_Quarter]:
    """The received invoice's payment either states its base, or only links the invoice that states it."""
    yield _calculate(
        tmp_path,
        criterion="devengo",
        expense_row=True,
        row_states_base=request.param,
        authority=operation,
        operation=operation,
    )


def test_a_quarter_with_every_row_placed_carries_the_simplified_provision(placed: _Quarter) -> None:
    assert placed.flagged_bindings() == {}
    assert placed.box("01") == Decimal("2000.00")
    assert placed.box("gastos-deducibles-previos") == Decimal("100.00")
    assert placed.box("provisiones-gastos-dificil-justificacion") == Decimal("95.00")
    assert placed.box("02") == Decimal("195.00")
    assert placed.box("03") == Decimal("1805.00")
    assert placed.box("04") == Decimal("361.00")
    assert placed.box("19") == Decimal("361.00")


def test_a_received_invoice_with_no_movement_is_left_out_and_every_box_is_worked(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    quarter = _calculate(tmp_path, criterion="devengo", expense_row=False, authority=operation, operation=operation)

    assert quarter.flagged_bindings() == {}
    assert quarter.box("01") == Decimal("2000.00")
    assert quarter.box("gastos-deducibles-previos") == Decimal("0")
    assert quarter.box("provisiones-gastos-dificil-justificacion") == Decimal("100.00")
    assert quarter.box("02") == Decimal("100.00")
    assert quarter.box("03") == Decimal("1900.00")
    assert quarter.box("04") == Decimal("380.00")
    assert quarter.box("19") == Decimal("380.00")
    assert [
        dict(item.fact.values)["invoice"]
        for item in quarter.result.source_diagnostics
        if item.fact is not None and item.fact.sentence is CalculationNoteSentence.RECEIVED_INVOICE_LEFT_OUT
    ] == ["R-001"]


def test_a_contradictory_criterion_withholds_income_but_not_the_agrarian_boxes(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    quarter = _calculate(
        tmp_path,
        criterion_facts=conflicting_criterion_facts(_YEAR),
        expense_row=True,
        authority=operation,
        operation=operation,
    )

    flagged = quarter.flagged_bindings()
    assert flagged[_INCOME_BINDING] == "01"
    assert flagged[_WITHHOLDING_BINDING] == "06"
    assert not _AGRARIAN_BINDINGS.intersection(flagged)
    assert quarter.box("01") is None
    assert quarter.box("08") == Decimal("0")
    assert quarter.box("10") == Decimal("0")
    for casilla_id in ("03", "04", "19"):
        assert quarter.box(casilla_id) is None, casilla_id
