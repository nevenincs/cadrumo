"""A RETA cuota accrues in the month it is charged, with no invoice, under the devengo election.

A self-employed Seguridad Social cuota covers a calendar month and falls due within it, so its charge
date is its accrual (LIRPF art. 14.1.b, RIRPF art. 7), and the TGSS receipt justifies it. Any other
expense with no invoice or stated date has nothing to place it by under devengo and stays unplaced.

Worked figures: three monthly cuotas of 250,00 charged in January, February and March make 750,00 in
the first quarter; a cuota charged on 28 December belongs to that ejercicio and one charged on 2 January
to the next.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.published_authority import published_revision
from cadrumo.domain.calculations.registry.tests.registry_tree import bundled_registry_tree
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....core.casilla_id import validated_casilla_id
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, governed_facts_in_scope
from ....domain.calculations.registry.iva_category_catalogue import registry_category_projection
from ....domain.calculations.registry.ledger_renta_gastos_pago_fraccionado_bindings import (
    resolve_ledger_renta_gastos_pago_fraccionado_aggregation_binding_values,
)
from ....domain.calculations.registry.schema import ModeloRevision
from ....domain.calculations.registry.temporal import select_revision
from ....domain.categories.spending_category import SpendingCategory
from ....domain.iva.schema import IvaCategory
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..renta_gasto_ledger import (
    RentaGastoLedgerAggregation,
    RentaGastoLedgerAggregationIssueReason,
    aggregate_renta_gasto_ledger,
)
from ..renta_imputation import ActivityImputationCriterion
from ..renta_ledger import aggregate_renta_ledger_expenses
from .renta_income_aggregation_support import renta_income_aggregation_period
from .renta_ledger_support import ledger_expense_transaction
from .test_renta_gasto_linked_invoice import BUCKET, YEAR, criteria

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


_CUOTA = Decimal("250.00")
_RETA = SpendingCategory.from_registry("cuotas_autonomos_ss")
_ASESORIA = SpendingCategory.from_registry("asesoria_contable")
_ENVELOPE_YEARS = tuple(range(filing_year_envelope().floor, filing_year_envelope().horizon + 1))


def _row(name: str, category: SpendingCategory, charged: date, amount: Decimal = _CUOTA) -> Transaction:
    return ledger_expense_transaction(
        name, amount=amount, category=category, booked_date=charged, value_date=charged, taxable_base=amount
    )


def _quarter(rows: tuple[Transaction, ...], code: str, *, authority: GovernedFactSource) -> RentaGastoLedgerAggregation:
    assert criteria().usable(YEAR, authority=authority) is ActivityImputationCriterion.DEVENGO
    with bundled_indexed_authority().operation() as operation:
        return aggregate_renta_gasto_ledger(
            TransactionCatalogue.from_transactions(rows, authority=operation),
            bucket_id=BUCKET,
            period=renta_income_aggregation_period(YEAR, code),
            modelo="130",
            target_casilla_id=validated_casilla_id("02", surface="the Modelo 130 expense box"),
            accept_activity_marker=True,
            invoices=build_invoice_catalogue(()),
            criteria=criteria(),
            operation=operation,
        )


def _total(result: RentaGastoLedgerAggregation) -> Decimal:
    return sum((o.deductible_amount for o in result.observations), Decimal("0.00"))


def test_monthly_cuotas_without_an_invoice_are_placed_in_their_months(operation: PinnedAuthorityOperation) -> None:
    rows = tuple(_row(f"reta-{month}", _RETA, date(YEAR, month, 28)) for month in (1, 2, 3))

    result = _quarter(rows, "1T", authority=operation)

    assert result.issues == ()
    assert _total(result) == Decimal("750.00")


def test_a_cuota_charged_in_a_later_quarter_is_not_in_the_first(operation: PinnedAuthorityOperation) -> None:
    assert _total(_quarter((_row("reta-abril", _RETA, date(YEAR, 4, 28)),), "1T", authority=operation)) == Decimal(
        "0.00"
    )


def test_an_expense_that_is_not_a_cuota_and_has_no_invoice_stays_unplaced(operation: PinnedAuthorityOperation) -> None:
    result = _quarter((_row("asesoria", _ASESORIA, date(YEAR, 2, 10)),), "1T", authority=operation)

    assert _total(result) == Decimal("0.00")
    assert [issue.reason.value for issue in result.issues] == ["imputation_unresolved"]


def test_a_december_cuota_belongs_to_its_ejercicio_and_a_january_one_to_the_next() -> None:
    december = _row("reta-diciembre", _RETA, date(YEAR, 12, 28))
    january = _row("reta-enero", _RETA, date(YEAR + 1, 1, 2))

    with bundled_indexed_authority().operation() as operation:
        annual = aggregate_renta_ledger_expenses(
            TransactionCatalogue.from_transactions((december, january), authority=operation),
            build_invoice_catalogue(()),
            bucket_id=BUCKET,
            period=renta_income_aggregation_period(YEAR, "0A"),
            profile_year=YEAR,
            criteria=criteria(),
            operation=operation,
        )

    assert [o.transaction_id for o in annual.observations] == [december.transaction_id]
    assert sum((o.deductible_amount for o in annual.observations), Decimal("0.00")) == _CUOTA


def _outside_iva_cuota(year: int, *, iva_category: str | None) -> Transaction:
    """A RETA cuota recorded by its IVA situation alone: no base, tipo or cuota typed."""
    row = ledger_expense_transaction(
        f"reta-outside-iva-{year}",
        amount=_CUOTA,
        category=_RETA,
        booked_date=date(year, 2, 28),
        value_date=date(year, 2, 28),
    )
    if iva_category is None:
        return row
    return Transaction.model_validate(row.model_dump() | {"iva_category": IvaCategory(iva_category)})


def _m130_first_quarter_revision(year: int) -> ModeloRevision:
    modelos, _catalogues = bundled_registry_tree()
    modelo = next(candidate for candidate in modelos if candidate.id == "130")
    return published_revision("130", str(select_revision(modelo, filing_year=year, period="1T").id))


@pytest.mark.parametrize("year", _ENVELOPE_YEARS)
def test_a_cuota_outside_the_iva_taxable_event_feeds_the_m130_expenses_box_at_its_payment(year: int) -> None:
    """A cuota recorded as outside the IVA taxable event needs no base imponible to reach box 02.

    LIRPF art. 28.1 and the Manual práctico Renta ("Las cotizaciones del titular
    de la actividad al Régimen Especial de Trabajadores Autónomos (RETA)") make
    the whole cuota a gasto of the activity; it bears no IVA, so the payment is
    the deductible amount. Hand figure: one cuota of 250,00 in the first quarter.
    """
    revision = _m130_first_quarter_revision(year)
    prior_expenses = next(c for c in revision.casillas if c.id == validated_casilla_id("gastos-deducibles-previos"))
    assert prior_expenses.binding is not None
    outside = registry_category_projection(
        "received_outside_iva_scope", effective_date=date(year, 2, 28), authority=_pinned_operation()
    )
    assert outside, "the registry names no category outside the IVA taxable event"

    for iva_category in sorted(outside):
        with bundled_indexed_authority().operation() as operation:
            result = aggregate_renta_gasto_ledger(
                TransactionCatalogue.from_transactions(
                    (_outside_iva_cuota(year, iva_category=iva_category),), authority=operation
                ),
                bucket_id=BUCKET,
                period=renta_income_aggregation_period(year, "1T"),
                modelo="130",
                target_casilla_id=prior_expenses.id,
                accept_activity_marker=True,
                operation=operation,
            )

        assert result.issues == (), iva_category
        resolved = resolve_ledger_renta_gastos_pago_fraccionado_aggregation_binding_values(
            revision, result.observations
        )
        assert resolved[prior_expenses.binding] == Decimal("250.00"), iva_category


@pytest.mark.parametrize("year", _ENVELOPE_YEARS)
def test_a_cuota_with_no_iva_situation_takes_the_one_of_its_category(year: int) -> None:
    """A RETA cuota with no IVA category is outside IVA by its spending category and needs no base.

    The registry relates ``cuotas_autonomos_ss`` to ``domestic_not_subject``: a
    Seguridad Social cuota is not the consideration for a supply (LIVA art.
    4.Uno). Hand figure: one cuota of 250,00 in the first quarter.
    """
    with bundled_indexed_authority().operation() as operation:
        result = aggregate_renta_gasto_ledger(
            TransactionCatalogue.from_transactions((_outside_iva_cuota(year, iva_category=None),), authority=operation),
            bucket_id=BUCKET,
            period=renta_income_aggregation_period(year, "1T"),
            modelo="130",
            target_casilla_id=validated_casilla_id("gastos-deducibles-previos"),
            accept_activity_marker=True,
            operation=operation,
        )

    assert result.issues == ()
    assert _total(result) == _CUOTA


@pytest.mark.parametrize("year", _ENVELOPE_YEARS)
def test_an_expense_with_no_iva_situation_asks_for_its_base_or_its_iva_situation_in_words(year: int) -> None:
    """With neither a base nor an IVA situation, a category the registry does not relate is held."""
    row = ledger_expense_transaction(
        f"seguro-salud-{year}",
        amount=_CUOTA,
        category=SpendingCategory.from_registry("seguros_salud_autonomo"),
        booked_date=date(year, 2, 28),
        value_date=date(year, 2, 28),
    )
    with bundled_indexed_authority().operation() as operation:
        result = aggregate_renta_gasto_ledger(
            TransactionCatalogue.from_transactions((row,), authority=operation),
            bucket_id=BUCKET,
            period=renta_income_aggregation_period(year, "1T"),
            modelo="130",
            target_casilla_id=validated_casilla_id("gastos-deducibles-previos"),
            accept_activity_marker=True,
            operation=operation,
        )

    assert result.observations == ()
    (issue,) = result.issues
    assert issue.reason is RentaGastoLedgerAggregationIssueReason.MISSING_TAXABLE_BASE
    assert issue.detail_language is not None
    # Worded from the catalogue: it names the IVA situation as the way out and
    # carries no field name or command flag.
    assert "IVA" in issue.detail
    assert "taxable_base" not in issue.detail
    assert "--" not in issue.detail
