"""Shared support for evidence-driven LLM split application tests."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.outbound.llm.tests.subprocess_classifier_support import SubprocessLLMClassifier
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.core.iva_deduction_fact import IvaDeductionFactKind
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.categories.spending_category import SpendingCategory
from cadrumo.domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.schema import IvaCategory
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.llm import LLMSplitChild, LLMSplitResponse, prompt_spec_with_saturation_fields
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

from .....domain.iva.schema import InvoiceKind

NOW = datetime(2026, 5, 4, 9, 30, tzinfo=UTC)
BUCKET = "c8bef9e4-b162-4bea-b33d-332c607f0ed1"  # was 'bucket-split'


def split_subprocess_proposer(
    *, response: LLMSplitResponse, model: str = "test-model", operation: PinnedAuthorityOperation
) -> SubprocessLLMClassifier:
    response_json = response.model_dump_json()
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


def two_line_proposal() -> LLMSplitResponse:
    """A 60/40 two-child proposal, both domestic-general 21% business lines."""
    return LLMSplitResponse(
        children=(
            LLMSplitChild(
                proportion=Decimal("0.6"),
                category=SpendingCategory.from_registry("material_oficina"),
                iva_category=IvaCategory("domestic_general"),
                evidence_citation="material de oficina",
            ),
            LLMSplitChild(
                proportion=Decimal("0.4"),
                category=SpendingCategory.from_registry("software_suscripcion"),
                iva_category=IvaCategory("domestic_general"),
                evidence_citation="licencia software",
            ),
        ),
        reason="invoice has two distinct line items",
    )


def single_line_proposal() -> LLMSplitResponse:
    """A single-child proposal: the model's no-split warranted verdict."""
    return LLMSplitResponse(
        children=(
            LLMSplitChild(
                proportion=Decimal("1.0"),
                category=SpendingCategory.from_registry("material_oficina"),
                iva_category=IvaCategory("domestic_general"),
                evidence_citation="material de oficina",
            ),
        ),
        reason="invoice is a single line at one rate",
    )


@pytest.fixture
def repositories(
    tmp_path: Path,
) -> Iterator[tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository]]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET) as profile:
        objects = profile.repository
        yield (
            TransactionCatalogueRepository(bucket_id=BUCKET, objects=objects),
            BucketEventHistoryRepository(objects=objects),
            objects,
        )


def seed_received_invoice(
    objects: SecureObjectRepository, *, invoice_number: str = "P-2026-001", operation: PinnedAuthorityOperation
) -> str:
    """Persist one RECEIVED purchase invoice in the bucket and return its id."""
    line = InvoiceLine(
        description="Material oficina",
        quantity=Decimal("1"),
        unit_price=Decimal("100.00"),
        subtotal=Decimal("100.00"),
        iva_rate=IvaRate.from_registry("RATE_21"),
        iva_amount=Decimal("21.00"),
    )
    invoice = Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "kind": InvoiceKind.RECEIVED,
            "bucket_id": BUCKET,
            "invoice_number": invoice_number,
            "issued_at": date(2026, 5, 2),
            "counterparty_name": "Proveedor Mixto SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": Decimal("100.00"),
            "iva_total": Decimal("21.00"),
            "grand_total": Decimal("121.00"),
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
        },
    )
    InvoiceCatalogueRepository(objects=objects).save(build_invoice_catalogue((invoice,)), operation=operation)
    return invoice.invoice_id


def seed_parent(
    repository: TransactionCatalogueRepository,
    *,
    amount: Decimal = Decimal("121.00"),
    evidence_id: str | None = None,
    deduction_fact_kind: IvaDeductionFactKind | None = None,
    operation: PinnedAuthorityOperation,
) -> str:
    """Persist one ACTIVE parent transaction and return its id."""
    raw = RawTransaction(
        provider_transaction_id="row-split-parent",
        booked_date=date(2025, 5, 1),
        value_date=date(2026, 5, 1),
        amount=amount,
        currency="EUR",
        counterparty="Proveedor Mixto SL",
        description="mixed supplier invoice",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="b" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=NOW,
            provider_name="csv",
        ),
        raw_fields={"Concepto": "mixed supplier invoice"},
    )
    fields: dict[str, object] = {
        "raw": raw,
        "direction": TransactionDirection.OUTGOING,
        "source_jurisdiction": "ES",
        "group_label": None,
    }
    if evidence_id is not None:
        fields["purchase_invoice_evidence_id"] = evidence_id
    if deduction_fact_kind is not None:
        fields["deduction_fact_kind"] = deduction_fact_kind
    tx = Transaction.model_validate(fields)
    repository.save(TransactionCatalogue.from_transactions([tx], authority=operation), operation=operation)
    return tx.transaction_id
