"""Modelo 100 and the fourth-quarter Modelo 130 read one ledger to the same figures.

The pago fraccionado is computed on the yield of the annual return (RIRPF art. 110.1.a), so each
case runs both returns' real income and expense resolvers over the same year. Every expected
figure is worked by hand from the synthetic invoices beside it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import supported_authored_exercises
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import PaymentStatus
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.user_profile.values import UserProfileFact
from ...actividad_asset.history import ActivityAssetHistory
from ..ledger_without_contradictions import ledger_without_contradictions
from ..modelo_bindings import LedgerRentaIncomeAggregationSourceResolver
from ..modelo_bindings_renta_expenses import (
    LedgerRentaGastosEstimacionDirectaAggregationSourceResolver,
    LedgerRentaGastosPagoFraccionadoAggregationSourceResolver,
)
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    StaticActivityAssetHistoryRepository,
    cash_criterion_profile,
    domestic_iva_invoice,
    empty_prorrata_repository,
    left_out_movements,
    m130_box,
)
from .ledger_transaction_support import ledger_raw_transaction
from .renta_income_aggregation_support import catalogue_read_ports
from .usage_ratio_support import no_stored_usage_ratios

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_IN = TransactionDirection.INCOMING
_OUT = TransactionDirection.OUTGOING
_M130_INCOME = "modelo-130-actividad-economica-ingresos-cumulative"
_M100_INCOME = "renta-ledger-income-0171"
_M100_OTHER_INCOME = "renta-ledger-otros-ingresos-0178"
_M100_OTHER_EXPENSE = "renta-ledger-expense-0217-deductible"
_ACTIVITY_START = "censo.activity_start_date"

_EXPENSE_EDITIONS = tuple(
    year
    for year in supported_authored_exercises("100")
    if any(
        binding.id == _M100_OTHER_EXPENSE
        for binding in published_snapshot("100", filing_year=year, period="0A").revision.bindings
    )
)


def _row(
    name: str,
    direction: TransactionDirection,
    on: date,
    amount: str,
    *,
    stated: tuple[str, str] | None = None,
    currency: str = "EUR",
    eur: str | None = None,
    category: str = "asesoria_fiscal",
) -> Transaction:
    conversion = (
        {}
        if eur is None
        else {
            "fx_rate": Decimal(eur) / Decimal(amount),
            "value_in_eur": Decimal(eur),
            "rate_source": "ECB",
            "rate_date": on.isoformat(),
        }
    )
    figures = (
        {}
        if stated is None
        else {
            "taxable_base": Decimal(stated[0]),
            "iva_amount": Decimal(stated[1]),
            "iva_rate": Decimal("0.21"),
        }
    )
    return Transaction.model_validate(
        {
            "raw": ledger_raw_transaction(name, booked_date=on, amount=Decimal(amount), currency=currency),
            "direction": direction,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": category if direction is _OUT else None,
            "irpf_category": "actividad_economica" if direction is _IN else None,
            "classified_at": datetime(1980, 2, 11, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
            **figures,
            **conversion,
        }
    )


def _invoiced(
    kind: InvoiceKind,
    number: str,
    on: date,
    base: str,
    cuota: str,
    rows: Iterable[Transaction] = (),
    *,
    status: PaymentStatus = PaymentStatus.PAID,
) -> tuple[Invoice, tuple[Transaction, ...]]:
    paid = tuple(rows)
    invoice = domestic_iva_invoice(
        number,
        kind=kind,
        issued_at=on,
        taxable_base=Decimal(base),
        iva_amount=Decimal(cuota),
        linked_transaction_ids=tuple(row.transaction_id for row in paid),
    ).model_copy(update={"payment_status": status})
    return invoice, tuple(row.model_copy(update={"invoice_id": invoice.invoice_id}) for row in paid)


class _Returns:
    """The four resolutions of one year's ledger."""

    def __init__(
        self,
        year: int,
        records: Sequence[tuple[Invoice, tuple[Transaction, ...]]],
        operation: PinnedAuthorityOperation,
        *,
        loose: Sequence[Transaction] = (),
        activity_start: date | None = None,
        quarter: str = "4T",
        cash: bool = False,
    ) -> None:
        rows = [*loose, *(row for _invoice, linked in records for row in linked)]
        self._transactions = TransactionCatalogue.from_transactions(rows, authority=operation)
        self._invoices = InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice, _rows in records})
        self._facts = (
            () if activity_start is None else (UserProfileFact(path=_ACTIVITY_START, value=activity_start.isoformat()),)
        )
        self._operation = operation
        self._cash_years = (year,) if cash else ()
        self.annual_income, self.annual_expense = self._resolve("100", year, "0A")
        self.instalment_income, self.instalment_expense = self._resolve("130", year, quarter)

    def _resolve(
        self, modelo: str, year: int, code: str
    ) -> tuple[CalculationSourceResolution, CalculationSourceResolution]:
        context = CalculationSourceContext(
            bucket_id=BUCKET_ID,
            modelo=modelo,
            filing_year=year,
            period=Period.from_year_and_code(year, code),
            revision=published_snapshot(modelo, filing_year=year, period=code).revision,
            profile=cash_criterion_profile(*self._cash_years, extra_facts=self._facts),
            operation=self._operation,
        )
        repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
        repository.save(self._transactions, operation=self._operation)
        ports = catalogue_read_ports(invoices=self._invoices, transactions=self._transactions)
        ledger = ledger_without_contradictions(context, invoice_reader=ports.invoice_reader, transactions=repository)
        assets = StaticActivityAssetHistoryRepository(ActivityAssetHistory())
        income = LedgerRentaIncomeAggregationSourceResolver(
            activity_asset_history_repository=assets,
            transaction_repository=ledger.transactions,
            ports=ledger.read_ports,
        )
        expense = (
            LedgerRentaGastosEstimacionDirectaAggregationSourceResolver(
                ports=ledger.read_ports,
                prorrata_register_repository=empty_prorrata_repository(),
                usage_ratio_profile_loader=no_stored_usage_ratios,
                activity_asset_history_repository=assets,
            )
            if modelo == "100"
            else LedgerRentaGastosPagoFraccionadoAggregationSourceResolver(
                transaction_repository=ledger.transactions,
                invoice_reader=ledger.invoice_reader,
                prorrata_register_repository=empty_prorrata_repository(),
                usage_ratio_profile_loader=no_stored_usage_ratios,
                activity_asset_history_repository=assets,
            )
        )
        return (
            ledger.naming(income.resolve(context), kind=InvoiceKind.ISSUED),
            ledger.naming(expense.resolve(context), kind=InvoiceKind.RECEIVED),
        )

    @property
    def annual_expenses(self) -> Decimal:
        return sum(
            (
                value
                for binding, value in self.annual_expense.binding_values.items()
                if binding.startswith("renta-ledger-expense-")
            ),
            Decimal("0"),
        )

    @property
    def instalment_expenses(self) -> Decimal:
        return m130_box(self.instalment_expense)


def _notes(resolution: CalculationSourceResolution, sentence: CalculationNoteSentence) -> list[Mapping[str, str]]:
    return [
        dict(item.fact.values)
        for item in resolution.diagnostics
        if item.fact is not None and item.fact.sentence is sentence
    ]


@pytest.mark.parametrize("year", _EXPENSE_EDITIONS)
def test_an_invoice_paid_in_parts_counts_the_base_each_payment_states_in_both(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """Two payments of 121,00 state 100,00 of base each, so the 200,00 of the invoice is deducted once."""
    parts = tuple(
        _row(f"part-{month}", _OUT, date(year, month, 10), "121.00", stated=("100.00", "21.00")) for month in (2, 5)
    )
    returns = _Returns(
        year, [_invoiced(InvoiceKind.RECEIVED, "R-1", date(year, 2, 1), "200.00", "42.00", parts)], operation
    )

    assert returns.annual_expenses == Decimal("200.00")
    assert returns.instalment_expenses == Decimal("200.00")


@pytest.mark.parametrize("year", _EXPENSE_EDITIONS)
def test_a_payment_its_invoice_contradicts_is_left_out_of_both_and_named(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """The movement states 100,00 of base where its invoice states 90,00, so neither return counts it."""
    row = _row("differs", _OUT, date(year, 2, 10), "121.00", stated=("100.00", "21.00"))
    returns = _Returns(
        year, [_invoiced(InvoiceKind.RECEIVED, "R-2", date(year, 2, 1), "90.00", "18.90", (row,))], operation
    )

    assert returns.annual_expenses == returns.instalment_expenses == Decimal("0")
    named = [(row.transaction_id, "contradicts_linked_invoice")]
    assert left_out_movements(returns.annual_expense) == named
    assert left_out_movements(returns.instalment_expense) == named


@pytest.mark.parametrize("year", _EXPENSE_EDITIONS)
def test_every_expense_enters_both_returns_in_cents(year: int, operation: PinnedAuthorityOperation) -> None:
    """USD 10,00 at 0,98765 is 9,8765 EUR; each of two such rows is 9,88, so both returns add up to 19,76."""
    rows = [_row(f"usd-{n}", _OUT, date(year, 2, n), "10.00", currency="USD", eur="9.8765") for n in (10, 11)]
    stated = [row.model_copy(update={"taxable_base": Decimal("10.00"), "iva_amount": Decimal("0")}) for row in rows]
    returns = _Returns(year, [], operation, loose=stated, cash=True)

    assert returns.annual_expenses == Decimal("19.76")
    assert returns.instalment_expenses == Decimal("19.76")


@pytest.mark.parametrize("year", _EXPENSE_EDITIONS)
def test_an_exchange_gain_is_income_and_a_loss_an_expense_in_both(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """Two sales of 1.210,00 EUR are collected in pounds worth 1.240,00 and 1.190,00 EUR.

    The invoices count for their 2.000,00 of base. The 30,00 above is further income (box 0178,
    casilla 01) and the 20,00 below a further expense (box 0217, casilla 02).
    """
    gained = _row("gain", _IN, date(year, 3, 10), "1000.00", currency="GBP", eur="1240.00")
    lost = _row("loss", _IN, date(year, 4, 10), "1000.00", currency="GBP", eur="1190.00")
    returns = _Returns(
        year,
        [
            _invoiced(InvoiceKind.ISSUED, "V-1", date(year, 2, 1), "1000.00", "210.00", (gained,)),
            _invoiced(InvoiceKind.ISSUED, "V-2", date(year, 2, 1), "1000.00", "210.00", (lost,)),
        ],
        operation,
    )

    assert returns.annual_income.binding_values[_M100_INCOME] == Decimal("2000.00")
    assert returns.annual_expense.binding_values[_M100_OTHER_INCOME] == Decimal("30.00")
    assert returns.annual_expense.binding_values[_M100_OTHER_EXPENSE] == Decimal("20.00")
    assert returns.instalment_income.binding_values[_M130_INCOME] == Decimal("2030.00")
    assert returns.instalment_expenses == Decimal("20.00")
    for income in (returns.annual_income, returns.instalment_income):
        assert _notes(income, CalculationNoteSentence.COLLECTION_EXCHANGE_GAIN) == [
            {"invoice": "V-1", "amount": "30.00"}
        ]
        assert _notes(income, CalculationNoteSentence.COLLECTION_EXCHANGE_LOSS) == [
            {"invoice": "V-2", "amount": "20.00"}
        ]
        assert _notes(income, CalculationNoteSentence.COLLECTION_EXCHANGE_DIFFERENCE) == []


def test_an_exchange_difference_belongs_to_the_year_the_invoice_is_collected(
    operation: PinnedAuthorityOperation,
) -> None:
    """An invoice of December collected in January is income of the first year and its gain of the second."""
    first, second = _EXPENSE_EDITIONS[-2:]
    assert second == first + 1
    gained = _row("gain", _IN, date(second, 1, 10), "1000.00", currency="GBP", eur="1240.00")
    records = [_invoiced(InvoiceKind.ISSUED, "V-1", date(first, 12, 1), "1000.00", "210.00", (gained,))]

    accrued = _Returns(first, records, operation)
    collected = _Returns(second, records, operation)

    assert accrued.annual_income.binding_values[_M100_INCOME] == Decimal("1000.00")
    assert accrued.annual_expense.binding_values[_M100_OTHER_INCOME] == Decimal("0")
    assert accrued.instalment_income.binding_values[_M130_INCOME] == Decimal("1000.00")
    assert collected.annual_income.binding_values[_M100_INCOME] == Decimal("0")
    assert collected.annual_expense.binding_values[_M100_OTHER_INCOME] == Decimal("30.00")
    assert collected.instalment_income.binding_values[_M130_INCOME] == Decimal("30.00")


@pytest.mark.parametrize("year", _EXPENSE_EDITIONS)
def test_income_before_the_activity_started_is_left_out_of_both_and_named(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """The activity starts on 21 June: only the 400,00 invoice of 1 July is its income.

    A January sale already collected is named by its movement, a March one never collected by its invoice.
    """
    early = _row("early", _IN, date(year, 2, 10), "1210.00")
    late = _row("late", _IN, date(year, 7, 10), "484.00")
    records = [
        _invoiced(InvoiceKind.ISSUED, "V-1", date(year, 1, 22), "1000.00", "210.00", (early,)),
        _invoiced(InvoiceKind.ISSUED, "V-2", date(year, 3, 1), "500.00", "105.00", status=PaymentStatus.PENDING),
        _invoiced(InvoiceKind.ISSUED, "V-3", date(year, 7, 1), "400.00", "84.00", (late,)),
    ]
    returns = _Returns(year, records, operation, activity_start=date(year, 6, 21))

    assert returns.annual_income.binding_values[_M100_INCOME] == Decimal("400.00")
    assert returns.instalment_income.binding_values[_M130_INCOME] == Decimal("400.00")
    for income in (returns.annual_income, returns.instalment_income):
        assert left_out_movements(income) == [(early.transaction_id, "before_activity_start")]
        (unpaid,) = _notes(income, CalculationNoteSentence.ISSUED_INVOICE_BEFORE_ACTIVITY_START)
        assert (unpaid["invoice"], unpaid["row_amount"]) == ("V-2", "605.00")


def test_a_quarter_wholly_before_the_first_sale_of_the_activity_declares_no_income(
    operation: PinnedAuthorityOperation,
) -> None:
    year = _EXPENSE_EDITIONS[-1]
    early = _row("early", _IN, date(year, 2, 10), "1210.00")
    records = [_invoiced(InvoiceKind.ISSUED, "V-1", date(year, 1, 22), "1000.00", "210.00", (early,))]

    started = _Returns(year, records, operation, activity_start=date(year, 6, 21), quarter="2T")
    unstated = _Returns(year, records, operation, quarter="2T")

    assert started.instalment_income.binding_values[_M130_INCOME] == Decimal("0")
    assert unstated.instalment_income.binding_values[_M130_INCOME] == Decimal("1000.00")


@pytest.mark.parametrize("year", _EXPENSE_EDITIONS)
def test_income_from_the_first_day_of_the_activity_counts(year: int, operation: PinnedAuthorityOperation) -> None:
    on = date(year, 6, 21)
    records = [_invoiced(InvoiceKind.ISSUED, "V-1", on, "1000.00", "210.00", (_row("first-day", _IN, on, "1210.00"),))]
    returns = _Returns(year, records, operation, activity_start=on)

    assert returns.annual_income.binding_values[_M100_INCOME] == Decimal("1000.00")
    assert returns.instalment_income.binding_values[_M130_INCOME] == Decimal("1000.00")
