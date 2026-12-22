"""Category-readiness checks for ledger modelo preflight."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..preflight import LedgerPreflightIssueReason, preflight_transaction_catalogue
from .held_transaction_catalogue import HeldTransactionCatalogue
from .preflight_test_support import BUCKET_ID, Q2_2026, preflight_transaction, raw_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_preflight_does_not_flag_missing_category_on_income_transaction(
    operation: PinnedAuthorityOperation,
) -> None:
    """Income direction does not require the deductible-expense category key."""
    income = preflight_transaction(
        "row-income",
        direction=TransactionDirection.INCOMING,
        amount=Decimal("1500.00"),
        category_id=None,
        taxable_base=Decimal("1239.67"),
        iva_rate=Decimal("0.21"),
        iva_amount=Decimal("260.33"),
    )

    report = preflight_transaction_catalogue(
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((), authority=operation)),
        cash_accounting_enrolled=False,
        bucket_id=BUCKET_ID,
        period=Q2_2026,
        transactions=TransactionCatalogue.from_transactions((income,), authority=operation),
        operation=operation,
    )

    assert report.checked_transaction_count == 1
    assert LedgerPreflightIssueReason.MISSING_CATEGORY not in {issue.reason for issue in report.issues}
    assert report.ready is True


def test_preflight_still_flags_missing_category_on_expense_transaction(
    operation: PinnedAuthorityOperation,
) -> None:
    """Expense direction still requires the deductible-expense category key."""
    expense = preflight_transaction(
        "row-expense",
        direction=TransactionDirection.OUTGOING,
        amount=Decimal("121.00"),
        category_id=None,
    )

    report = preflight_transaction_catalogue(
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((), authority=operation)),
        cash_accounting_enrolled=False,
        bucket_id=BUCKET_ID,
        period=Q2_2026,
        transactions=TransactionCatalogue.from_transactions((expense,), authority=operation),
        operation=operation,
    )

    assert LedgerPreflightIssueReason.MISSING_CATEGORY in {issue.reason for issue in report.issues}


def test_preflight_does_not_flag_missing_category_on_rental_expense_linked_to_a_property_with_a_concept(
    operation: PinnedAuthorityOperation,
) -> None:
    """A rental expense is routed by its property and concept, so it takes no deductible-expense category."""
    rental_expense = preflight_transaction(
        "row-rental-expense",
        direction=TransactionDirection.OUTGOING,
        amount=Decimal("135.00"),
        category_id=None,
        taxable_base=None,
        iva_rate=None,
        iva_amount=None,
        irpf_category="capital_inmobiliario",
        inmueble_ref="0",
        gasto_capital_inmobiliario="comunidad",
    )

    report = preflight_transaction_catalogue(
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((), authority=operation)),
        cash_accounting_enrolled=False,
        bucket_id=BUCKET_ID,
        period=Q2_2026,
        transactions=TransactionCatalogue.from_transactions((rental_expense,), authority=operation),
        operation=operation,
    )

    assert LedgerPreflightIssueReason.MISSING_CATEGORY not in {issue.reason for issue in report.issues}


def test_preflight_flags_missing_category_on_an_expense_linked_to_a_property_without_a_concept(
    operation: PinnedAuthorityOperation,
) -> None:
    """A property link without the expense concept routes nowhere, so the category is still required."""
    unrouted = preflight_transaction(
        "row-unrouted",
        direction=TransactionDirection.OUTGOING,
        category_id=None,
        inmueble_ref="0",
    )

    report = preflight_transaction_catalogue(
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((), authority=operation)),
        cash_accounting_enrolled=False,
        bucket_id=BUCKET_ID,
        period=Q2_2026,
        transactions=TransactionCatalogue.from_transactions((unrouted,), authority=operation),
        operation=operation,
    )

    assert LedgerPreflightIssueReason.MISSING_CATEGORY in {issue.reason for issue in report.issues}


def test_preflight_flags_missing_category_on_income_refund_with_purchase_evidence(
    operation: PinnedAuthorityOperation,
) -> None:
    """Purchase-evidence income is an expense refund, so it needs a category."""
    refund = Transaction.model_validate(
        {
            "raw": raw_transaction("row-refund", amount=Decimal("45.00")),
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "business_pct": None,
            "category_id": None,
            "purchase_invoice_evidence_id": "evidence-001",
            "taxable_base": Decimal("37.19"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("7.81"),
            "usage_ratio_id": None,
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": datetime(2026, 4, 6, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )

    report = preflight_transaction_catalogue(
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((), authority=operation)),
        cash_accounting_enrolled=False,
        bucket_id=BUCKET_ID,
        period=Q2_2026,
        transactions=TransactionCatalogue.from_transactions((refund,), authority=operation),
        operation=operation,
    )

    assert LedgerPreflightIssueReason.MISSING_CATEGORY in {issue.reason for issue in report.issues}
