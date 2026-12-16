"""A stored row whose fields name registry vocabulary decodes under the operation its reader passes.

The repository takes the pinned operation on every read, so there is no load
outside one: the row persisted in one operation reads back in another. The
case lives above the profile test package, which scopes every test to a lease.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..profile.transactions import TransactionCatalogueRepository
from ..storage.tests.secure_sql import isolated_runtime_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "44444444-4444-4444-8444-444444444444"


def _transaction() -> Transaction:
    raw = RawTransaction(
        provider_transaction_id="scope-row-1",
        booked_date=date(2024, 4, 10),
        value_date=date(2024, 4, 10),
        amount=Decimal("50.00"),
        currency="EUR",
        counterparty="Supplier SL",
        description="Office supplies",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(2024, 4, 14, 9, 30, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": "Office supplies"},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.INCOMING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
            # A registry-vocabulary field: its decode resolves through the
            # governed income-concept catalogue, so it needs a scope.
            "concepto_ingreso": "subvencion_corriente",
        }
    )


def _persist_one_row(bucket_id: str) -> None:
    with bundled_indexed_authority().operation() as operation:
        catalogue = TransactionCatalogue.from_transactions([_transaction()], authority=operation)
        TransactionCatalogueRepository(bucket_id=bucket_id).save(catalogue, operation=operation)


def test_the_same_row_loads_inside_an_operation(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _persist_one_row(profile.bucket_id)

        with bundled_indexed_authority().operation() as operation:
            loaded = every_transaction(TransactionCatalogueRepository(bucket_id=profile.bucket_id), operation=operation)

    assert [transaction.raw.description for transaction in loaded.transactions.values()] == ["Office supplies"]
