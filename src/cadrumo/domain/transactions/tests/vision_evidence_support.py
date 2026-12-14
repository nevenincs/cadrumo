"""Domain-owned transaction fixture for vision-evidence tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from ...calculations.registry.authority import bundled_indexed_authority
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..enums import TransactionDirection
from ..models import Transaction, load_transaction
from ..raw_transaction import RawProvenance, RawTransaction, SourceFormat

_YEAR = filing_year_envelope().horizon


def vision_transaction(
    evidence_id: str,
    *,
    authority: GovernedFactSource | None = None,
) -> Transaction:
    """Build a transaction that addresses one purchase-invoice evidence item."""
    raw = RawTransaction(
        provider_transaction_id="row-vision",
        booked_date=date(_YEAR, 5, 1),
        value_date=date(_YEAR, 5, 1),
        amount=Decimal("121.00"),
        currency="EUR",
        counterparty="Acme SL",
        description="office supplies",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="a" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(_YEAR, 5, 1, 12, 0, tzinfo=UTC),
            provider_name="manual",
        ),
        raw_fields={"Concepto": "office supplies"},
    )
    payload: dict[str, object] = {
        "raw": raw,
        "direction": TransactionDirection.OUTGOING,
        "group_label": None,
        "source_jurisdiction": "ES",
        "purchase_invoice_evidence_id": evidence_id,
    }
    if authority is not None:
        return load_transaction(payload, authority=authority)
    with bundled_indexed_authority().operation() as active:
        return load_transaction(payload, authority=active)


__all__ = ["vision_transaction"]
