"""Runtime-created secure-storage enrollment tests for financial repositories."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.bucket.directory_layout import bucket_paths
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.schema import InvoiceKind
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

FILING_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

_NOW = datetime(FILING_YEAR, 5, 26, 10, 0, tzinfo=UTC)


def _transaction(source_path: Path) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id="runtime-row-1",
        booked_date=date(FILING_YEAR, 4, 5),
        value_date=date(FILING_YEAR, 4, 5),
        amount=Decimal("121.00"),
        currency="EUR",
        counterparty="Proveedor SL",
        description="runtime storage enrollment transaction",
        provenance=RawProvenance(
            source_path=source_path,
            source_sha256="d" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=_NOW,
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": "runtime storage enrollment transaction"},
    )
    return Transaction.model_validate(
        {"raw": raw, "direction": TransactionDirection.OUTGOING, "group_label": None, "source_jurisdiction": "ES"},
    )


def _invoice(bucket_id: str) -> Invoice:
    with bundled_indexed_authority().operation():
        line = InvoiceLine(
            description="Runtime enrollment service",
            quantity=Decimal("1"),
            unit_price=Decimal("100.00"),
            subtotal=Decimal("100.00"),
            iva_rate=IvaRate.from_registry("RATE_21"),
            iva_amount=Decimal("21.00"),
        )
        return Invoice.model_validate(
            {
                "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
                "bucket_id": bucket_id,
                "kind": InvoiceKind.RECEIVED,
                "invoice_number": "RUNTIME-001",
                "issued_at": date(FILING_YEAR, 4, 1),
                "counterparty_name": "Proveedor SL",
                "counterparty_tax_id": "B00015016",
                "counterparty_country": "ES",
                "base_total": Decimal("100.00"),
                "iva_total": Decimal("21.00"),
                "grand_total": Decimal("121.00"),
                "currency": "EUR",
                "lines": (line,),
                "payment_status": PaymentStatus.PENDING,
                "linked_transaction_ids": (),
            },
        )


def test_transaction_repository_default_uses_runtime_created_bucket_store(
    tmp_path: Path, governed_fact_scope: PinnedAuthorityOperation
) -> None:
    # A canonical profile identity: the test capsule publisher now requires one,
    # so a readable slug no longer stands in for a bucket id.
    bucket_id = "73737373-7373-4373-8373-737373737311"

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        original = TransactionCatalogue.from_transactions(
            (_transaction(Path(__file__)),), authority=governed_fact_scope
        )
        TransactionCatalogueRepository(bucket_id=bucket_id).save(original, operation=governed_fact_scope)

        loaded = TransactionCatalogueRepository(bucket_id=bucket_id).load_by_ids(
            original.transactions, operation=governed_fact_scope
        )

    assert loaded == original
    assert bucket_paths(tmp_path / "cadrumo-storage", bucket_id).database_file.is_file()


def test_invoice_repository_default_uses_runtime_created_bucket_store(
    tmp_path: Path, governed_fact_scope: PinnedAuthorityOperation
) -> None:
    bucket_id = "73737373-7373-4373-8373-737373737312"

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        invoice = _invoice(bucket_id)
        original = build_invoice_catalogue((invoice,))
        InvoiceCatalogueRepository(bucket_id=bucket_id).save(original, operation=governed_fact_scope)

        loaded = InvoiceCatalogueRepository(bucket_id=bucket_id).load(operation=governed_fact_scope)

    assert loaded == original
    assert loaded.get(invoice.invoice_id) is not None
    assert bucket_paths(tmp_path / "cadrumo-storage", bucket_id).database_file.is_file()
