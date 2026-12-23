"""What Modelo 130 and Modelo 100 declare when one receipt pays several issued invoices.

Each invoice is 1.000,00 base + 210,00 IVA - 150,00 retencion, so it leaves 1.060,00 to be paid
and two leave 2.120,00. The receipt is shared out oldest invoice first, as the invoice view shows
it, and each invoice supplies its own base and retencion for the part it is paid.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.enums import InvoiceClass, PaymentStatus
from ....domain.invoices.models import Invoice
from ....domain.invoices.tests.catalogue_support import build_invoice_catalogue
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.user_profile.values import UserProfileFact
from ..renta_shared_receipts import divide_shared_receipts
from ..source_mesh import CalculationSourceResolution
from .ledger_source_mesh_support import left_out_movements
from .test_renta_imputation_criterion import (
    BASE,
    CASH,
    DEVENGO,
    EARLIER,
    INCOME_M130_01,
    LATER,
    declared,
    issued,
    renta_imputation_criterion_receipt,
    resolve,
    unresolved_bindings,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_CREDIT_M130_06 = "modelo-130-actividad-economica-retenciones-cumulative"
_INCOME_M100 = "renta-ledger-income-0171"
_BOTH = Decimal("2000.00")
_DEVENGO = declared((EARLIER, DEVENGO), (LATER, DEVENGO))
_CASH = declared((EARLIER, CASH), (LATER, CASH))
_EVERY_STATEMENT = [
    pytest.param((), id="undeclared"),
    pytest.param(_DEVENGO, id="devengo"),
    pytest.param(_CASH, id="cobros_y_pagos"),
]


def _receipt(eur: str, on: date, *, currency: str = "EUR", names: Invoice | None = None) -> Transaction:
    """One receipt worth ``eur``; a foreign one is stated at 0,80 of it."""
    row = renta_imputation_criterion_receipt(
        on, amount=Decimal(eur), invoice_id=None if names is None else names.invoice_id
    )
    if currency == "EUR":
        return row
    stated = row.model_dump(mode="python", exclude={"transaction_id"})
    stated["raw"] = row.raw.model_copy(update={"currency": currency, "amount": Decimal(eur) * Decimal("0.8")})
    stated.update(fx_rate=Decimal("1.25"), value_in_eur=Decimal(eur), rate_source="ECB", rate_date=on.isoformat())
    return Transaction.model_validate(stated)


def _invoices(
    operation: PinnedAuthorityOperation,
    *linked: tuple[str, ...],
    accrued: tuple[date, ...] | None = None,
    status: PaymentStatus = PaymentStatus.PENDING,
) -> tuple[Invoice, ...]:
    days = accrued or tuple(date(LATER, 1, 20 + position) for position in range(len(linked)))
    return tuple(
        issued(day, linked=ids, number=f"F-{position}", authority=operation).model_copy(
            update={"payment_status": status}
        )
        for position, (day, ids) in enumerate(zip(days, linked, strict=True), start=1)
    )


def _quarter(
    operation: PinnedAuthorityOperation,
    facts: tuple[UserProfileFact, ...],
    rows: tuple[Transaction, ...],
    invoices: tuple[Invoice, ...],
) -> CalculationSourceResolution:
    return resolve(operation, facts, rows=rows, invoices=invoices, year=LATER, modelo="130", period="1T")


def _differences(resolution: CalculationSourceResolution) -> list[dict[str, str]]:
    return [
        dict(item.fact.values)
        for item in resolution.diagnostics
        if item.fact is not None and item.fact.sentence is CalculationNoteSentence.COLLECTION_EXCHANGE_GAIN
    ]


@pytest.mark.parametrize(
    ("eur", "currency", "differences"),
    [
        pytest.param("2120.00", "EUR", [], id="euro"),
        pytest.param("2130.00", "GBP", [{"amount": "10.00", "invoice": "F-2"}], id="pounds-with-a-gain"),
    ],
)
@pytest.mark.parametrize("facts", _EVERY_STATEMENT)
def test_one_receipt_for_two_invoices_declares_both(
    operation: PinnedAuthorityOperation,
    facts: tuple[UserProfileFact, ...],
    eur: str,
    currency: str,
    differences: list[dict[str, str]],
) -> None:
    on = date(LATER, 2, 18)
    row_id = _receipt(eur, on, currency=currency).transaction_id
    invoices = _invoices(operation, (row_id,), (row_id,))
    row = _receipt(eur, on, currency=currency, names=invoices[-1])

    resolution = _quarter(operation, facts, (row,), invoices)

    assert resolution.binding_values[INCOME_M130_01] == _BOTH + sum(
        (Decimal(difference["amount"]) for difference in differences), Decimal("0")
    )
    assert resolution.binding_values[_CREDIT_M130_06] == Decimal("300.00")
    assert unresolved_bindings(resolution) == set()
    assert left_out_movements(resolution) == []
    assert _differences(resolution) == differences
    # The person knows one movement, so the parts read from it are never named.
    assert resolution.source_transaction_ids == (row.transaction_id,)
    annual = resolve(operation, facts, rows=(row,), invoices=invoices, year=LATER)
    assert annual.binding_values[_INCOME_M100] == _BOTH


@pytest.mark.parametrize(
    ("facts", "income"),
    [
        # Accrual counts what is billed; cash counts F-1 whole and 1040/1060 of F-2.
        pytest.param(_DEVENGO, _BOTH, id="devengo"),
        pytest.param(_CASH, Decimal("1981.13"), id="cobros_y_pagos"),
    ],
)
def test_a_short_shared_receipt_leaves_the_newest_invoice_part_paid(
    operation: PinnedAuthorityOperation, facts: tuple[UserProfileFact, ...], income: Decimal
) -> None:
    on = date(LATER, 2, 18)
    row_id = _receipt("2100.00", on, currency="GBP").transaction_id
    invoices = _invoices(operation, (row_id,), (row_id,))
    row = _receipt("2100.00", on, currency="GBP", names=invoices[0])

    resolution = _quarter(operation, facts, (row,), invoices)

    assert resolution.binding_values[INCOME_M130_01] == income
    assert left_out_movements(resolution) == []


@pytest.mark.parametrize(
    ("facts", "income"),
    [
        # F-1 accrued the year before. Under cash the later receipt completes its last 560 of 1060 and pays F-2.
        pytest.param(_DEVENGO, BASE, id="devengo"),
        pytest.param(_CASH, Decimal("1528.30"), id="cobros_y_pagos"),
    ],
)
def test_a_receipt_shared_with_last_years_invoice_is_divided_with_last_years_receipts(
    operation: PinnedAuthorityOperation, facts: tuple[UserProfileFact, ...], income: Decimal
) -> None:
    before, after = date(EARLIER, 12, 20), date(LATER, 2, 18)
    first, second = _receipt("500.00", before).transaction_id, _receipt("1620.00", after).transaction_id
    invoices = _invoices(operation, (first, second), (second,), accrued=(date(EARLIER, 12, 1), date(LATER, 1, 20)))
    rows = (_receipt("500.00", before, names=invoices[0]), _receipt("1620.00", after, names=invoices[1]))

    resolution = _quarter(operation, facts, rows, invoices)

    assert resolution.binding_values[INCOME_M130_01] == income
    assert left_out_movements(resolution) == []


def test_a_receipt_above_the_only_invoice_it_is_linked_to_still_holds_the_box(
    operation: PinnedAuthorityOperation,
) -> None:
    """1.200,00 for F-1 alone: its 140,00 of excess matches what F-2 lacks, but no link says it paid F-2."""
    alone, shared = date(LATER, 2, 10), date(LATER, 2, 18)
    first, second = _receipt("1200.00", alone).transaction_id, _receipt("920.00", shared).transaction_id
    invoices = _invoices(operation, (first, second), (second,))
    rows = (_receipt("1200.00", alone, names=invoices[0]), _receipt("920.00", shared, names=invoices[1]))

    resolution = _quarter(operation, _DEVENGO, rows, invoices)

    assert INCOME_M130_01 in unresolved_bindings(resolution)
    assert first in {transaction_id for transaction_id, _ in left_out_movements(resolution)}


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            {
                "currency": "GBP",
                "fx_rate": Decimal("1.25"),
                "fx_rate_date": date(LATER, 1, 20),
                "fx_rate_source": "ECB",
                "fx_rate_observation_date": date(LATER, 1, 20),
            },
            id="an-invoice-in-the-receipts-own-foreign-currency",
        ),
        pytest.param(
            {
                "invoice_class": InvoiceClass.from_registry("RECTIFICATIVA"),
                "series": "R",
                "rectifies_invoice_number": "F-0",
            },
            id="a-correction",
        ),
    ],
)
def test_a_receipt_whose_shares_cannot_be_read_is_left_whole(
    operation: PinnedAuthorityOperation, change: dict[str, object]
) -> None:
    row_id = _receipt("2130.00", date(LATER, 2, 18), currency="GBP").transaction_id
    changed, other = _invoices(operation, (row_id,), (row_id,))
    invoices = build_invoice_catalogue((changed.model_copy(update=change), other))
    row = _receipt("2130.00", date(LATER, 2, 18), currency="GBP", names=other)
    transactions = TransactionCatalogue.from_transactions((row,), authority=operation)
    assert other.bucket_id is not None

    divided = divide_shared_receipts(transactions, invoices, bucket_id=other.bucket_id, authority=operation)

    assert divided.sources == {}
    assert divided.transactions is transactions
