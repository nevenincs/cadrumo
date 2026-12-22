"""Modelo 130 counts the complete movements and leaves out and names every incomplete one.

One quarter's ledger runs through both real activity resolvers, income and
expense. The boxes are the hand-worked totals of the two complete rows: a sale
of 1.000,00 of base plus 210,00 of IVA, and a purchase of 200,00 of base plus
42,00 of IVA. The other rows lack something, each a different thing, so none
reaches a box, none withholds one, and each has exactly one note.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...actividad_asset.history import ActivityAssetHistory
from ..modelo_bindings import LedgerRentaIncomeAggregationSourceResolver
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    StaticActivityAssetHistoryRepository,
    cash_criterion_profile,
    left_out_movements,
    m130_box,
    reasons,
    resolve_m130,
)
from .ledger_transaction_support import ledger_raw_transaction
from .renta_income_aggregation_support import catalogue_read_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_ON = date(_YEAR, 2, 10)
_INCOME_BOX = "modelo-130-actividad-economica-ingresos-cumulative"
_HOLDING_REASONS = {"unresolved_binding", "source_domain_not_ready", "source_issue"}


def _movement(name: str, amount: str, direction: TransactionDirection, **facts: object) -> Transaction:
    """One bank movement of the first quarter, business unless ``facts`` say otherwise."""
    fields: dict[str, object] = {
        "raw": ledger_raw_transaction(name, booked_date=_ON, amount=Decimal(amount)),
        "direction": direction,
        "group_label": None,
        "source_jurisdiction": "ES",
        "business_classification": BusinessClassification.BUSINESS,
        "classified_at": datetime(1980, 2, 11, 13, 0, tzinfo=UTC),
        "classified_by": "manual",
        **facts,
    }
    return Transaction.model_validate(fields)


def _figures(base: str, cuota: str) -> dict[str, object]:
    return {"taxable_base": Decimal(base), "iva_rate": Decimal("0.21"), "iva_amount": Decimal(cuota)}


_IN = TransactionDirection.INCOMING
_OUT = TransactionDirection.OUTGOING

_COMPLETE_SALE = _movement("complete-sale", "1210.00", _IN, **_figures("1000.00", "210.00"))
_COMPLETE_PURCHASE = _movement(
    "complete-purchase", "242.00", _OUT, category_id="asesoria_fiscal", **_figures("200.00", "42.00")
)
_UNCATEGORISED_SALE = _movement("uncategorised-sale", "300.00", _IN)
_UNCATEGORISED_PURCHASE = _movement("uncategorised-purchase", "80.00", _OUT, category_id="asesoria_fiscal")
_UNCLASSIFIED_PAYMENT = _movement(
    "unclassified-payment",
    "55.00",
    _OUT,
    business_classification=BusinessClassification.NOT_YET_PROCESSED,
)
# 100,00 at 21 % is 21,00 of cuota, not the 31,00 recorded; the amounts add up to what was paid.
_INCONSISTENT_PURCHASE = _movement(
    "inconsistent-purchase", "131.00", _OUT, category_id="asesoria_fiscal", **_figures("100.00", "31.00")
)

_LEDGER = (
    _COMPLETE_SALE,
    _COMPLETE_PURCHASE,
    _UNCATEGORISED_SALE,
    _UNCATEGORISED_PURCHASE,
    _UNCLASSIFIED_PAYMENT,
    _INCONSISTENT_PURCHASE,
)


def _income(rows: tuple[Transaction, ...], operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    transactions = TransactionCatalogue.from_transactions(rows, authority=operation)
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(transactions, operation=operation)
    return LedgerRentaIncomeAggregationSourceResolver(
        activity_asset_history_repository=StaticActivityAssetHistoryRepository(ActivityAssetHistory()),
        transaction_repository=repository,
        ports=catalogue_read_ports(invoices=InvoiceCatalogue(), transactions=transactions),
    ).resolve(
        CalculationSourceContext(
            bucket_id=BUCKET_ID,
            modelo="130",
            filing_year=_YEAR,
            period=Period.from_year_and_code(_YEAR, "1T"),
            revision=published_snapshot("130", filing_year=_YEAR, period="1T").revision,
            profile=cash_criterion_profile(_YEAR),
            operation=operation,
        )
    )


def _expense(rows: tuple[Transaction, ...], operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    return resolve_m130(ActivityAssetHistory(), "1T", rows=rows, year=_YEAR, operation=operation)


def test_the_boxes_are_the_totals_of_the_complete_movements(operation: PinnedAuthorityOperation) -> None:
    income = _income(_LEDGER, operation)
    expense = _expense(_LEDGER, operation)

    assert income.binding_values[_INCOME_BOX] == Decimal("1000.00")
    assert m130_box(expense) == Decimal("200.00")
    assert not _HOLDING_REASONS & {*reasons(income), *reasons(expense)}


def test_each_incomplete_movement_is_named_once_with_what_it_lacks(operation: PinnedAuthorityOperation) -> None:
    named = left_out_movements(_income(_LEDGER, operation)) + left_out_movements(_expense(_LEDGER, operation))

    assert sorted(named) == sorted(
        [
            (_UNCATEGORISED_SALE.transaction_id, "uncategorised_movement"),
            (_UNCATEGORISED_PURCHASE.transaction_id, "uncategorised_movement"),
            (_UNCLASSIFIED_PAYMENT.transaction_id, "unclassified_business_state"),
            (_INCONSISTENT_PURCHASE.transaction_id, "inconsistent_iva_amount"),
        ]
    )


def test_a_note_says_which_movement_by_its_date_description_and_amount(operation: PinnedAuthorityOperation) -> None:
    resolution = _expense(_LEDGER, operation)

    (note,) = [
        item
        for item in resolution.diagnostics
        if item.source_ref == f"transaction:{_INCONSISTENT_PURCHASE.transaction_id}"
    ]
    assert note.reason == "ledger_movement_incomplete"
    assert note.fact is not None
    assert note.fact.sentence is CalculationNoteSentence.LEDGER_MOVEMENT_LEFT_OUT
    assert note.fact.row_refs == (_INCONSISTENT_PURCHASE.transaction_id,)
    assert dict(note.fact.values) == {
        "row_date": _ON.isoformat(),
        "row_description": "ledger row inconsistent-purchase",
        "row_amount": "-131.00",
        "row_currency": "EUR",
        "movement_gap": "inconsistent_iva_amount",
    }


def test_a_ledger_of_incomplete_movements_only_calculates_zero_boxes(operation: PinnedAuthorityOperation) -> None:
    incomplete = _LEDGER[2:]
    income = _income(incomplete, operation)
    expense = _expense(incomplete, operation)

    assert income.binding_values[_INCOME_BOX] == Decimal("0")
    assert m130_box(expense) == Decimal("0")
    assert not _HOLDING_REASONS & {*reasons(income), *reasons(expense)}


def _in_dollars(row: Transaction) -> Transaction:
    return row.model_copy(update={"raw": row.raw.model_copy(update={"currency": "USD"})})


def test_a_personal_movement_in_another_currency_is_not_the_declarations_to_name(
    operation: PinnedAuthorityOperation,
) -> None:
    personal = BusinessClassification.PERSONAL
    rows = (
        _in_dollars(_movement("personal-receipt", "300.00", _IN, business_classification=personal)),
        _in_dollars(_movement("personal-payment", "80.00", _OUT, business_classification=personal)),
    )

    assert left_out_movements(_income(rows, operation)) == []
    assert left_out_movements(_expense(rows, operation)) == []


def test_an_unconverted_business_movement_is_named_by_its_currency(operation: PinnedAuthorityOperation) -> None:
    sale = _in_dollars(_COMPLETE_SALE)
    purchase = _in_dollars(_COMPLETE_PURCHASE)

    assert left_out_movements(_income((sale,), operation)) == [(sale.transaction_id, "unsupported_currency")]
    assert left_out_movements(_expense((purchase,), operation)) == [(purchase.transaction_id, "unsupported_currency")]
