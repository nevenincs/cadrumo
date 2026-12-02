"""Preflight anomaly channel + converted-foreign-row currency fix."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.i18n.render import tr
from ....core.period import Period
from ....domain.iva.schema import IvaCategory
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..preflight import (
    LedgerPreflightIssue,
    issues_for_transaction,
)
from ..preflight import (
    LedgerPreflightIssueReason as R,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_NOW = datetime(2026, 6, 3, 12, 0, tzinfo=UTC)
_DEFAULT_IVA_CATEGORY = IvaCategory("domestic_general")
_PERIOD = Period.from_year_and_code(2026, "1T")


def _tx(
    *,
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    currency: str = "EUR",
    iva_category: IvaCategory | None = _DEFAULT_IVA_CATEGORY,
    taxable_base: Decimal | None = Decimal("100.00"),
    iva_amount: Decimal | None = Decimal("21.00"),
    iva_rate: Decimal | None = Decimal("0.21"),
    value_in_eur: Decimal | None = None,
    fx_rate: Decimal | None = None,
) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id="row-x",
        booked_date=date(2026, 1, 15),
        value_date=date(2026, 1, 15),
        amount=Decimal("121.00"),
        currency=currency,
        counterparty="Proveedor",
        description="row",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="d" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=_NOW,
            provider_name="csv",
        ),
        raw_fields={"k": "v"},
    )
    payload: dict[str, object] = {
        "raw": raw,
        "direction": direction,
        "business_classification": BusinessClassification.BUSINESS,
        "source_jurisdiction": "ES",
        "group_label": None,
        "category_id": "material_oficina",
        "taxable_base": taxable_base,
        "iva_rate": iva_rate,
        "iva_amount": iva_amount,
        "iva_category": iva_category,
        "fx_rate": fx_rate,
        "value_in_eur": value_in_eur,
        "lifecycle_state": TransactionLifecycleState.ACTIVE,
        "classified_at": _NOW,
        "classified_by": "manual",
    }
    return Transaction.model_validate(payload)


def _served(sentence: str) -> str:
    """The catalogue sentence preflight serves for one issue, in the active language."""
    return tr(f"application.ledger.preflight_detail.{sentence}")


def _assert_single_issue(
    label: str,
    issues: tuple[LedgerPreflightIssue, ...],
    expected_reason: R,
    *,
    present_detail: tuple[str, ...] = (),
    absent_detail: tuple[str, ...] = (),
) -> None:
    assert [i.reason for i in issues] == [expected_reason], label
    detail = issues[0].detail
    for token in present_detail:
        assert token in detail, label
    for token in absent_detail:
        assert token not in detail, label


def test_preflight_surfaces_non_declarable_iva_anomalies() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        cases: tuple[tuple[str, Transaction, R, tuple[str, ...], tuple[str, ...]], ...] = (
            (
                "outgoing-recargo",
                _tx(iva_category=IvaCategory("recargo_equivalencia"), iva_amount=None, iva_rate=None),
                R.ANOMALY_NON_DECLARABLE_RECARGO_EQUIVALENCIA,
                (_served("anomaly_non_declarable_recargo_equivalencia_purchase"),),
                ("recargo_equivalencia", "M303"),
            ),
            (
                "incoming-recargo",
                _tx(
                    direction=TransactionDirection.INCOMING,
                    iva_category=IvaCategory("recargo_equivalencia"),
                    iva_amount=None,
                    iva_rate=None,
                ),
                R.ANOMALY_NON_DECLARABLE_RECARGO_EQUIVALENCIA,
                (_served("anomaly_non_declarable_recargo_equivalencia_sale"),),
                ("recargo_amount", "recargo_equivalencia"),
            ),
            (
                "unknown",
                _tx(iva_category=IvaCategory("unknown"), iva_amount=None, iva_rate=None, taxable_base=None),
                R.ANOMALY_NON_DECLARABLE_IVA_CATEGORY,
                (_served("anomaly_non_declarable_iva_category_unknown"),),
                ("iva_category",),
            ),
            (
                "erroneous-invoice",
                _tx(iva_category=IvaCategory("erroneous_invoice"), iva_amount=None, iva_rate=None, taxable_base=None),
                R.ANOMALY_NON_DECLARABLE_IVA_CATEGORY,
                (_served("anomaly_non_declarable_iva_category_erroneous_invoice"),),
                ("iva_category", "erroneous_invoice"),
            ),
        )

        for label, transaction, expected_reason, present_detail, absent_detail in cases:
            _assert_single_issue(
                label,
                issues_for_transaction(
                    transaction, period=_PERIOD, operation=_authority_operation_for_test, linked_invoices={}
                ),
                expected_reason,
                present_detail=present_detail,
                absent_detail=absent_detail,
            )


def test_foreign_currency_preflight_separates_converted_and_unconverted_rows() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        cases: tuple[tuple[str, Transaction, R, tuple[str, ...]], ...] = (
            (
                "converted",
                _tx(currency="GBP", value_in_eur=Decimal("142.35"), fx_rate=Decimal("1.176")),
                R.MISSING_EUR_TAX_SUBSTRATE,
                (_served("missing_eur_tax_substrate"),),
            ),
            (
                "unconverted",
                _tx(currency="GBP", value_in_eur=None, fx_rate=None),
                R.UNSUPPORTED_CURRENCY,
                (_served("unsupported_currency").replace("%{currency}", "GBP"),),
            ),
        )

        for label, transaction, expected_reason, present_detail in cases:
            _assert_single_issue(
                label,
                issues_for_transaction(
                    transaction, period=_PERIOD, operation=_authority_operation_for_test, linked_invoices={}
                ),
                expected_reason,
                present_detail=present_detail,
                absent_detail=("value_in_eur", "taxable_base", "--"),
            )
