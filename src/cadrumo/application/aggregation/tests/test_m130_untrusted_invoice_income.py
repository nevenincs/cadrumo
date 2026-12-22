"""What Modelo 130 box 01 does with an income movement that states no base and names an issued invoice.

Worked invoice: 1.000,00 base + 210,00 IVA - 150,00 retencion leaves 1.060,00 to be paid.

- Banked whole, the invoice supplies the base: box 01 is 1.000,00 under either criterion of
  RIRPF art. 7, so it needs none declared.
- Banked at the invoice's amount while the invoice's own figures contradict its category, the
  figures are not used: box 01 is the 1.060,00 that reached the bank, and a note says so.
- Banked above the invoice in the invoice's own currency, the excess is explained by no
  document. No criterion explains it either, so box 01 waits on that movement and names it,
  rather than asking for the criterion.
- Banked above the invoice by a foreign transfer converted at another day's rate, the invoice
  is paid: box 01 is its 1.000,00 and a note states the exchange difference.
- One transfer of 2.130,00 for two such invoices exceeds the one the movement can name, in
  whatever currency it arrived: the excess is the other invoice's income, not the exchange's.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.user_profile.tests.imputation_criterion_facts import conflicting_criterion_facts

from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import IvaCategory
from ....domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ....domain.transactions.models import Transaction
from ....domain.user_profile.values import UserProfileFact
from ..source_mesh import CalculationSourceDiagnostic, CalculationSourceResolution
from .ledger_source_mesh_support import left_out_movements, reasons
from .test_renta_imputation_criterion import (
    BANKED,
    BASE,
    CASH,
    CRITERION,
    DEVENGO,
    INCOME_M130_01,
    LATER,
    declared,
    issued,
    renta_imputation_criterion_receipt,
    resolve,
    unresolved_bindings,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_ACCRUED = date(LATER, 1, 28)
_PAID = date(LATER, 2, 18)
_EVERY_STATEMENT = [
    pytest.param((), id="undeclared"),
    pytest.param(declared((LATER, DEVENGO)), id="devengo"),
    pytest.param(declared((LATER, CASH)), id="cobros_y_pagos"),
]


def _receipt(eur: str, *, on: date = _PAID, invoice_id: str | None = None, currency: str = "EUR") -> Transaction:
    """One receipt worth ``eur``; a foreign one is banked at twice the figure and carries its EUR value."""
    worth = Decimal(eur)
    if currency == "EUR":
        return renta_imputation_criterion_receipt(on, invoice_id=invoice_id, amount=worth)
    stored = renta_imputation_criterion_receipt(on, invoice_id=invoice_id, amount=worth * 2).model_dump()
    return Transaction.model_validate(
        {
            **{key: value for key, value in stored.items() if key != "transaction_id"},
            "raw": {**stored["raw"], "currency": currency},
            "fx_rate": Decimal("0.5"),
            "value_in_eur": worth,
            "rate_source": "ECB",
            "rate_date": on.isoformat(),
        }
    )


def _collected(
    eur: str,
    *,
    on: date = _PAID,
    currency: str = "EUR",
    numbers: tuple[str, ...] = ("F-1",),
    authority: GovernedFactSource,
) -> tuple[Transaction, tuple[Invoice, ...]]:
    """One receipt listed by every invoice of ``numbers``; the movement names the last, as linking leaves it."""
    receipt_id = _receipt(eur, on=on, currency=currency).transaction_id
    invoices = tuple(issued(_ACCRUED, linked=(receipt_id,), number=number, authority=authority) for number in numbers)
    return _receipt(eur, on=on, currency=currency, invoice_id=invoices[-1].invoice_id), invoices


def _first_quarter(
    operation: PinnedAuthorityOperation,
    facts: tuple[UserProfileFact, ...],
    row: Transaction,
    invoices: tuple[Invoice, ...],
) -> CalculationSourceResolution:
    return resolve(operation, facts, rows=(row,), invoices=invoices, year=LATER, modelo="130", period="1T")


def _box_note(resolution: CalculationSourceResolution) -> CalculationSourceDiagnostic:
    (note,) = [
        item
        for item in resolution.diagnostics
        if item.reason == "unresolved_binding" and item.binding_id == INCOME_M130_01
    ]
    return note


def _movement_notes(resolution: CalculationSourceResolution) -> dict[str | None, str]:
    return {
        item.source_ref: item.message for item in resolution.diagnostics if item.reason == "source_domain_not_ready"
    }


def _asks_for_the_criterion(fact: CalculationNoteFact | None) -> bool:
    return (
        fact is not None
        and fact.sentence is CalculationNoteSentence.PROFILE_FACT_UNRECORDED_FOR_EJERCICIO
        and dict(fact.values)["field"] == CRITERION
    )


@pytest.mark.parametrize("currency", ["EUR", "GBP"])
@pytest.mark.parametrize("facts", _EVERY_STATEMENT)
def test_a_settled_invoice_supplies_the_base_the_movement_does_not_state(
    operation: PinnedAuthorityOperation, facts: tuple[UserProfileFact, ...], currency: str
) -> None:
    row, invoices = _collected(str(BANKED), currency=currency, authority=operation)
    assert row.taxable_base is None

    resolution = _first_quarter(operation, facts, row, invoices)

    assert resolution.binding_values[INCOME_M130_01] == BASE
    assert INCOME_M130_01 not in unresolved_bindings(resolution)
    assert "ungrounded_income_substrate" not in {item.reason for item in resolution.diagnostics}


def test_an_invoice_whose_figures_contradict_its_category_leaves_the_banked_cash_in_the_box(
    operation: PinnedAuthorityOperation,
) -> None:
    row, (sound,) = _collected(str(BANKED), authority=operation)
    contradicting = sound.model_copy(update={"iva_category": IvaCategory("domestic_exempt")})

    resolution = _first_quarter(operation, (), row, (contradicting,))

    assert resolution.binding_values[INCOME_M130_01] == BANKED
    assert INCOME_M130_01 not in unresolved_bindings(resolution)
    (note,) = [item for item in resolution.diagnostics if item.reason == "unusable_sales_invoice_evidence"]
    assert "ungrounded_sales_invoice_decomposition" in note.message
    assert row.transaction_id in note.message


@pytest.mark.parametrize(
    ("eur", "currency", "numbers"),
    [
        pytest.param("2130.00", "GBP", ("F-1", "F-2"), id="one-foreign-transfer-for-two-invoices"),
        pytest.param("2130.00", "EUR", ("F-1", "F-2"), id="one-transfer-for-two-invoices"),
        pytest.param("1071.74", "EUR", ("F-1",), id="same-currency"),
    ],
)
@pytest.mark.parametrize("facts", _EVERY_STATEMENT)
def test_a_receipt_above_its_invoice_holds_the_box_and_is_named(
    operation: PinnedAuthorityOperation,
    facts: tuple[UserProfileFact, ...],
    eur: str,
    currency: str,
    numbers: tuple[str, ...],
) -> None:
    row, invoices = _collected(eur, currency=currency, numbers=numbers, authority=operation)

    resolution = _first_quarter(operation, facts, row, invoices)

    note = _box_note(resolution)
    assert note.casilla_id == "01"
    assert note.fact is not None
    assert note.fact.sentence is CalculationNoteSentence.LEDGER_ROWS_UNPLACED
    assert note.fact.row_refs == (row.transaction_id,)
    assert dict(note.fact.values)["count"] == "1"
    assert CRITERION not in note.message
    assert _movement_notes(resolution) == {
        f"transaction:{row.transaction_id}": tr("aggregation.renta_income_ledger.unplaced.overpaid_invoice")
    }


@pytest.mark.parametrize("facts", _EVERY_STATEMENT)
def test_a_foreign_receipt_above_its_invoice_places_the_base_and_states_the_exchange_difference(
    operation: PinnedAuthorityOperation, facts: tuple[UserProfileFact, ...]
) -> None:
    row, invoices = _collected("1071.74", currency="GBP", authority=operation)

    resolution = _first_quarter(operation, facts, row, invoices)

    assert resolution.binding_values[INCOME_M130_01] == BASE
    assert INCOME_M130_01 not in unresolved_bindings(resolution)
    assert _movement_notes(resolution) == {}
    assert left_out_movements(resolution) == []
    (difference,) = [
        dict(item.fact.values)
        for item in resolution.diagnostics
        if item.fact is not None and item.fact.sentence is CalculationNoteSentence.COLLECTION_EXCHANGE_DIFFERENCE
    ]
    assert difference == {"amount": "11.74", "invoice": "F-1"}


def test_a_receipt_above_its_invoice_banked_after_the_quarter_still_waits_on_the_criterion(
    operation: PinnedAuthorityOperation,
) -> None:
    """Accrual places the invoice in the first quarter and cash in the second, whatever the excess is."""
    row, invoices = _collected("1071.74", on=date(LATER, 4, 10), authority=operation)

    assert _asks_for_the_criterion(
        _box_note(_first_quarter(operation, conflicting_criterion_facts(LATER), row, invoices)).fact
    )


def test_an_uncollected_invoice_beside_an_overpaid_one_still_asks_for_the_criterion(
    operation: PinnedAuthorityOperation,
) -> None:
    row, invoices = _collected("1071.74", authority=operation)
    uncollected = issued(_ACCRUED, number="F-9", authority=operation)

    resolution = _first_quarter(operation, conflicting_criterion_facts(LATER), row, (*invoices, uncollected))

    note = _box_note(resolution)
    assert _asks_for_the_criterion(note.fact)
    assert note.message.startswith("1 item(s)")
    assert "F-9" in note.message
    assert set(_movement_notes(resolution)) == {f"transaction:{row.transaction_id}"}


def test_a_receipt_with_no_invoice_under_accrual_is_left_out_and_named(operation: PinnedAuthorityOperation) -> None:
    row = _receipt("1060.00").model_copy(update={"taxable_base": Decimal("1000.00")})

    resolution = _first_quarter(operation, declared((LATER, DEVENGO)), row, ())

    assert resolution.binding_values[INCOME_M130_01] == Decimal("0")
    assert left_out_movements(resolution) == [(row.transaction_id, "accrual_unknown")]
    assert _movement_notes(resolution) == {}
    assert "unresolved_binding" not in reasons(resolution)
