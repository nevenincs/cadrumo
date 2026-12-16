"""A RETA regularisation of an earlier year is declared in the year it is paid or refunded.

The Manual práctico Renta places it in the year the TGSS charges or refunds it (TRLGSS
art. 308, as RDL 13/2022 left it): the 2023 and 2024 manuals as a larger or smaller
cotizaciones expense, and the 2025 manual in boxes of its own, the payment in 0196 and the
refund in 0197. An edition whose text names no regularisation gives it no box, so the row
is held rather than read as an ordinary cuota. Each edition's routes are read from the
registry, never restated here.

Worked figures, invented: four ordinary cuotas of 250,00 make 1.000,00; a regularisation
of the year before is paid at 100,00 and another refunded at 40,00. With one shared box
the year's cotizaciones are 1.060,00; with boxes of their own they are 1.000,00, 100,00
and 40,00. A refund of 1.200,00 exceeds the year's 1.000,00 of cuotas: they fall to nothing
and the 200,00 left over is a larger yield of the activity, in the box the edition names for
it ("otros ingresos"). Two refunds of 600,00 and 700,00 against the same cuotas lower them by
the first in full and 400,00 of the second, leaving 300,00 of yield.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.registry_tree import bundled_modelo_components
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....core.authority_grade import RegistryAuthorityGrade
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.resources.bundled_data import bundled_path
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.calculations.registry.ledger_renta_gastos_estimacion_directa_bindings import (
    resolve_ledger_renta_gastos_estimacion_directa_aggregation_binding_values,
)
from ....domain.calculations.registry.schema import ModeloRevision
from ....domain.categories.spending_category import SpendingCategory
from ....domain.renta.first_slice_routing import RegularizationFlow
from ....domain.renta.ledger_expenses import renta_first_slice_expense_routing, renta_first_slice_regularization_routing
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..renta_gasto_ledger import aggregate_renta_gasto_ledger
from ..renta_income_ledger import aggregate_renta_income_ledger
from ..renta_ledger import aggregate_renta_ledger_expenses
from ..renta_ledger_models import RentaLedgerAggregationIssueReason, RentaLedgerExpenseAggregation
from .renta_income_aggregation_support import (
    m130_activity_category_matcher,
    m130_employment_category_matcher,
    renta_income_aggregation_period,
)
from .renta_ledger_support import ledger_expense_transaction


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET = "3c1f0a52-8e47-4b9d-a6f2-5d0e7b19c834"
_RETA = SpendingCategory.from_registry("cuotas_autonomos_ss")
_CUOTA = Decimal("250.00")
_PAID = Decimal("100.00")
_REFUNDED = Decimal("40.00")
_ENVELOPE_YEARS = tuple(range(filing_year_envelope().floor, filing_year_envelope().horizon + 1))


def _cuota(name: str, year: int, month: int, amount: Decimal = _CUOTA) -> Transaction:
    return ledger_expense_transaction(
        name, amount=amount, category=_RETA, booked_date=date(year, month, 28), value_date=date(year, month, 28)
    )


def _regularization(
    name: str, year: int, amount: Decimal, direction: TransactionDirection, *, month: int = 6
) -> Transaction:
    row = ledger_expense_transaction(
        name,
        amount=amount,
        category=_RETA,
        direction=direction,
        booked_date=date(year, month, 15),
        value_date=date(year, month, 15),
    )
    return Transaction.model_validate(row.model_dump() | {"regularized_year": year - 1})


def _annual(rows: tuple[Transaction, ...], year: int) -> RentaLedgerExpenseAggregation:
    with bundled_indexed_authority().operation() as operation:
        return aggregate_renta_ledger_expenses(
            TransactionCatalogue.from_transactions(rows, authority=operation),
            build_invoice_catalogue(()),
            bucket_id=_BUCKET,
            period=renta_income_aggregation_period(year, "0A"),
            profile_year=year,
            operation=operation,
        )


def _revision(year: int) -> ModeloRevision:
    modelo, catalogues = bundled_modelo_components("100")
    return build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=year,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    ).revision


def _box_values(revision: ModeloRevision, result: RentaLedgerExpenseAggregation) -> dict[CasillaId, Decimal]:
    resolved = resolve_ledger_renta_gastos_estimacion_directa_aggregation_binding_values(revision, result.observations)
    return {
        casilla.id: resolved[casilla.binding]
        for casilla in revision.casillas
        if casilla.binding is not None and casilla.binding in resolved and resolved[casilla.binding] != 0
    }


def _year_rows(year: int) -> tuple[Transaction, ...]:
    ordinary = tuple(_cuota(f"reta-{year}-{month}", year, month) for month in (1, 2, 3, 4))
    paid = _regularization(f"reta-reg-pago-{year}", year, _PAID, TransactionDirection.OUTGOING)
    refunded = _regularization(f"reta-reg-devolucion-{year}", year, _REFUNDED, TransactionDirection.INCOMING)
    return (*ordinary, paid, refunded)


@pytest.mark.parametrize("year", _ENVELOPE_YEARS)
def test_a_regularisation_lands_where_the_years_edition_places_it(year: int) -> None:
    year_end = date(year, 12, 31)
    routes = renta_first_slice_regularization_routing(effective_date=year_end, authority=_pinned_operation())
    result = _annual(_year_rows(year), year)

    if not routes:
        assert {issue.reason for issue in result.issues} == {RentaLedgerAggregationIssueReason.REGULARIZATION_UNROUTED}
        assert len(result.issues) == 2
        assert sum((o.deductible_amount for o in result.observations), Decimal(0)) == Decimal("1000.00")
        return

    assert result.issues == ()
    ordinary_box = renta_first_slice_expense_routing(effective_date=year_end, authority=_pinned_operation())[_RETA]
    payment_box = routes[(_RETA, RegularizationFlow.PAYMENT)]
    refund_box = routes[(_RETA, RegularizationFlow.REFUND)]
    boxes = _box_values(_revision(year), result)
    if payment_box == refund_box == ordinary_box:
        assert boxes == {ordinary_box: Decimal("1060.00")}
    else:
        assert boxes == {ordinary_box: Decimal("1000.00"), payment_box: _PAID, refund_box: _REFUNDED}


def test_the_envelope_holds_a_year_of_every_kind_of_route() -> None:
    """Some edition refuses the regularisation, one keeps it with the cuotas, one gives it its own boxes."""
    kinds: set[str] = set()
    for year in _ENVELOPE_YEARS:
        year_end = date(year, 12, 31)
        routes = renta_first_slice_regularization_routing(effective_date=year_end, authority=_pinned_operation())
        if not routes:
            kinds.add("refused")
        elif (
            routes[(_RETA, RegularizationFlow.PAYMENT)]
            == renta_first_slice_expense_routing(effective_date=year_end, authority=_pinned_operation())[_RETA]
        ):
            kinds.add("shared")
        else:
            kinds.add("own")
    assert kinds == {"refused", "shared", "own"}


def _ordinary(year: int) -> tuple[Transaction, ...]:
    return tuple(_cuota(f"reta-{year}-{month}", year, month) for month in (1, 2, 3, 4))


def _refund(name: str, year: int, amount: Decimal, month: int) -> Transaction:
    return _regularization(name, year, amount, TransactionDirection.INCOMING, month=month)


@pytest.mark.parametrize(
    ("refunds", "lowered", "yielded"),
    [
        ((Decimal("1200.00"),), Decimal("1000.00"), Decimal("200.00")),
        ((Decimal("600.00"), Decimal("700.00")), Decimal("1000.00"), Decimal("300.00")),
    ],
)
@pytest.mark.parametrize("year", _ENVELOPE_YEARS)
def test_a_refund_above_the_years_cuotas_is_a_further_yield_in_its_editions_box(
    year: int, refunds: tuple[Decimal, ...], lowered: Decimal, yielded: Decimal
) -> None:
    year_end = date(year, 12, 31)
    routes = renta_first_slice_regularization_routing(effective_date=year_end, authority=_pinned_operation())
    rows = tuple(_refund(f"reta-reg-exceso-{year}-{n}", year, amount, 6 + n) for n, amount in enumerate(refunds))

    result = _annual((*_ordinary(year), *rows), year)

    if not routes:
        assert {issue.reason for issue in result.issues} == {RentaLedgerAggregationIssueReason.REGULARIZATION_UNROUTED}
        return
    assert result.issues == ()
    ordinary_box = renta_first_slice_expense_routing(effective_date=year_end, authority=_pinned_operation())[_RETA]
    refund_box = routes[(_RETA, RegularizationFlow.REFUND)]
    excess_box = routes[(_RETA, RegularizationFlow.REFUND_EXCESS)]
    assert excess_box not in {ordinary_box, refund_box}
    boxes = _box_values(_revision(year), result)
    if refund_box == ordinary_box:
        assert boxes == {excess_box: yielded}
    else:
        assert boxes == {ordinary_box: Decimal("1000.00"), refund_box: lowered, excess_box: yielded}


@pytest.mark.parametrize("year", _ENVELOPE_YEARS)
def test_a_regularisation_refund_lowers_the_pago_fraccionado_expenses_and_is_no_income(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """Box 02 of Modelo 130 takes the year's cuotas less the refund; the refund never enters box 01.

    Hand figure: 1.000,00 of cuotas and a refund of 40,00 in the first half make 960,00.
    """
    ordinary = tuple(_cuota(f"reta-{year}-{month}", year, month) for month in (1, 2, 3, 4))
    refunded = _regularization(f"reta-reg-devolucion-{year}", year, _REFUNDED, TransactionDirection.INCOMING)
    catalogue = TransactionCatalogue.from_transactions((*ordinary, refunded), authority=operation)
    period = renta_income_aggregation_period(year, "2T")

    with bundled_indexed_authority().operation() as operation:
        expenses = aggregate_renta_gasto_ledger(
            catalogue,
            bucket_id=_BUCKET,
            period=period,
            modelo="130",
            target_casilla_id=validated_casilla_id("gastos-deducibles-previos"),
            accept_activity_marker=True,
            operation=operation,
        )
    income = aggregate_renta_income_ledger(
        catalogue,
        bucket_id=_BUCKET,
        period=period,
        modelo="130",
        target_casilla_id=validated_casilla_id("01"),
        activity_category_matcher=m130_activity_category_matcher,
        employment_category_matcher=m130_employment_category_matcher,
        authority=_pinned_operation(),
    )

    assert expenses.issues == ()
    assert sum((o.deductible_amount for o in expenses.observations), Decimal(0)) == Decimal("960.00")
    assert refunded.transaction_id not in {o.transaction_id for o in income.observations}
    assert refunded.transaction_id not in {issue.transaction_id for issue in income.issues}
