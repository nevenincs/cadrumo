"""Every ledger preflight issue is served in the person's language, with no field names or flags.

The reason stays a stable token for surfaces to key on; the detail is the
sentence a person reads, so it names what is missing and what puts it right in
words, never ``taxable_base`` or ``--iva-amount-eur``.
"""

from __future__ import annotations

import re
from decimal import Decimal

import pytest

from ....core.config import override_settings
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import clear_output_language_cache, tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.enums import BusinessClassification
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..preflight import (
    LedgerPreflightIssueReason,
    LedgerPreflightReport,
    preflight_transaction_catalogue,
)
from .held_transaction_catalogue import HeldTransactionCatalogue
from .preflight_test_support import BUCKET_ID, EVENT_2026, Q2_2026, preflight_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: A field name, a flag or a CLI verb: none of them belongs in words a person reads.
_DEVELOPER_TEXT = re.compile(r"[a-z]+_[a-z_]+|--[a-z]|\baeat (?:app|config)\b")


def _preflight(
    language: OutputLanguage, operation: PinnedAuthorityOperation, *rows, period=Q2_2026
) -> LedgerPreflightReport:
    with override_settings(cadrumo_output_language=language.value):
        clear_output_language_cache()
        try:
            return preflight_transaction_catalogue(
                invoices=(),
                movement_reader=HeldTransactionCatalogue(
                    TransactionCatalogue.from_transactions((), authority=operation)
                ),
                cash_accounting_enrolled=False,
                bucket_id=BUCKET_ID,
                period=period,
                transactions=TransactionCatalogue.from_transactions(rows, authority=operation),
                operation=operation,
            )
        finally:
            clear_output_language_cache()


def _deduction_stated(row: Transaction) -> Transaction:
    """The row as an expense whose deduction kind is stated, so only the fact a test removes is named."""
    stated = preflight_transaction("stated", deduction_stated=True)
    return row.model_copy(
        update={
            "deduction_fact_kind": stated.deduction_fact_kind,
            "deduction_provenance": stated.deduction_provenance,
        }
    )


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_movement_issues_are_served_words_in_the_persons_language(
    language: OutputLanguage, operation: PinnedAuthorityOperation
) -> None:
    rows = (
        preflight_transaction("no-base", taxable_base=None),
        preflight_transaction("no-cuota", iva_amount=None),
        preflight_transaction("no-rate", iva_rate=None),
        preflight_transaction("no-category", category_id=None),
        preflight_transaction("unclassified", business_classification=BusinessClassification.PROCESSED_UNCLASSIFIED),
        preflight_transaction(
            "mixed", business_classification=BusinessClassification.MIXED, business_pct=Decimal("0.5")
        ),
    )

    report = _preflight(language, operation, *(_deduction_stated(row) for row in rows))

    reasons = {issue.reason for issue in report.issues}
    assert {
        LedgerPreflightIssueReason.MISSING_TAXABLE_BASE,
        LedgerPreflightIssueReason.MISSING_IVA_AMOUNT,
        LedgerPreflightIssueReason.MISSING_IVA_RATE,
        LedgerPreflightIssueReason.MISSING_CATEGORY,
        LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION,
        LedgerPreflightIssueReason.MISSING_PROPORTIONALITY_REFERENCE,
    } <= reasons
    for issue in report.issues:
        expected = tr(f"application.ledger.preflight_detail.{issue.reason.value}", locale=language.value)
        assert issue.detail == expected, issue.reason
        assert not _DEVELOPER_TEXT.search(issue.detail), (issue.reason, issue.detail)


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_a_period_without_dates_is_refused_in_words(
    language: OutputLanguage, operation: PinnedAuthorityOperation
) -> None:
    report = _preflight(language, operation, period=EVENT_2026)

    assert [issue.reason for issue in report.issues] == [LedgerPreflightIssueReason.UNSUPPORTED_PERIOD]
    assert report.issues[0].detail == tr(
        "application.ledger.preflight_detail.unsupported_period", locale=language.value
    )
    assert not _DEVELOPER_TEXT.search(report.issues[0].detail)


def test_the_spanish_words_differ_from_the_english_ones(operation: PinnedAuthorityOperation) -> None:
    row = preflight_transaction("no-base", taxable_base=None)

    spanish = _preflight(OutputLanguage.ES, operation, row).issues[0].detail
    english = _preflight(OutputLanguage.EN, operation, row).issues[0].detail

    assert spanish != english
    assert "base imponible" in spanish
