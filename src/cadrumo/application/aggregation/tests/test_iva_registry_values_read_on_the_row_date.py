"""A ledger row's stored IVA registry values are judged on its own devengo date.

The cash-accounting treatment, the exemption article and the art. 104.Tres
exclusion are dated vocabularies. Each is read on the date the law selects for
the row -- its operation date, else its ledger filing date -- and never on the
day the program runs, so a value the vocabulary does not list is refused with
that date in words. A row dated below the support floor is judged like any
other, by the nearest published vocabulary.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from ....core.prorrata_exclusions import Art104TresExclusion
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.iva_category_catalogue import require_iva_category
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import IvaExemptionArticle
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction
from ..iva_ledger_apportionment import _partition_by_input_classification
from ..iva_transaction import (
    _unaccepted_art_104_tres_exclusion_issue,
    _unaccepted_cash_accounting_treatment_issue,
    _unaccepted_exemption_article_issue,
)
from .ledger_transaction_support import iva_transaction

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_ENVELOPE = filing_year_envelope()
_INSIDE = date(_ENVELOPE.horizon, 6, 15)
_BELOW_FLOOR = date(_ENVELOPE.floor, 1, 1) - timedelta(days=1)


def _row(*, booked: date, operation_date: date | None) -> Transaction:
    row = iva_transaction(
        "row-date",
        direction=TransactionDirection.INCOMING,
        amount=Decimal("121.00"),
        taxable_base=Decimal("100.00"),
        iva_amount=Decimal("21.00"),
        booked_date=booked,
    )
    return row.model_copy(
        update={
            "operation_date": operation_date,
            "exemption_article": IvaExemptionArticle("art_20_uno_8"),
            "art_104_tres_exclusion": Art104TresExclusion("foreign_permanent_establishment"),
        }
    )


def _checks(row: Transaction) -> list[str]:
    """Return the sentence of each stored value the vocabularies do not accept."""
    with bundled_indexed_authority().operation() as operation:
        issues = (
            _unaccepted_cash_accounting_treatment_issue(row, operation=operation),
            _unaccepted_exemption_article_issue(
                row,
                transaction_id=row.transaction_id,
                effective_category=require_iva_category(
                    "domestic_exempt", authority=operation, effective_date=_ON_DATE
                ),
                operation=operation,
            ),
            _unaccepted_art_104_tres_exclusion_issue(row, transaction_id=row.transaction_id, operation=operation),
        )
    return [issue.detail for issue in issues if issue is not None]


def _with_an_unlisted_exclusion(row: Transaction) -> Transaction:
    return row.model_copy(update={"art_104_tres_exclusion": Art104TresExclusion("unlisted_exclusion")})


@pytest.mark.parametrize("booked", [_INSIDE, _BELOW_FLOOR])
def test_a_row_is_judged_whatever_its_year(booked: date) -> None:
    row = _row(booked=booked, operation_date=None)

    assert _checks(row) == []
    (refusal,) = _checks(_with_an_unlisted_exclusion(row))
    assert "unlisted_exclusion" in refusal
    assert booked.isoformat() in refusal


@pytest.mark.parametrize(("booked", "operation_date"), [(_BELOW_FLOOR, _INSIDE), (_INSIDE, _BELOW_FLOOR)])
def test_the_operation_date_outranks_the_bank_date(booked: date, operation_date: date) -> None:
    (refusal,) = _checks(_with_an_unlisted_exclusion(_row(booked=booked, operation_date=operation_date)))

    assert operation_date.isoformat() in refusal
    assert booked.isoformat() not in refusal


@pytest.mark.parametrize("effective_date", [_INSIDE, _BELOW_FLOOR])
def test_the_art_106_classifications_are_read_whatever_the_year(effective_date: date) -> None:
    """LIVA art. 106.Uno names three uses of an input, in every year."""
    with bundled_indexed_authority().operation() as operation:
        partitions = _partition_by_input_classification((), effective_date=effective_date, operation=operation)
    assert {str(classification): rows for classification, rows in partitions.items()} == {
        "exclusively_deductible": [],
        "exclusively_non_deductible": [],
        "common": [],
    }
