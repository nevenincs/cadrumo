"""Money in that collects an issued invoice never asks for a spending category, whatever document it holds.

A business income movement linked to the issued invoice it collects is ready
for calculation without a spending category. Attaching that invoice's PDF to the
movement (the document review's "attach to" path) stores the document in the
movement's evidence slot: the same stored shape earlier builds wrote. The ledger
cell, the staged check, the readiness preflight and the Renta pipelines must
still read the movement as a sale. A supplier's refund (money in holding a
purchase document, linked to no issued invoice) and an expense keep asking.

Real encrypted store, real attach writer, real preflight over the stored rows.
"""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.purchase_invoice_evidence import LedgerEvidenceRepositoryAdapter
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.profile.usage_ratios import load_usage_ratios
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.renta_business_eligibility import is_supplier_refund
from cadrumo.application.invoices.transaction_linking import link_invoice_transaction_repositories
from cadrumo.application.ledger.evidence import MediaKind, PurchaseInvoiceEvidence
from cadrumo.application.ledger.list_operation import ledger_list_rows
from cadrumo.application.ledger.manual_update import attach_manual_transaction_evidence
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.application.ledger.preflight import LedgerPreflightIssueReason, preflight_ledger_tax_readiness
from cadrumo.application.ledger.staged_check import check_stored_row
from cadrumo.application.ledger.staged_check_contracts import LedgerStagedRow
from cadrumo.core.period import Period
from cadrumo.domain.attachments.enums import AttachmentKind, AttachmentSource
from cadrumo.domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.domain.iva.schema import InvoiceKind
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.domain.transactions.models import Transaction

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .evidence_test_support import store_evidence
from .ledger_action_create_support import ledger_ports_for_test

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "79797979-7979-4979-8979-797979797979"
_YEAR = filing_year_envelope().horizon
_QUARTER = Period.from_year_and_code(_YEAR, "3T")
_DAY = date(_YEAR, 9, 15)
_AT = datetime(_YEAR, 9, 15, 9, 0, tzinfo=UTC)
_PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\nsynthetic-issued-invoice\n%%EOF\n"


@dataclass(frozen=True, slots=True)
class _Profile:
    objects: SecureObjectRepository

    def transactions(self) -> TransactionCatalogueRepository:
        return TransactionCatalogueRepository(bucket_id=_BUCKET, objects=self.objects)

    def invoices(self) -> InvoiceCatalogueRepository:
        return InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=self.objects)

    def row(self, transaction_id: str, *, operation: PinnedAuthorityOperation) -> Transaction:
        stored = every_transaction(self.transactions(), operation=operation).get(transaction_id)
        assert stored is not None
        return stored


@pytest.fixture
def profile(tmp_path: Path) -> Generator[_Profile]:
    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=_BUCKET) as runtime:
        yield _Profile(objects=runtime.repository)


def _invoice(kind: InvoiceKind, number: str) -> Invoice:
    return Invoice.model_validate(
        {
            "kind": kind,
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": _BUCKET,
            "invoice_number": number,
            "issued_at": _DAY,
            "counterparty_name": "Cliente Sintetico SL",
            "counterparty_tax_id": "B00010157",
            "counterparty_country": "ES",
            "base_total": Decimal("2000.00"),
            "iva_total": Decimal("420.00"),
            "grand_total": Decimal("2420.00"),
            "currency": "EUR",
            "payment_status": PaymentStatus.PENDING,
            "lines": (
                InvoiceLine.model_validate(
                    {
                        "description": "synthetic service",
                        "quantity": Decimal("1"),
                        "unit_price": Decimal("2000.00"),
                        "subtotal": Decimal("2000.00"),
                        "iva_rate": IvaRate.from_registry("RATE_21"),
                        "iva_amount": Decimal("420.00"),
                    },
                ),
            ),
        },
    )


def _store_document(profile: _Profile, *, evidence_id: str, marker: bytes) -> str:
    """Store a document's bytes and the evidence record naming them; return the attachment id."""
    attachment = add_attachment(
        AttachmentStore(objects=profile.objects),
        content=AttachmentBytesContent(data=_PDF + marker),
        request=AttachmentIngestionRequest(
            kind=AttachmentKind.INVOICE_PDF,
            source=AttachmentSource.LOCAL_FILE,
            source_reference="synthetic-document",
            mime_type="application/pdf",
            captured_at=_AT,
            bucket_id=_BUCKET,
        ),
    )
    repository = LedgerEvidenceRepositoryAdapter(objects=profile.objects)
    record = PurchaseInvoiceEvidence(
        evidence_id=evidence_id,
        bucket_id=_BUCKET,
        source_path="synthetic/invoice.pdf",
        source_sha256=attachment.attachment_id,
        attachment_id=attachment.attachment_id,
        media_kind=MediaKind.PDF,
        created_at=_AT,
        updated_at=_AT,
    )
    store_evidence(repository, _BUCKET, record)
    return attachment.attachment_id


def _movement(
    profile: _Profile,
    *,
    direction: TransactionDirection,
    key: str,
    category_id: str | None = None,
    operation: PinnedAuthorityOperation,
) -> str:
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=profile.objects) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=_BUCKET,
                booked_date=_DAY,
                amount=Decimal("2420.00"),
                direction=direction,
                description=f"synthetic movement {key}",
                business_classification=BusinessClassification.BUSINESS,
                category_id=category_id,
                idempotency_key=key,
            ),
            ports=ports,
            operation=operation,
        )
    return created.ref.transaction_id


def _attach(
    profile: _Profile, transaction_id: str, *, evidence_id: str, attachment_id: str, operation: PinnedAuthorityOperation
) -> None:
    """Attach a document as the document review's "attach to" door sends it: evidence and its bytes."""
    with ledger_ports_for_test(
        bucket_id=_BUCKET,
        objects=profile.objects,
        purchase_invoice_evidence_records=tuple(
            LedgerEvidenceRepositoryAdapter(objects=profile.objects).load(bucket_id=_BUCKET)
        ),
    ) as ports:
        attach_manual_transaction_evidence(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=evidence_id,
            attachment_ids=(attachment_id,),
            actor="synthetic-person",
            ports=ports,
            operation=operation,
        )


def _missing_category_rows(profile: _Profile, operation: PinnedAuthorityOperation) -> set[str]:
    report = preflight_ledger_tax_readiness(
        bucket_id=_BUCKET,
        period=_QUARTER,
        usage_ratio_profile_loader=load_usage_ratios,
        transaction_repository=profile.transactions(),
        invoice_reader=profile.invoices(),
        operation=operation,
    )
    return {
        issue.transaction_id for issue in report.issues if issue.reason is LedgerPreflightIssueReason.MISSING_CATEGORY
    }


def _sale_with_its_invoice_attached(profile: _Profile, *, operation: PinnedAuthorityOperation) -> str:
    """Seed an issued invoice, the income movement collecting it, and attach the invoice's PDF to the movement."""
    invoice = _invoice(InvoiceKind.ISSUED, "V-0001")
    profile.invoices().save(
        InvoiceCatalogue.model_validate({"invoices": {invoice.invoice_id: invoice}}), operation=operation
    )
    sale = _movement(profile, direction=TransactionDirection.INCOMING, key="sale", operation=operation)
    link_invoice_transaction_repositories(
        bucket_id=_BUCKET,
        invoice_id=invoice.invoice_id,
        transaction_id=sale,
        invoice_repository=profile.invoices(),
        transaction_repository=profile.transactions(),
        operation=operation,
    )
    attachment_id = _store_document(profile, evidence_id="c3c3c3c3c3c3c3c3", marker=b"sale")
    _attach(profile, sale, evidence_id="c3c3c3c3c3c3c3c3", attachment_id=attachment_id, operation=operation)
    return sale


def test_an_income_collecting_its_issued_invoice_stays_ready_after_the_invoice_pdf_is_attached(
    profile: _Profile, operation: PinnedAuthorityOperation
) -> None:
    sale = _sale_with_its_invoice_attached(profile, operation=operation)
    stored = profile.row(sale, operation=operation)
    invoices = profile.invoices().load(operation=operation)

    # The stored shape the failing profile holds: an income row, linked to an issued
    # invoice, whose evidence slot names that invoice's document.
    assert stored.direction is TransactionDirection.INCOMING
    assert stored.purchase_invoice_evidence_id == "c3c3c3c3c3c3c3c3"
    assert stored.category_id is None
    assert sale not in _missing_category_rows(profile, operation)
    assert ledger_list_rows((stored,), invoices=invoices, operation=operation)[0].takes_expense_category is False
    assert check_stored_row(LedgerStagedRow(transaction_id=sale), stored, invoices=invoices).takes_expense_category is (
        False
    )
    assert is_supplier_refund(stored, invoices) is False


def test_a_supplier_refund_and_an_expense_still_ask_for_their_spending_category(
    profile: _Profile, operation: PinnedAuthorityOperation
) -> None:
    refund = _movement(profile, direction=TransactionDirection.INCOMING, key="refund", operation=operation)
    attachment_id = _store_document(profile, evidence_id="d4d4d4d4d4d4d4d4", marker=b"refund")
    _attach(profile, refund, evidence_id="d4d4d4d4d4d4d4d4", attachment_id=attachment_id, operation=operation)
    expense = _movement(profile, direction=TransactionDirection.OUTGOING, key="expense", operation=operation)
    invoices = profile.invoices().load(operation=operation)

    assert _missing_category_rows(profile, operation) == {refund, expense}
    assert (
        ledger_list_rows((profile.row(refund, operation=operation),), invoices=invoices, operation=operation)[
            0
        ].takes_expense_category
        is True
    )
    assert (
        ledger_list_rows((profile.row(expense, operation=operation),), invoices=invoices, operation=operation)[
            0
        ].takes_expense_category
        is True
    )
    assert is_supplier_refund(profile.row(refund, operation=operation), invoices) is True
