"""A REAGP purchase is deducted on the farmer's receipt, linked as its purchase document.

A buyer from a farmer, forester or fisher under the régimen especial de la
agricultura, ganadería y pesca deducts the compensation it paid on "el recibo
original firmado por el titular de la explotación" (LIVA arts. 97.Uno.5.º and
134.Tres). The purchase-evidence link carried only the supplier's invoice, so
the receipt could be attached and the row still had no deduction authority.

Oracle: a 200,00 purchase with a 24,00 compensation (12 %), its receipt attached
and classified as a REAGP compensation, stores the receipt's content digest under
the reagp_receipt authority. All repositories are in memory; the real attachment
action, registered classify executor and domain provenance builder run.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest

from ....core.operations import profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import BusinessClassification
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.usage_ratios.model import UsageRatioProfile
from ...operations import profile_guard
from ...operations.models import OperationRequest
from ...operations.owner import OperationExecutorContext
from ..action_ports import LedgerActionPorts
from ..classify_operation import LedgerClassifyExecutor
from ..classify_requests import LedgerClassifyPatch, LedgerClassifyRequest
from ..evidence import MediaKind, PurchaseInvoiceEvidence
from ..manual_update import attach_manual_transaction_evidence
from .action_port_fakes import (
    EmptyCalculationRepository,
    EmptyInvoiceRepository,
    EmptyWorkUnitRepository,
    InMemoryAttachmentStore,
    InMemoryEventRepository,
    empty_usage_ratio_profile,
)
from .in_memory_transaction_repository import InMemoryTransactionRepository
from .recording_executor_context_support import RecordingEvents, RecordingOperands
from .transaction_row_support import outgoing_manual_row

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET = "22222222-2222-4222-8222-222222222223"
_YEAR = filing_year_envelope().horizon
_AT = datetime(_YEAR, 3, 1, 12, tzinfo=UTC)


@pytest.mark.asyncio
async def test_the_attached_receipt_is_the_authority_of_a_reagp_compensation(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = outgoing_manual_row(
        "reagp-receipt-readback",
        amount=Decimal("224"),
        currency="EUR",
        counterparty="Synthetic farm",
        description="Synthetic produce",
        classification=BusinessClassification.BUSINESS,
    )
    row = Transaction.model_validate(
        {
            **row.model_dump(),
            "category_id": "office-supplies",
            "iva_category": "reagp_compensation",
            "taxable_base": Decimal("200"),
            "iva_rate": Decimal("0.12"),
            "iva_amount": Decimal("24"),
        }
    )
    attachments = InMemoryAttachmentStore()
    digest = attachments.put_bytes(b"synthetic signed reagp receipt bytes")
    receipt = PurchaseInvoiceEvidence(
        evidence_id="d" * 64,
        bucket_id=_BUCKET,
        source_path="synthetic-reagp-receipt.pdf",
        source_sha256=digest,
        attachment_id=digest,
        media_kind=MediaKind.PDF,
        supplier="Synthetic farm",
        invoice_number="SYNTHETIC-R-001",
        invoice_date=_AT.date().isoformat(),
        taxable_base=Decimal("200"),
        iva_rate=Decimal("12"),
        iva_amount=Decimal("24"),
        created_at=_AT,
        updated_at=_AT,
    )
    repository = InMemoryTransactionRepository(
        bucket_id=_BUCKET,
        catalogue=TransactionCatalogue.from_transactions((row,), authority=operation),
        permit_secure_object_writes=True,
    )
    ports = LedgerActionPorts(
        operation=operation,
        transaction_repository=repository,
        bucket_event_repository=InMemoryEventRepository(),
        invoice_repository=EmptyInvoiceRepository(bucket_id=_BUCKET),
        attachment_store=attachments,
        usage_ratio_profile=UsageRatioProfile(),
        usage_ratio_profile_loader=empty_usage_ratio_profile,
        work_unit_repository=EmptyWorkUnitRepository(bucket_id=_BUCKET),
        calculation_repository=EmptyCalculationRepository(bucket_id=_BUCKET),
        purchase_invoice_evidence_records=(receipt,),
    )
    attached = attach_manual_transaction_evidence(
        bucket_id=_BUCKET,
        transaction_id=row.transaction_id,
        actor="operator",
        purchase_invoice_evidence_id=receipt.evidence_id,
        ports=ports,
        occurred_at=_AT,
        operation=operation,
    )

    @asynccontextmanager
    async def irreversible_section():
        yield

    events, operands = RecordingEvents(), RecordingOperands()
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=SimpleNamespace(
                definition_id="ledger.classify.single", subject_ref=profile_operation_subject(_BUCKET)
            ),
            authority_operation=operation,
            cancellation=SimpleNamespace(irreversible_section=irreversible_section),
            events=events,
            operands=operands,
        ),
    )
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: _BUCKET)
    await LedgerClassifyExecutor(lambda **_kwargs: ports).execute(
        OperationRequest[LedgerClassifyRequest](
            definition_id="ledger.classify.single",
            subject_ref=profile_operation_subject(_BUCKET),
            payload=LedgerClassifyRequest(
                profile_id=UUID(_BUCKET),
                transaction_id=attached.transaction.transaction_id,
                patch=LedgerClassifyPatch(business_classification="BUSINESS", deduction_fact_kind="reagp_compensation"),
                patch_fields=("business_classification", "deduction_fact_kind"),
            ),
        ),
        context,
    )

    stored = repository.load(operation=operation).transactions[attached.transaction.transaction_id]
    assert stored.deduction_fact_kind is not None
    assert stored.deduction_fact_kind.value == "reagp_compensation"
    assert stored.purchase_invoice_evidence_id == receipt.evidence_id
    assert stored.deduction_provenance is not None
    assert stored.deduction_provenance.authority.value == "reagp_receipt"
    assert stored.deduction_provenance.source_locator == receipt.evidence_id
    assert stored.deduction_provenance.evidence_digest == digest
