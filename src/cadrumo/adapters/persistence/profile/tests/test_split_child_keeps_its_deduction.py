"""A split purchase's parts keep the deduction the 303 would otherwise drop, and readiness names any that lose it.

A plain split left every part without the purchase's IVA deduction kind. Once a
part was classified and its invoice attached, the IVA aggregation still left its
cuota out of the deducible total as missing a deduction classification, and the
ledger readiness said nothing. The parts now inherit the kind; a row holding its
invoice without one is named by readiness instead of passing silently.

Real encrypted store, real split, classify and attach writers, real preflight
over the stored rows.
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
from cadrumo.application.ledger.actions_split_merge import split_transaction
from cadrumo.application.ledger.evidence import MediaKind, PurchaseInvoiceEvidence
from cadrumo.application.ledger.manual_update import (
    attach_manual_transaction_evidence,
    update_manual_transaction_fields,
)
from cadrumo.application.ledger.models import (
    ManualLedgerTransactionCommand,
    ManualLedgerTransactionPatch,
    SplitChildCommand,
)
from cadrumo.application.ledger.preflight import LedgerPreflightIssueReason, preflight_ledger_tax_readiness
from cadrumo.core.iva_deduction_fact import IvaDeductionFactKind
from cadrumo.core.period import Period
from cadrumo.domain.attachments.enums import AttachmentKind, AttachmentSource
from cadrumo.domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.categories.spending_category import SpendingCategory
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .evidence_test_support import store_evidence
from .ledger_action_create_support import ledger_ports_for_test

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "31431431-4314-4314-8314-314314314314"
_YEAR = filing_year_envelope().horizon
_QUARTER = Period.from_year_and_code(_YEAR, "1T")
_DAY = date(_YEAR, 2, 12)
_AT = datetime(_YEAR, 2, 12, 9, 0, tzinfo=UTC)
_PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\nsynthetic-purchase-invoice\n%%EOF\n"
_PART = Decimal("60.50")


@dataclass(frozen=True, slots=True)
class _Profile:
    objects: SecureObjectRepository

    def transactions(self) -> TransactionCatalogueRepository:
        return TransactionCatalogueRepository(bucket_id=_BUCKET, objects=self.objects)


@pytest.fixture
def profile(tmp_path: Path) -> Generator[_Profile]:
    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=_BUCKET) as runtime:
        yield _Profile(objects=runtime.repository)


def _store_invoice(profile: _Profile, *, evidence_id: str) -> str:
    """Store a purchase invoice's bytes and the evidence record naming them; return the attachment id."""
    attachment = add_attachment(
        AttachmentStore(objects=profile.objects),
        content=AttachmentBytesContent(data=_PDF + evidence_id.encode()),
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


def _split_purchase(
    profile: _Profile, *, kind: IvaDeductionFactKind | None, operation: PinnedAuthorityOperation
) -> tuple[str, ...]:
    """Record one office-supplies purchase with ``kind`` and split it in two; return the parts' ids."""
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=profile.objects) as ports:
        parent = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=_BUCKET,
                booked_date=_DAY,
                amount=_PART * 2,
                direction=TransactionDirection.OUTGOING,
                description="synthetic office supplies",
                business_classification=BusinessClassification.BUSINESS,
                deduction_fact_kind=kind,
                idempotency_key="split-purchase",
            ),
            ports=ports,
            operation=operation,
        )
        result = split_transaction(
            bucket_id=_BUCKET,
            transaction_id=parent.ref.transaction_id,
            children=(
                SplitChildCommand(amount=_PART, description="part one"),
                SplitChildCommand(amount=_PART, description="part two"),
            ),
            actor="synthetic-person",
            ports=ports,
        )
    return result.child_transaction_ids


def _classify_and_attach(
    profile: _Profile, transaction_id: str, *, evidence_id: str, operation: PinnedAuthorityOperation
) -> None:
    """Classify a part as the person does after a split, then attach its invoice."""
    attachment_id = _store_invoice(profile, evidence_id=evidence_id)
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=profile.objects) as ports:
        update_manual_transaction_fields(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            patch=ManualLedgerTransactionPatch(
                business_classification=BusinessClassification.BUSINESS,
                category_id=SpendingCategory.from_registry("material_oficina").value,
                taxable_base=Decimal("50.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("10.50"),
            ),
            actor="synthetic-person",
            source_command="synthetic classify",
            ports=ports,
        )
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


def _rows_missing_a_deduction_kind(profile: _Profile, operation: PinnedAuthorityOperation) -> set[str]:
    report = preflight_ledger_tax_readiness(
        bucket_id=_BUCKET,
        period=_QUARTER,
        usage_ratio_profile_loader=load_usage_ratios,
        transaction_repository=profile.transactions(),
        invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=profile.objects),
        operation=operation,
    )
    return {
        issue.transaction_id
        for issue in report.issues
        if issue.reason is LedgerPreflightIssueReason.MISSING_DEDUCTION_CLASSIFICATION
    }


def test_the_parts_of_a_split_purchase_keep_its_deduction_kind_and_its_deduction(
    profile: _Profile, operation: PinnedAuthorityOperation
) -> None:
    kind = IvaDeductionFactKind.from_registry("domestic_current")
    parts = _split_purchase(profile, kind=kind, operation=operation)
    for index, part in enumerate(parts):
        _classify_and_attach(profile, part, evidence_id=f"evidence-part-{index}", operation=operation)

    stored = every_transaction(profile.transactions(), operation=operation)
    for part in parts:
        row = stored.get(part)
        assert row is not None
        assert row.deduction_fact_kind == kind
        assert row.deduction_provenance is not None
    assert _rows_missing_a_deduction_kind(profile, operation) == set()


def test_readiness_names_each_part_whose_purchase_stated_no_deduction_kind(
    profile: _Profile, operation: PinnedAuthorityOperation
) -> None:
    parts = _split_purchase(profile, kind=None, operation=operation)
    for index, part in enumerate(parts):
        _classify_and_attach(profile, part, evidence_id=f"evidence-part-{index}", operation=operation)

    assert _rows_missing_a_deduction_kind(profile, operation) == set(parts)
