"""Modelo 130 leaves out a movement and its invoice when their figures disagree, and names both.

One quarter's ledger runs through the real income and expense resolvers. The
boxes are the hand-worked totals of the pairs that agree: a sale of 1.000,00 of
base and a purchase of 200,00 of base. The other sale states 500,00 where its
invoice states 450,00, and the other purchase 100,00 where its invoice states
90,00, so neither record of either pair reaches a box.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....core.aggregation import BindingSourceKind
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...actividad_asset.history import ActivityAssetHistory
from ..ledger_without_contradictions import LedgerWithoutContradictions, ledger_without_contradictions
from ..modelo_bindings import LedgerRentaIncomeAggregationSourceResolver
from ..modelo_bindings_renta_expenses import LedgerRentaGastosPagoFraccionadoAggregationSourceResolver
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

_YEAR = filing_year_envelope().horizon
_ON = date(_YEAR, 2, 10)
_LATER = date(_YEAR, 4, 10)
_INCOME_BOX = "modelo-130-actividad-economica-ingresos-cumulative"
_IN = TransactionDirection.INCOMING
_OUT = TransactionDirection.OUTGOING


def _pair(
    name: str, direction: TransactionDirection, *, movement: tuple[str, str], invoice: tuple[str, str], on: date = _ON
) -> tuple[Transaction, Invoice]:
    """A movement and the invoice it settles, each stating its own base and cuota at 21 %."""
    base, cuota = (Decimal(figure) for figure in movement)
    row = Transaction.model_validate(
        {
            "raw": ledger_raw_transaction(name, booked_date=on, amount=base + cuota),
            "direction": direction,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": "asesoria_fiscal" if direction is _OUT else None,
            "classified_at": datetime(1980, 2, 11, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
            "taxable_base": base,
            "iva_rate": Decimal("0.21"),
            "iva_amount": cuota,
        }
    )
    paid = domestic_iva_invoice(
        name.upper(),
        kind=InvoiceKind.ISSUED if direction is _IN else InvoiceKind.RECEIVED,
        issued_at=_ON,
        taxable_base=Decimal(invoice[0]),
        iva_amount=Decimal(invoice[1]),
        linked_transaction_ids=(row.transaction_id,),
    )
    return row.model_copy(update={"invoice_id": paid.invoice_id}), paid


def _context(operation: PinnedAuthorityOperation) -> CalculationSourceContext:
    return CalculationSourceContext(
        bucket_id=BUCKET_ID,
        modelo="130",
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        revision=published_snapshot("130", filing_year=_YEAR, period="1T").revision,
        profile=cash_criterion_profile(_YEAR),
        operation=operation,
    )


def _ledger(
    pairs: tuple[tuple[Transaction, Invoice], ...], operation: PinnedAuthorityOperation
) -> LedgerWithoutContradictions:
    transactions = TransactionCatalogue.from_transactions([row for row, _invoice in pairs], authority=operation)
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(transactions, operation=operation)
    invoices = InvoiceCatalogue(invoices={invoice.invoice_id: invoice for _row, invoice in pairs})
    ports = catalogue_read_ports(invoices=invoices, transactions=transactions)
    return ledger_without_contradictions(
        _context(operation), invoice_reader=ports.invoice_reader, transactions=repository
    )


def _income(ledger: LedgerWithoutContradictions, operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    resolver = LedgerRentaIncomeAggregationSourceResolver(
        activity_asset_history_repository=StaticActivityAssetHistoryRepository(ActivityAssetHistory()),
        transaction_repository=ledger.transactions,
        ports=ledger.read_ports,
    )
    return ledger.naming(resolver.resolve(_context(operation)), kind=InvoiceKind.ISSUED)


def _expense(ledger: LedgerWithoutContradictions, operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    resolver = LedgerRentaGastosPagoFraccionadoAggregationSourceResolver(
        transaction_repository=ledger.transactions,
        invoice_reader=ledger.invoice_reader,
        prorrata_register_repository=empty_prorrata_repository(),
        usage_ratio_profile_loader=no_stored_usage_ratios,
        activity_asset_history_repository=StaticActivityAssetHistoryRepository(ActivityAssetHistory()),
    )
    return ledger.naming(resolver.resolve(_context(operation)), kind=InvoiceKind.RECEIVED)


def _invoices_named(resolution: CalculationSourceResolution) -> list[dict[str, str]]:
    return [
        dict(item.fact.values)
        for item in resolution.diagnostics
        if item.fact is not None and item.fact.sentence is CalculationNoteSentence.LEDGER_INVOICE_LEFT_OUT
    ]


def test_only_the_pairs_that_agree_reach_a_box_and_both_records_of_the_others_are_named(
    operation: PinnedAuthorityOperation,
) -> None:
    sale = _pair("sale-agrees", _IN, movement=("1000.00", "210.00"), invoice=("1000.00", "210.00"))
    purchase = _pair("buy-agrees", _OUT, movement=("200.00", "42.00"), invoice=("200.00", "42.00"))
    wrong_sale = _pair("sale-differs", _IN, movement=("500.00", "105.00"), invoice=("450.00", "94.50"))
    wrong_purchase = _pair("buy-differs", _OUT, movement=("100.00", "21.00"), invoice=("90.00", "18.90"))
    ledger = _ledger((sale, purchase, wrong_sale, wrong_purchase), operation)

    income = _income(ledger, operation)
    expense = _expense(ledger, operation)

    assert income.binding_values[_INCOME_BOX] == Decimal("1000.00")
    assert m130_box(expense) == Decimal("200.00")
    assert left_out_movements(income) == [(wrong_sale[0].transaction_id, "contradicts_linked_invoice")]
    assert left_out_movements(expense) == [(wrong_purchase[0].transaction_id, "contradicts_linked_invoice")]
    assert _invoices_named(income) == [
        {
            "row_date": _ON.isoformat(),
            "invoice_number": "SALE-DIFFERS",
            "counterparty": "Cliente ES",
            "row_amount": "544.50",
            "row_currency": "EUR",
        }
    ]
    assert [note["invoice_number"] for note in _invoices_named(expense)] == ["BUY-DIFFERS"]


def test_a_source_the_declaration_does_not_use_names_no_payment(operation: PinnedAuthorityOperation) -> None:
    """The Modelo 100 expense resolver runs in a 130 for its register sources only, so it repeats no note."""
    pair = _pair("differs", _OUT, movement=("100.00", "21.00"), invoice=("90.00", "18.90"))
    ledger = _ledger((pair,), operation)
    unused = _expense(ledger, operation).model_copy(
        update={
            "owned_sources": (BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION,),
            "diagnostics": (),
        }
    )

    assert ledger.naming(unused, kind=InvoiceKind.RECEIVED).diagnostics == ()


def test_a_pair_that_agrees_leaves_the_ledger_readers_untouched(operation: PinnedAuthorityOperation) -> None:
    ledger = _ledger((_pair("agrees", _IN, movement=("10.00", "2.10"), invoice=("10.00", "2.10")),), operation)

    assert ledger.left_out == ()
    assert type(ledger.transactions) is InMemoryTransactionCatalogueRepository


def test_an_invoice_of_the_quarter_paid_after_it_is_judged_by_that_payment(
    operation: PinnedAuthorityOperation,
) -> None:
    late = _pair("paid-later", _IN, movement=("500.00", "105.00"), invoice=("450.00", "94.50"), on=_LATER)

    ledger = _ledger((late,), operation)

    assert [invoice.number for payment in ledger.left_out for invoice in payment.invoices] == ["PAID-LATER"]
