"""Concrete encrypted readers for registered evidence follow-up operations.

Core types: :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`,
:class:`~cadrumo.adapters.persistence.profile.transactions.TransactionCatalogueRepository`.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import override

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ..adapters.outbound.llm.consent import off_host_evidence_read_askable
from ..adapters.persistence.llm.consent_ledger import EvidenceConsentLedger
from ..adapters.persistence.profile.confirmation_records import ConfirmationRecordRepository
from ..adapters.persistence.profile.extraction_drafts import ExtractionDraftRepository
from ..adapters.persistence.profile.purchase_invoice_evidence import LedgerEvidenceRepositoryAdapter
from ..adapters.persistence.storage.attachment import AttachmentStore
from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ..application.ledger.confirmation_record_repository import ConfirmationRecordRepositoryProtocol
from ..application.ledger.consent_withdrawal import ConsentedDispatch
from ..application.ledger.evidence import PurchaseInvoiceEvidence
from ..application.ledger.evidence_followup_contracts import (
    EvidenceAttachmentStoreProtocol,
    EvidenceRecordsReader,
    LedgerEvidenceFollowupOperationPorts,
    OffHostReadAskable,
)
from ..application.ledger.extraction_draft_repository import ExtractionDraftRepositoryProtocol
from ..application.user_profile.access_errors import ProfileAccessRefusedError
from ..application.user_profile.capabilities import cloud_evidence_upload_eligible_for_active_profile
from ..core.bucket_pointer import require_active_bucket_id
from ..core.config import Settings
from ..core.identity.bucket import canonical_bucket_id
from ..domain.calculations.registry.authority import PinnedAuthorityOperation
from ..domain.evidence_consent.record import EvidenceConsentRecordKind
from ..domain.invoices.catalogue import InvoiceCatalogue


def _require_profile(bucket_id: str) -> str:
    normalized_bucket_id = canonical_bucket_id(bucket_id)
    if require_active_bucket_id() != normalized_bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return normalized_bucket_id


def _attachment_store(bucket_id: str, /) -> EvidenceAttachmentStoreProtocol:
    return AttachmentStore(objects=secure_object_repository_for_bucket(_require_profile(bucket_id)))


def _extraction_drafts(*, bucket_id: str, settings: Settings) -> ExtractionDraftRepositoryProtocol:
    return ExtractionDraftRepository(bucket_id=_require_profile(bucket_id), settings=settings)


def _confirmation_records(*, bucket_id: str, settings: Settings | None) -> ConfirmationRecordRepositoryProtocol:
    return ConfirmationRecordRepository(bucket_id=_require_profile(bucket_id), settings=settings)


def _consent_dispatch_pages(
    bucket_id: str, *, before_row_id: int | None, limit: int
) -> tuple[tuple[int, ConsentedDispatch | None], ...]:
    _require_profile(bucket_id)
    return tuple(
        (
            row_id,
            ConsentedDispatch(
                profile_bucket_id=entry.profile_bucket_id,
                evidence_content_address=entry.evidence_content_address,
                provider=entry.provider,
                model=entry.model,
                surface=entry.surface,
                recorded_at=entry.recorded_at,
            )
            # A grant or a revocation transmitted nothing; only a dispatch is a read that left this computer.
            if entry.record_kind is EvidenceConsentRecordKind.DISPATCH
            else None,
        )
        for row_id, entry in EvidenceConsentLedger().page(before_row_id=before_row_id, limit=limit)
    )


def _off_host_read_askable(settings: Settings) -> OffHostReadAskable:
    def askable(*, bucket_id: str, operation: PinnedAuthorityOperation) -> bool:
        _require_profile(bucket_id)
        return off_host_evidence_read_askable(
            settings,
            profile_eligible=cloud_evidence_upload_eligible_for_active_profile(settings=settings, operation=operation),
        )

    return askable


def _ledger_held_references(
    bucket_id: str, references: Collection[str], /, *, operation: PinnedAuthorityOperation
) -> frozenset[str]:
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository

    return TransactionCatalogueRepository(bucket_id=_require_profile(bucket_id)).evidence_references_held(
        references, operation=operation
    )


class _EvidenceRecordsReader(EvidenceRecordsReader):
    """The active profile's evidence records, read by key a batch at a time."""

    @override
    def by_ids(self, bucket_id: str, evidence_ids: Collection[str], /) -> Mapping[str, PurchaseInvoiceEvidence]:
        bucket = _require_profile(bucket_id)
        return _evidence_rows(bucket).get_many(bucket_id=bucket, evidence_ids=evidence_ids)

    @override
    def by_documents(self, bucket_id: str, digests: Collection[str], /) -> Mapping[str, PurchaseInvoiceEvidence]:
        bucket = _require_profile(bucket_id)
        return _evidence_rows(bucket).keeping_documents(bucket_id=bucket, digests=digests)


def _evidence_rows(bucket_id: str) -> LedgerEvidenceRepositoryAdapter:
    return LedgerEvidenceRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))


def _invoice_catalogue(bucket_id: str, /, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository

    return InvoiceCatalogueRepository(bucket_id=_require_profile(bucket_id)).load(operation=operation)


def build_ledger_evidence_followup_operation_ports(*, settings: Settings) -> LedgerEvidenceFollowupOperationPorts:
    """Provide guarded factories; construction opens no profile stores."""
    return LedgerEvidenceFollowupOperationPorts(
        settings=settings,
        attachment_store_factory=_attachment_store,
        extraction_draft_repository_factory=_extraction_drafts,
        confirmation_record_repository_factory=_confirmation_records,
        consent_dispatch_pages=_consent_dispatch_pages,
        off_host_read_askable=_off_host_read_askable(settings),
        ledger_held_references=_ledger_held_references,
        evidence_records_reader=_EvidenceRecordsReader(),
        invoice_catalogue_factory=_invoice_catalogue,
    )


__all__ = ["build_ledger_evidence_followup_operation_ports"]
