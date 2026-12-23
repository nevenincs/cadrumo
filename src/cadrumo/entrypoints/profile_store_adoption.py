"""Bring the active profile's stored records to the current layout, once per profile opening.

Core type: :class:`~cadrumo.adapters.persistence.profile.transactions.TransactionCatalogueRepository`.
"""

from __future__ import annotations

import logging

from ..core.bucket_pointer import require_active_bucket_id
from ..domain.calculations.registry.authority import PinnedAuthorityOperation

_log = logging.getLogger(__name__)


def adopt_active_profile_store(*, operation: PinnedAuthorityOperation) -> None:
    """Give the active profile's stored objects their row index and counts, and each grown store its rows.

    Each part commits in its own transaction only when it reproduces what was
    stored, and records that it is done: a store already adopted costs a
    probe per part, and a run cut short is resumed by the next opening. A
    failure is raised to the caller; the affected reads then refuse the store
    instead of presenting part of it, and nothing stored is lost.
    """
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.confirmation_records import ConfirmationRecordRepository
    from ..adapters.persistence.profile.extraction_drafts import ExtractionDraftRepository
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..adapters.persistence.profile.justificante_capture_snapshots import adopt_justificante_lifecycle_routes
    from ..adapters.persistence.profile.modelo_reconciliation import (
        ModeloReconciliationRecordRepository,
        adopt_modelo_reconciliation_routes,
    )
    from ..adapters.persistence.profile.purchase_invoice_evidence import LedgerEvidenceRepositoryAdapter
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..adapters.persistence.profile.verify_observations import VerifyObservationRepository
    from ..adapters.persistence.storage.attachment import AttachmentStore
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_active_bucket
    from ..adapters.persistence.workflow import adopt_workflow_run_routes

    bucket_id = require_active_bucket_id()
    secure_object_repository_for_active_bucket().adopt_row_layout()
    BucketEventHistoryRepository(objects=secure_object_repository_for_active_bucket()).adopt_stored_layout()
    adopt_justificante_lifecycle_routes(secure_object_repository_for_active_bucket(), bucket_id)
    VerifyObservationRepository(
        bucket_id=bucket_id, objects=secure_object_repository_for_active_bucket()
    ).adopt_stored_layout()
    adopt_modelo_reconciliation_routes(
        ModeloReconciliationRecordRepository(objects=secure_object_repository_for_active_bucket()), bucket_id
    )
    adopt_workflow_run_routes(secure_object_repository_for_active_bucket())
    TransactionCatalogueRepository(bucket_id=bucket_id).adopt_stored_layout(operation=operation)
    InvoiceCatalogueRepository(bucket_id=bucket_id).adopt_stored_layout(operation=operation)
    LedgerEvidenceRepositoryAdapter(objects=secure_object_repository_for_active_bucket()).adopt_stored_layout(
        bucket_id=bucket_id
    )
    ExtractionDraftRepository(bucket_id=bucket_id, settings=None).adopt_stored_layout()
    ConfirmationRecordRepository(bucket_id=bucket_id, settings=None).adopt_stored_layout()
    AttachmentStore(
        objects=secure_object_repository_for_active_bucket(), bucket_id=bucket_id
    ).adopt_invoice_document_routes()
    _log.debug("profile store adoption checked")


__all__ = ["adopt_active_profile_store"]
