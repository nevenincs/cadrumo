"""Shared support for ledger preflight tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from ....core.aggregation import BindingSourceKind
from ....core.period import Period
from ....domain.categories.spending_category import SpendingCategory
from ....domain.iva.schema import EUMemberState, IvaCategory
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

BUCKET_ID = "22222222-2222-4222-8222-222222222222"

#: Stands for "the expense holds its purchase invoice": money out is given one unless a test says otherwise.
HELD_INVOICE: str = "held-invoice"


def _period(year: int, code: str) -> Period:
    return Period.from_year_and_code(year, code)


Q2_2026 = _period(2026, "2T")
EVENT_2026 = _period(2026, "EVENT-1")


def raw_transaction(
    provider_id: str,
    *,
    booked_date: date = date(2026, 4, 5),
    amount: Decimal = Decimal("121.00"),
    currency: str = "EUR",
) -> RawTransaction:
    return RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=booked_date,
        value_date=booked_date,
        amount=amount,
        currency=currency,
        counterparty="Cliente o proveedor",
        description=f"ledger row {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(2026, 4, 6, 12, 0, tzinfo=UTC),
            provider_name="manual-ledger",
        ),
        raw_fields={"source_kind": BindingSourceKind.LEDGER_TRANSACTION.value},
    )


def preflight_transaction(
    provider_id: str,
    *,
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    amount: Decimal = Decimal("121.00"),
    business_classification: BusinessClassification = BusinessClassification.BUSINESS,
    business_pct: Decimal | None = None,
    category_id: str | None = SpendingCategory.from_registry("material_oficina").value,
    taxable_base: Decimal | None = Decimal("100.00"),
    iva_rate: Decimal | None = Decimal("0.21"),
    iva_amount: Decimal | None = Decimal("21.00"),
    iva_category: IvaCategory | None = None,
    counterparty_country: str | None = None,
    counterparty_identification_state: EUMemberState | None = None,
    irpf_category: str | None = None,
    usage_ratio_id: str | None = None,
    inmueble_ref: str | None = None,
    gasto_capital_inmobiliario: str | None = None,
    booked_date: date = date(2026, 4, 5),
    currency: str = "EUR",
    lifecycle_state: TransactionLifecycleState = TransactionLifecycleState.ACTIVE,
    purchase_invoice_evidence_id: str | None = HELD_INVOICE,
    deduction_stated: bool = False,
) -> Transaction:
    """One ledger row; money out holds its purchase invoice unless ``purchase_invoice_evidence_id`` is ``None``.

    Without it the aggregation withholds an expense's deductible cuota and readiness
    names the missing invoice, so a row meant to be complete carries one. A taxable
    expense also needs its deduction kind, with the provenance its invoice mints:
    ``deduction_stated`` gives it the ordinary current one.
    """
    evidence = (
        None
        if purchase_invoice_evidence_id is None or direction is not TransactionDirection.OUTGOING
        else f"{purchase_invoice_evidence_id}-{provider_id}"
    )
    deduction: dict[str, object] = {}
    if deduction_stated and evidence is not None:
        deduction = {
            "deduction_fact_kind": "domestic_current",
            "deduction_provenance": {
                "authority": "invoice_evidence",
                "source_locator": evidence,
                "evidence_digest": "d" * 64,
            },
        }
    return Transaction.model_validate(
        {
            **deduction,
            "raw": raw_transaction(provider_id, booked_date=booked_date, amount=amount, currency=currency),
            "direction": direction,
            "group_label": None,
            "business_classification": business_classification,
            "source_jurisdiction": "ES",
            "business_pct": business_pct,
            "category_id": category_id,
            "taxable_base": taxable_base,
            "iva_rate": iva_rate,
            "iva_amount": iva_amount,
            "iva_category": iva_category,
            "counterparty_country": counterparty_country,
            "counterparty_identification_state": counterparty_identification_state,
            "irpf_category": irpf_category,
            "usage_ratio_id": usage_ratio_id,
            "inmueble_ref": inmueble_ref,
            "gasto_capital_inmobiliario": gasto_capital_inmobiliario,
            "lifecycle_state": lifecycle_state,
            "purchase_invoice_evidence_id": evidence,
            "classified_at": datetime(2026, 4, 6, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )
