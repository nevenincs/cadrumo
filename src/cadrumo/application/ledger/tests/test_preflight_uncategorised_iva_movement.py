"""A business movement stating no IVA treatment is named once as uncategorised, not asked for its figures.

Nothing is guessed for a movement that states no IVA category and no figure:
the ledger readiness names it with one reason that says how to include or
exclude it, instead of asking for a base, tipo, cuota or euro figures it was
never given a treatment for. A movement stating a category, or any figure,
keeps the missing-fact reasons, since its stated treatment is incomplete.

Real-behaviour: the real preflight over an in-memory catalogue, at every
supported year. No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....core.i18n.render import tr
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import IvaCategory
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..preflight import (
    LedgerPreflightIssueReason,
    LedgerPreflightReport,
    preflight_transaction_catalogue,
)
from .held_transaction_catalogue import HeldTransactionCatalogue
from .preflight_test_support import BUCKET_ID, preflight_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)


def _report(year: int, row: Transaction, operation: PinnedAuthorityOperation) -> LedgerPreflightReport:
    return preflight_transaction_catalogue(
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((), authority=operation)),
        cash_accounting_enrolled=False,
        bucket_id=BUCKET_ID,
        period=Period.from_year_and_code(year, "1T"),
        transactions=TransactionCatalogue.from_transactions((row,), authority=operation),
        operation=operation,
    )


def _row(
    year: int,
    *,
    taxable_base: Decimal | None = None,
    iva_category: IvaCategory | None = None,
    currency: str = "EUR",
) -> Transaction:
    """A business expense stating no IVA figure unless one is given."""
    return preflight_transaction(
        "cloud-fee",
        booked_date=date(year, 2, 10),
        taxable_base=taxable_base,
        iva_rate=None,
        iva_amount=None,
        iva_category=iva_category,
        currency=currency,
    )


@pytest.mark.parametrize("year", _YEARS)
def test_an_uncategorised_movement_is_named_once_with_the_way_to_include_or_exclude_it(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    report = _report(year, _row(year), operation)

    assert [issue.reason for issue in report.issues] == [LedgerPreflightIssueReason.UNCATEGORISED_IVA_MOVEMENT]
    detail = report.issues[0].detail
    assert detail == tr("application.ledger.preflight_detail.uncategorised_iva_movement")
    assert {"iva_category", "ledger.classify.single", "ledger.exclude"} <= {
        word.strip(".,;:()") for word in detail.split()
    }


@pytest.mark.parametrize("year", _YEARS)
def test_a_converted_foreign_movement_without_a_treatment_is_not_asked_for_euro_figures(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    row = _row(year, currency="USD").model_copy(update={"value_in_eur": Decimal("60.50"), "fx_rate": Decimal("0.5")})

    report = _report(year, row, operation)

    assert [issue.reason for issue in report.issues] == [LedgerPreflightIssueReason.UNCATEGORISED_IVA_MOVEMENT]


@pytest.mark.parametrize("year", _YEARS)
def test_a_categorised_movement_missing_its_figures_keeps_the_missing_fact_reasons(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    report = _report(year, _row(year, iva_category=IvaCategory("domestic_general")), operation)

    reasons = {issue.reason for issue in report.issues}
    assert LedgerPreflightIssueReason.UNCATEGORISED_IVA_MOVEMENT not in reasons
    assert LedgerPreflightIssueReason.MISSING_TAXABLE_BASE in reasons


@pytest.mark.parametrize("year", _YEARS)
def test_a_movement_stating_a_figure_is_read_by_what_it_states(year: int, operation: PinnedAuthorityOperation) -> None:
    report = _report(year, _row(year, taxable_base=Decimal("100.00")), operation)

    reasons = {issue.reason for issue in report.issues}
    assert LedgerPreflightIssueReason.UNCATEGORISED_IVA_MOVEMENT not in reasons
    assert LedgerPreflightIssueReason.MISSING_IVA_AMOUNT in reasons
