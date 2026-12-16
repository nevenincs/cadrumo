"""Shared support for saturating LLM classification tests."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.outbound.llm.tests.subprocess_classifier_support import SubprocessLLMClassifier
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.categories.spending_category import SpendingCategory
from cadrumo.domain.iva.schema import IvaCategory
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.llm import prompt_spec_with_saturation_fields
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

NOW = datetime(2026, 5, 4, 9, 30, tzinfo=UTC)
BUCKET = "17171717-1717-4717-8717-171717171717"
_DEFAULT_IVA_CATEGORY = IvaCategory("domestic_general")
_DEFAULT_SPENDING_CATEGORY = SpendingCategory.from_registry("arrendamiento_local")


def saturating_subprocess_classifier(
    *,
    classification: BusinessClassification = BusinessClassification.BUSINESS,
    iva_category: IvaCategory | None = _DEFAULT_IVA_CATEGORY,
    business_pct: Decimal | None = None,
    model: str = "test-model",
    operation: PinnedAuthorityOperation,
) -> SubprocessLLMClassifier:
    payload = {
        "classification": classification.value,
        "confidence": "0.9",
        "reason": "grounded saturation fixture",
    }
    if iva_category is not None:
        payload["iva_category"] = iva_category.value
    if business_pct is not None:
        payload["business_pct"] = format(business_pct, "f")
    response_json = json.dumps(payload, sort_keys=True)
    script = f"""
import sys

sys.stdin.read()
print({response_json!r})
"""
    return SubprocessLLMClassifier(
        name="claude",
        command=(sys.executable, "-c", script),
        model=model,
        spec=prompt_spec_with_saturation_fields(year=2025, operation=operation),
    )


@pytest.fixture
def repositories(tmp_path: Path) -> Iterator[tuple[TransactionCatalogueRepository, BucketEventHistoryRepository]]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET) as profile:
        objects = profile.repository
        yield (
            TransactionCatalogueRepository(bucket_id=BUCKET, objects=objects),
            BucketEventHistoryRepository(objects=objects),
        )


def seed_unclassified(
    repository: TransactionCatalogueRepository,
    *,
    amount: Decimal = Decimal("121.00"),
    operation: PinnedAuthorityOperation,
) -> str:
    """Persist one ACTIVE, NOT_YET_PROCESSED transaction and return its id."""
    raw = RawTransaction(
        provider_transaction_id="row-saturate-1",
        booked_date=date(2025, 5, 1),
        value_date=date(2026, 5, 1),
        amount=amount,
        currency="EUR",
        counterparty="Restaurante Sol",
        description="client lunch",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="a" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=NOW,
            provider_name="csv",
        ),
        raw_fields={"Concepto": "client lunch"},
    )
    tx = Transaction.model_validate(
        {"raw": raw, "direction": TransactionDirection.OUTGOING, "group_label": None, "source_jurisdiction": "ES"},
    )
    repository.save(TransactionCatalogue.from_transactions([tx], authority=operation), operation=operation)
    return tx.transaction_id


def seed_business(
    repository: TransactionCatalogueRepository,
    *,
    amount: Decimal = Decimal("121.00"),
    category: SpendingCategory = _DEFAULT_SPENDING_CATEGORY,
    operation: PinnedAuthorityOperation,
) -> str:
    """Persist one ACTIVE BUSINESS transaction with no IVA substrate and return its id."""
    raw = RawTransaction(
        provider_transaction_id="row-derive-1",
        booked_date=date(2025, 5, 1),
        value_date=date(2026, 5, 1),
        amount=amount,
        currency="EUR",
        counterparty="Arrendador SL",
        description="office rent",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="b" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=NOW,
            provider_name="csv",
        ),
        raw_fields={"Concepto": "office rent"},
    )
    tx = Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "category_id": category.value,
        },
    )
    repository.save(TransactionCatalogue.from_transactions([tx], authority=operation), operation=operation)
    return tx.transaction_id
