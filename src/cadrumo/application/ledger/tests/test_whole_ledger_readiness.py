"""The whole ledger's count of movements to fix is the readiness check's, over every year held."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, cast

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import BusinessClassification, TransactionLifecycleState
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.usage_ratios.model import UsageRatioProfile
from ..action_ports import LedgerActionPorts
from ..whole_ledger_readiness import ledger_movements_to_fix
from .action_port_fakes import EmptyInvoiceRepository, empty_usage_ratio_profile
from .in_memory_transaction_repository import InMemoryTransactionRepository
from .preflight_test_support import BUCKET_ID, preflight_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon


def _ports(operation: PinnedAuthorityOperation, catalogue: TransactionCatalogue) -> LedgerActionPorts:
    repository = InMemoryTransactionRepository(bucket_id=BUCKET_ID, catalogue=catalogue)
    return LedgerActionPorts(
        operation=operation,
        transaction_repository=repository,
        state_tally_reader=repository,
        month_totals_reader=repository,
        bucket_event_repository=cast(Any, None),
        invoice_repository=EmptyInvoiceRepository(bucket_id=BUCKET_ID),
        attachment_store=cast(Any, None),
        usage_ratio_profile=UsageRatioProfile(),
        usage_ratio_profile_loader=empty_usage_ratio_profile,
        work_unit_repository=cast(Any, None),
        calculation_repository=cast(Any, None),
        purchase_invoice_evidence_records=(),
    )


def _count(operation: PinnedAuthorityOperation, *transactions: Transaction) -> int:
    catalogue = TransactionCatalogue.from_transactions(transactions, authority=operation)
    ports = _ports(operation, catalogue)
    return ledger_movements_to_fix(
        bucket_id=BUCKET_ID, ports=ports, invoices=ports.invoice_repository.load(operation=operation)
    )


def test_movements_to_fix_are_counted_in_every_year_the_ledger_holds(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """An expense without its category is to fix in whichever year it falls; each counts once."""
    count = _count(
        authority_operation,
        preflight_transaction("this-year", category_id=None, booked_date=date(_YEAR, 4, 5)),
        preflight_transaction("last-year", category_id=None, booked_date=date(_YEAR - 1, 10, 3)),
        preflight_transaction(
            "no-facts", category_id=None, taxable_base=None, iva_amount=None, booked_date=date(_YEAR, 5, 9)
        ),
        preflight_transaction("complete", booked_date=date(_YEAR, 6, 1), deduction_stated=True),
    )

    assert count == 3


def test_a_movement_still_to_classify_or_no_longer_active_is_not_counted_as_to_fix(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The ledger counts a missing classification apart, and only active movements are checked."""
    count = _count(
        authority_operation,
        preflight_transaction(
            "unclassified",
            business_classification=BusinessClassification.NOT_YET_PROCESSED,
            category_id=None,
            taxable_base=None,
            iva_rate=None,
            iva_amount=None,
            booked_date=date(_YEAR, 4, 5),
        ),
        preflight_transaction(
            "archived",
            category_id=None,
            booked_date=date(_YEAR, 4, 6),
            lifecycle_state=TransactionLifecycleState.ARCHIVED,
        ),
        preflight_transaction(
            "complete", booked_date=date(_YEAR, 6, 1), amount=Decimal("121.00"), deduction_stated=True
        ),
    )

    assert count == 0


def test_an_empty_ledger_has_nothing_to_fix(authority_operation: PinnedAuthorityOperation) -> None:
    assert _count(authority_operation) == 0
