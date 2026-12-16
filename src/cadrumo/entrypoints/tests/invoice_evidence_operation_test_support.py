"""Encrypted structured-document fixtures for supervised evidence operations."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ...adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ...adapters.persistence.storage.tests.profile_capsule_runtime import upsert_test_profile_facts
from ...application.invoices.catalogue_read_projection import InvoiceDocumentIndex
from ...application.ledger.confirmation_record import re_stamped_provenance
from ...application.ledger.confirmation_record_repository import confirmation_record_repository
from ...application.ledger.evidence import PurchaseInvoiceEvidenceService
from ...application.ledger.evidence_draft import printed_total_discrepancy
from ...application.ledger.filer_establishment import FILER_POSTCODE_FACT_PATH
from ...application.ledger.invoice_confirmation import (
    InvoiceConfirmationResult,
    PreparedInvoiceConfirmation,
    invoice_draft_review_sha256,
    prepare_invoice_confirmation_from_evidence,
)
from ...application.ledger.invoice_draft_extraction import extract_invoice_draft_from_evidence
from ...application.ledger.invoice_evidence_confirm_operation import (
    LedgerEvidenceConfirmProjection,
    LedgerEvidenceConfirmRequest,
)
from ...application.ledger.invoice_evidence_extract_operation import (
    LedgerEvidenceExtractProjection,
    LedgerEvidenceExtractRequest,
)
from ...application.ledger.invoice_evidence_operation_dtos import (
    InvoiceConfirmationProjectionV1,
    InvoiceDraftProjectionV1,
)
from ...application.ledger.invoice_extraction_authority import default_invoice_extraction_period
from ...application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from ...core.operations import OperationEffect
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.iva.regime_legend import resolve_regime_legends
from ...domain.iva.schema import InvoiceKind
from ...domain.user_profile.values import UserProfileFact
from ..invoice_evidence_operation_composition import build_invoice_evidence_operation_ports


@dataclass(frozen=True)
class InvoiceEvidenceConformanceCase:
    """Exact request and independent canonical pre-write expectations."""

    request: BaseModel
    expected_read: BaseModel | None = None
    prepared: PreparedInvoiceConfirmation | None = None


def prepare_invoice_evidence_conformance_case(
    definition_id: str, *, profile_id: UUID, operation: PinnedAuthorityOperation
) -> InvoiceEvidenceConformanceCase:
    """Register a bundled synthetic XML in actual encrypted attachment custody."""
    upsert_test_profile_facts(
        profile_id,
        persona_facts_beneath(
            (UserProfileFact(path=FILER_POSTCODE_FACT_PATH, value="28013"),),
            without=("identity.",),
        ),
    )
    ports = build_invoice_evidence_operation_ports(bucket_id=str(profile_id), operation=operation)
    source = (
        Path(__file__).resolve().parents[2]
        / "application/ledger/tests/_evidence_corpus/facturae_32_recargo_invoice.xml"
    )
    evidence = (
        PurchaseInvoiceEvidenceService(ports=ports.evidence_ports)
        .add(bucket_id=str(profile_id), source_path=source)
        .record
    )
    with validating_governed_facts(operation):
        legends = resolve_regime_legends(
            operation=operation, effective_date=default_invoice_extraction_period().end_date
        )
        draft = extract_invoice_draft_from_evidence(
            bucket_id=str(profile_id),
            evidence_id=evidence.evidence_id,
            settings=ports.settings,
            ports=ports.extraction_ports,
            operation=operation,
            legends=legends,
        )
        review_sha256 = invoice_draft_review_sha256(draft)
        if definition_id == "ledger.evidence.extract":
            return InvoiceEvidenceConformanceCase(
                request=LedgerEvidenceExtractRequest(profile_id=profile_id, evidence_id=evidence.evidence_id),
                expected_read=LedgerEvidenceExtractProjection(
                    profile_id=profile_id,
                    evidence_id=evidence.evidence_id,
                    source_sha256=evidence.source_sha256,
                    draft_review_sha256=review_sha256,
                    consent_audit_effect=OperationEffect.NONE,
                    draft=InvoiceDraftProjectionV1.from_draft(draft),
                ),
            )
        prepared = prepare_invoice_confirmation_from_evidence(
            bucket_id=str(profile_id),
            kind=InvoiceKind.RECEIVED,
            counterparty_country="ES",
            evidence_id=evidence.evidence_id,
            expected_source_sha256=evidence.source_sha256,
            expected_draft_review_sha256=review_sha256,
            settings=ports.settings,
            catalogue_creation_ports=ports.catalogue_creation_ports,
            counterparty_establishment_repository=ports.counterparty_establishment_repository,
            evidence_ports=ports.evidence_ports,
            extraction_ports=ports.extraction_ports,
            operation=operation,
            legends=legends,
        )
    return InvoiceEvidenceConformanceCase(
        request=LedgerEvidenceConfirmRequest(
            profile_id=profile_id,
            evidence_id=evidence.evidence_id,
            kind=InvoiceKind.RECEIVED,
            expected_source_sha256=evidence.source_sha256,
            expected_draft_review_sha256=review_sha256,
        ),
        prepared=prepared,
    )


def assert_invoice_evidence_confirmation_persisted(
    case: InvoiceEvidenceConformanceCase,
    result: LedgerEvidenceConfirmProjection,
    *,
    operation_id: str,
    operation: PinnedAuthorityOperation,
) -> None:
    """Compare the full disclosure with encrypted invoice, link and audit records."""
    assert case.prepared is not None
    prepared = case.prepared
    with bundled_indexed_authority().operation() as operation:
        ports = build_invoice_evidence_operation_ports(bucket_id=prepared.bucket_id, operation=operation)
    catalogue = InvoiceCatalogueRepository(bucket_id=prepared.bucket_id).load(operation=operation)
    assert len(catalogue.invoices) == 1
    stored = catalogue.invoices[prepared.candidate.invoice_id]
    assert stored == prepared.candidate.model_copy(
        update={"created_at": stored.created_at, "updated_at": stored.updated_at}
    )
    records = confirmation_record_repository(prepared.bucket_id, None).for_invoice(stored.invoice_id)
    assert len(records) == 1
    record = records[0]
    assert record.confirmation_id == result.confirmation.confirmation_id
    assert record.confirmed_by == f"operation:{operation_id}"
    assert record.bucket_id == prepared.bucket_id
    assert record.invoice_id == stored.invoice_id
    assert record.evidence_reference == prepared.evidence_id
    assert record.evidence_sha256 == result.source_sha256
    manifest = ports.invoice_confirmation_ports.attachment_store.load_manifest(prepared.preparation.attachment_id)
    assert manifest.linked_invoice_ids == (stored.invoice_id,)
    canonical = InvoiceConfirmationResult(
        invoice=stored,
        draft=prepared.preparation.draft,
        created=True,
        confirmation_id=record.confirmation_id,
        confirmed_provenance=re_stamped_provenance(draft=prepared.preparation.draft, assertions=record.assertions),
        total_discrepancy=printed_total_discrepancy(draft=prepared.preparation.draft, invoice=stored),
        establishment=prepared.preparation.establishment,
    )
    documents = InvoiceDocumentIndex.read(ports.invoice_confirmation_ports.attachment_store)
    assert tuple(document.attachment_id for document in result.confirmation.invoice.documents) == (
        prepared.preparation.attachment_id,
    )
    with bundled_indexed_authority().operation() as projection_operation:
        projection = InvoiceConfirmationProjectionV1.from_result(
            canonical, documents=documents, authority=projection_operation
        )
    assert result.confirmation == projection


__all__ = [
    "InvoiceEvidenceConformanceCase",
    "assert_invoice_evidence_confirmation_persisted",
    "prepare_invoice_evidence_conformance_case",
]
