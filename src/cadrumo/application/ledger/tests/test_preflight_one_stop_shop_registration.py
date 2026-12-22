"""Readiness names a not-subject sale whose box turns on a one-stop-shop registration nobody stated.

Calculation holds a ledger-only ``operacion_no_sujeta`` sale out of Modelo 303
boxes 120 and 123 unless the profile states the taxpayer is registered in no
one-stop-shop scheme (LIVA arts. 163 noniesdecies, 163 duovicies and 163
septvicies). Readiness reports the same row, so the ledger never calls a period
ready that calculation then holds.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import IvaCategory
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import TransactionCatalogue
from ...aggregation.iva_one_stop_shop_gate import OneStopShopUnregisteredOn
from ..preflight import LedgerPreflightIssueReason, preflight_transaction_catalogue
from .held_transaction_catalogue import HeldTransactionCatalogue
from .preflight_test_support import BUCKET_ID, preflight_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = max(filing_year_envelope().years)


def _reasons(
    operation: PinnedAuthorityOperation, unregistered_on: OneStopShopUnregisteredOn | None
) -> list[LedgerPreflightIssueReason]:
    sale = preflight_transaction(
        "sale-1",
        direction=TransactionDirection.INCOMING,
        amount=Decimal("800.00"),
        category_id=None,
        taxable_base=Decimal("800.00"),
        iva_rate=Decimal("0"),
        iva_amount=Decimal("0"),
        iva_category=IvaCategory("operacion_no_sujeta"),
        counterparty_country="GB",
        booked_date=date(_YEAR, 8, 14),
    )
    report = preflight_transaction_catalogue(
        bucket_id=BUCKET_ID,
        period=Period.from_year_and_code(_YEAR, "3T"),
        transactions=TransactionCatalogue.from_transactions((sale,), authority=operation),
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((), authority=operation)),
        cash_accounting_enrolled=False,
        one_stop_shop_unregistered_on=unregistered_on,
        operation=operation,
    )
    return [issue.reason for issue in report.issues]


def test_an_unstated_registration_holds_the_sale(operation: PinnedAuthorityOperation) -> None:
    assert LedgerPreflightIssueReason.ONE_STOP_SHOP_REGISTRATION_UNSTATED in _reasons(operation, None)


def test_a_stated_absence_of_any_scheme_clears_it(operation: PinnedAuthorityOperation) -> None:
    assert LedgerPreflightIssueReason.ONE_STOP_SHOP_REGISTRATION_UNSTATED not in _reasons(operation, lambda _on: True)
