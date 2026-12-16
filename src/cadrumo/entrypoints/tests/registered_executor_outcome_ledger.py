"""Assert ledger and invoice operation outcomes for the registered executor conformance run."""

from __future__ import annotations

import asyncio
import csv
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import get_args

from ...adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ...adapters.persistence.profile.counterparty_establishment import build_counterparty_establishment_repository
from ...adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ...adapters.persistence.profile.own_accounts import OwnAccountRepository
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...adapters.persistence.storage.attachment import AttachmentStore
from ...application.bucket_event_repository import bucket_event_history_repository
from ...application.invoices.catalogue_add_contracts import InvoiceAddResult
from ...application.invoices.catalogue_read_operation import (
    INVOICE_LIST_OPERATION_DEFINITION_ID,
    INVOICE_VIEW_OPERATION_DEFINITION_ID,
    InvoiceListProjection,
    InvoiceListRequest,
    InvoiceViewProjection,
    InvoiceViewRequest,
    InvoiceViewSuccess,
)
from ...application.invoices.catalogue_read_projection import CatalogueInvoiceSnapshot, InvoiceDocumentIndex
from ...application.invoices.catalogue_remove_operation import (
    INVOICE_REMOVE_OPERATION_DEFINITION_ID,
    InvoiceRemoveRequest,
    InvoiceRemoveResult,
)
from ...application.invoices.catalogue_update_operation import (
    INVOICE_UPDATE_OPERATION_DEFINITION_ID,
    InvoiceUpdateRequest,
    InvoiceUpdateResult,
)
from ...application.invoices.duplicate_check_operation import (
    LedgerInvoiceDuplicateRequest,
    LedgerInvoiceDuplicateResult,
)
from ...application.invoices.figures_preview_contracts import InvoiceFiguresPreviewRequest, InvoiceFiguresPreviewResult
from ...application.invoices.payment_match_operation import LedgerInvoiceMatchRequest, LedgerInvoiceMatchResult
from ...application.invoices.presented_declarations_contracts import (
    InvoicePresentedDeclarationsRequest,
    InvoicePresentedDeclarationsResult,
)
from ...application.ledger.allocate_operation import LedgerAllocateOperationResult, LedgerAllocateRequest
from ...application.ledger.batch_update_contracts import (
    LEDGER_BATCH_UPDATE_OPERATION_DEFINITION_ID,
    LEDGER_BATCH_UPDATE_PREVIEW_OPERATION_DEFINITION_ID,
    LedgerBatchUpdatePreviewRequest,
    LedgerBatchUpdateRequest,
    LedgerBatchUpdateResult,
)
from ...application.ledger.bulk_classify_operation import (
    LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID,
    LedgerBulkClassifyProjection,
    LedgerBulkClassifyRequest,
)
from ...application.ledger.check_operation import LedgerCheckProjection, LedgerCheckRequest
from ...application.ledger.classify_requests import LedgerClassifyRequest
from ...application.ledger.classify_result_contracts import LedgerClassifyOperationResult
from ...application.ledger.counterparty_operation import LedgerCounterpartyRequest, LedgerCounterpartyResult
from ...application.ledger.entry_option_families import EntryOptionFamily
from ...application.ledger.entry_options_operation import LedgerEntryOptionsProjection, LedgerEntryOptionsRequest
from ...application.ledger.evidence_add_operation import (
    LedgerEvidenceAddProjection,
    LedgerEvidenceAddRequest,
    LedgerEvidenceAddStreamRequest,
)
from ...application.ledger.evidence_mutation_operation import (
    LedgerEvidenceRemoveProjection,
    LedgerEvidenceRemoveRequest,
    LedgerEvidenceUpdateProjection,
    LedgerEvidenceUpdateRequest,
)
from ...application.ledger.evidence_read_operation import (
    LedgerEvidenceListProjection,
    LedgerEvidenceListRequest,
    LedgerEvidenceViewProjection,
    LedgerEvidenceViewRequest,
    LedgerEvidenceViewSuccess,
)
from ...application.ledger.history_operation import LedgerHistoryProjection, LedgerHistoryRequest
from ...application.ledger.import_operation import LedgerImportRequest, LedgerImportResultProjection
from ...application.ledger.known_values_operation import LedgerKnownValuesProjection, LedgerKnownValuesRequest
from ...application.ledger.ledger_add_contracts import LedgerAddOperationResult, LedgerAddRequest
from ...application.ledger.list_operation import LedgerListProjection, LedgerListRequest
from ...application.ledger.merge_operation import LedgerMergeOperationResult, LedgerMergeRequest
from ...application.ledger.models import ManualLedgerTransactionPatch
from ...application.ledger.own_account_operation import LedgerOwnAccountRequest, LedgerOwnAccountResult
from ...application.ledger.participation_operation import LedgerParticipationRequest
from ...application.ledger.participation_rebuild_operation import LedgerParticipationRebuildRequest
from ...application.ledger.preflight import LedgerPreflightIssueReason
from ...application.ledger.preflight_operation import LedgerPreflightProjection, LedgerPreflightRequest
from ...application.ledger.remove_operation import LedgerRemoveOperationResult, LedgerRemoveRequest
from ...application.ledger.reset_operation import LedgerResetOperationResult, LedgerResetRequest
from ...application.ledger.review_operation import LedgerReviewProjection
from ...application.ledger.row_batch_contracts import (
    LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID,
    LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID,
    LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID,
    LedgerAttachBatchRequest,
    LedgerExcludeBatchRequest,
    LedgerLinkBatchRequest,
    LedgerRowBatchResult,
)
from ...application.ledger.rule_trial_operation import LedgerRuleTrialRequest, LedgerRuleTrialResult
from ...application.ledger.sealed_read_operation import LedgerSealedReadRequest, LedgerSealedReadResult
from ...application.ledger.split_check_operation import LedgerSplitCheckRequest, LedgerSplitCheckResult
from ...application.ledger.split_operation import LedgerSplitOperationResult, LedgerSplitRequest
from ...application.ledger.staged_check_contracts import LedgerStagedCheckRequest, LedgerStagedCheckResult
from ...application.ledger.status_operation import LedgerStatusProjection, LedgerStatusRequest
from ...application.ledger.update_contracts import LedgerUpdateOperationResult, LedgerUpdateRequest
from ...application.ledger.view_operation import LedgerViewProjection, LedgerViewRequest
from ...application.operations.capabilities import OperationRequestStoragePolicy
from ...application.operations.public_scalar import PublicDecimal
from ...application.review.filter import LedgerReviewStatus
from ...core.invoice_link import LinkInconsistencyDirection
from ...core.operations import (
    OperationEffect,
)
from ...core.storage_taxonomy import StorageCategory
from ...core.storage_taxonomy_locations import storage_location
from ...domain.buckets.event import BucketEventType
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.service import LinkInconsistency
from ...domain.iva.schema import IvaCategory
from ...domain.transactions.enums import BusinessClassification
from ...domain.transactions.ledger_walk import every_transaction
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..adapter_composition_work_ports import build_ledger_evidence_ports
from .registered_executor_case_support import (
    resolve_result_projection,
)
from .registered_executor_outcome_context import ExecutorOutcome
from .registered_executor_result_assertions import (
    assert_canonical_bulk_classification_update,
    assert_ledger_participation_lookup_result,
    assert_ledger_participation_rebuild_result,
    assert_ledger_review_projection,
    assert_ledger_track_result,
)
from .registered_executor_scenario_constants import (
    LEDGER_LIST_PRIVATE_FILTER_SENTINEL,
    OWN_ACCOUNT_SYNTHETIC_IBAN,
)


def assert_ledger_counterparty_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.counterparty public result and effects."""
    assert isinstance(ctx.payload, LedgerCounterpartyRequest)
    result = ctx.resolve(LedgerCounterpartyResult)
    assert isinstance(result, LedgerCounterpartyResult)
    assert result.profile_id == ctx.profile_id
    assert result.action == ctx.payload.action == "confirm"
    assert result.changed is True
    assert result.recorded is True
    assert result.facts is not None
    assert result.facts.territorial_scope == "es_canarias"
    assert result.facts.asserted_by == ctx.payload.asserted_by
    with bundled_indexed_authority().operation() as operation:
        persisted = build_counterparty_establishment_repository(bucket_id=str(ctx.profile_id)).load(
            result.facts.counterparty_key, operation=operation
        )
    assert persisted is not None
    assert persisted.counterparty_key == result.facts.counterparty_key
    assert persisted.canonical_tax_identifier == result.facts.canonical_tax_identifier
    assert persisted.territorial_scope is not None
    assert persisted.territorial_scope.value == result.facts.territorial_scope
    assert persisted.asserted_by == ctx.payload.asserted_by


def assert_ledger_own_account_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.own_account public result and effects."""
    assert isinstance(ctx.payload, LedgerOwnAccountRequest)
    result = ctx.resolve(LedgerOwnAccountResult)
    assert isinstance(result, LedgerOwnAccountResult)
    assert result.profile_id == ctx.profile_id
    assert result.action == "add"
    assert result.changed is True
    assert result.own_account_id == "acc-01"
    assert [account.masked_iban for account in result.accounts] == ["ES \u00b7\u00b7\u00b7\u00b7 1332"]
    assert OWN_ACCOUNT_SYNTHETIC_IBAN[4:-4] not in result.model_dump_json()
    persisted = OwnAccountRepository(bucket_id=str(ctx.profile_id)).load()
    assert [account.iban for account in persisted.accounts] == [OWN_ACCOUNT_SYNTHETIC_IBAN]


def assert_ledger_remove_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.remove public result and effects."""
    assert isinstance(ctx.payload, LedgerRemoveRequest)
    removal = ctx.resolve(LedgerRemoveOperationResult)
    assert isinstance(removal, LedgerRemoveOperationResult)
    assert removal.profile_id == ctx.profile_id
    assert removal.report.transaction_id == ctx.payload.transaction_id
    assert removal.report.removed is False
    assert removal.report.dry_run is True
    assert any(
        transaction.transaction_id == ctx.payload.transaction_id
        for transaction in every_transaction(
            TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
        ).values()
    )


def assert_ledger_allocate_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.allocate public result and effects."""
    assert isinstance(ctx.payload, LedgerAllocateRequest)
    allocated = ctx.resolve(LedgerAllocateOperationResult)
    assert isinstance(allocated, LedgerAllocateOperationResult)
    assert allocated.profile_id == ctx.profile_id
    assert allocated.outcome == "allocated"
    assert allocated.transaction is not None
    assert allocated.transaction.transaction_id == ctx.payload.transaction_id
    assert allocated.transaction.business_classification == "MIXED"
    assert allocated.transaction.business_pct == "0.5"
    persisted_allocation = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    ).get(ctx.payload.transaction_id)
    assert persisted_allocation is not None
    assert persisted_allocation.business_classification is BusinessClassification.MIXED
    assert persisted_allocation.business_pct == Decimal("0.5")


def assert_ledger_classify_single_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.classify.single public result and effects."""
    assert isinstance(ctx.payload, LedgerClassifyRequest)
    classified = ctx.resolve(LedgerClassifyOperationResult)
    assert isinstance(classified, LedgerClassifyOperationResult)
    assert classified.profile_id == ctx.profile_id
    assert classified.outcome == "classified"
    assert classified.transaction is not None
    assert classified.transaction.transaction_id == ctx.payload.transaction_id
    assert classified.transaction.business_classification == "BUSINESS"
    assert classified.bucket_event_ids
    persisted_classification = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    ).get(ctx.payload.transaction_id)
    assert persisted_classification is not None
    assert persisted_classification.business_classification is BusinessClassification.BUSINESS


def assert_ledger_evidence_add_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.evidence.add public result and effects."""
    assert isinstance(ctx.payload, LedgerEvidenceAddRequest | LedgerEvidenceAddStreamRequest)
    added_evidence = ctx.resolve(LedgerEvidenceAddProjection)
    assert isinstance(added_evidence, LedgerEvidenceAddProjection)
    assert added_evidence.profile_id == ctx.profile_id
    assert added_evidence.record.bucket_id == str(ctx.profile_id)
    assert added_evidence.record.source_path == ctx.payload.source_path
    assert added_evidence.bucket_event_ids
    persisted_evidence = build_ledger_evidence_ports(bucket_id=str(ctx.profile_id)).evidence_repository.load(
        bucket_id=str(ctx.profile_id)
    )
    assert len(persisted_evidence) == 1
    assert persisted_evidence[0].evidence_id == added_evidence.record.evidence_id


def assert_ledger_evidence_list_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.evidence.list public result and effects."""
    assert isinstance(ctx.payload, LedgerEvidenceListRequest)
    listed = ctx.resolve(LedgerEvidenceListProjection)
    assert isinstance(listed, LedgerEvidenceListProjection)
    assert listed.profile_id == ctx.profile_id
    assert listed.total == len(listed.items) == 1 and listed.next_cursor is None
    assert listed.items[0].bucket_id == str(ctx.profile_id)


def assert_ledger_evidence_view_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.evidence.view public result and effects."""
    assert isinstance(ctx.payload, LedgerEvidenceViewRequest)
    viewed = ctx.resolve(LedgerEvidenceViewProjection)
    assert isinstance(viewed, LedgerEvidenceViewProjection)
    assert viewed.profile_id == ctx.profile_id
    assert isinstance(viewed.outcome, LedgerEvidenceViewSuccess)
    assert viewed.outcome.record.bucket_id == str(ctx.profile_id)
    assert viewed.outcome.record.evidence_id == ctx.payload.evidence_id


def assert_ledger_evidence_update_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.evidence.update public result and effects."""
    assert isinstance(ctx.payload, LedgerEvidenceUpdateRequest)
    updated_evidence = ctx.resolve(LedgerEvidenceUpdateProjection)
    assert isinstance(updated_evidence, LedgerEvidenceUpdateProjection)
    assert updated_evidence.profile_id == ctx.profile_id
    assert updated_evidence.record.evidence_id == ctx.payload.evidence_id
    assert updated_evidence.record.supplier == "Conformance Supplier"
    assert updated_evidence.bucket_event_ids
    persisted_evidence = build_ledger_evidence_ports(bucket_id=str(ctx.profile_id)).evidence_repository.load(
        bucket_id=str(ctx.profile_id)
    )
    assert len(persisted_evidence) == 1
    assert persisted_evidence[0].supplier == "Conformance Supplier"


def assert_ledger_evidence_remove_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.evidence.remove public result and effects."""
    assert isinstance(ctx.payload, LedgerEvidenceRemoveRequest)
    removed_evidence = ctx.resolve(LedgerEvidenceRemoveProjection)
    assert isinstance(removed_evidence, LedgerEvidenceRemoveProjection)
    assert removed_evidence.profile_id == ctx.profile_id
    assert removed_evidence.record.evidence_id == ctx.payload.evidence_id
    assert removed_evidence.bucket_event_ids
    persisted_evidence = build_ledger_evidence_ports(bucket_id=str(ctx.profile_id)).evidence_repository.load(
        bucket_id=str(ctx.profile_id)
    )
    assert persisted_evidence == ()


def assert_ledger_split_manual_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.split.manual public result and effects."""
    assert isinstance(ctx.payload, LedgerSplitRequest)
    split = ctx.resolve(LedgerSplitOperationResult)
    assert isinstance(split, LedgerSplitOperationResult)
    assert split.profile_id == ctx.profile_id
    assert split.parent_transaction_id == ctx.payload.transaction_id
    assert len(split.child_transaction_ids) == 2
    persisted_split = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    )
    assert all(child_id in persisted_split.transactions for child_id in split.child_transaction_ids)
    # The parent stays stored and split; the result names what recombines the cohort.
    split_parent = persisted_split.transactions[split.parent_transaction_id]
    assert split_parent.lifecycle_state.value == "SPLIT"
    assert split.parent_business_classification is split_parent.business_classification
    assert split.child_business_classification is BusinessClassification.NOT_YET_PROCESSED
    assert split.remerged_by == ("ledger.merge",)


def assert_ledger_merge_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.merge public result and effects."""
    assert isinstance(ctx.payload, LedgerMergeRequest)
    merged = ctx.resolve(LedgerMergeOperationResult)
    assert isinstance(merged, LedgerMergeOperationResult)
    assert merged.profile_id == ctx.profile_id
    assert merged.source_child_ids == tuple(sorted(ctx.payload.child_ids))
    persisted_merge = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    )
    assert merged.merged_transaction_id in persisted_merge.transactions
    assert all(child_id in persisted_merge.transactions for child_id in merged.source_child_ids)


def assert_ledger_update_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.update public result and effects."""
    assert isinstance(ctx.payload, LedgerUpdateRequest)
    updated = ctx.resolve(LedgerUpdateOperationResult)
    assert isinstance(updated, LedgerUpdateOperationResult)
    assert updated.profile_id == ctx.profile_id
    assert updated.outcome == "updated"
    assert updated.transaction is not None
    assert updated.transaction.description == "updated through registered operation"
    assert updated.bucket_event_ids
    persisted_update = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    ).get(updated.transaction.transaction_id)
    assert persisted_update is not None
    assert persisted_update.raw.description == "updated through registered operation"


def assert_ledger_sealed_read_outcome(ctx: ExecutorOutcome) -> None:
    """Check the sealed read answers the stored row as open and the unknown id as not found."""
    assert isinstance(ctx.payload, LedgerSealedReadRequest)
    answered = ctx.resolve(LedgerSealedReadResult)
    assert isinstance(answered, LedgerSealedReadResult)
    assert answered.profile_id == ctx.profile_id
    assert [row.transaction_id for row in answered.rows] == list(ctx.payload.transaction_ids)
    assert [(row.state, row.seal_count) for row in answered.rows] == [("open", 0), ("not_found", 0)]


def assert_ledger_batch_update_preview_outcome(ctx: ExecutorOutcome) -> None:
    """Check the batch edit preview plans both rows and writes nothing."""
    assert isinstance(ctx.payload, LedgerBatchUpdatePreviewRequest)
    preview = ctx.resolve(LedgerBatchUpdateResult)
    assert isinstance(preview, LedgerBatchUpdateResult)
    assert preview.profile_id == ctx.profile_id
    assert preview.outcome == "previewed"
    assert [row.outcome for row in preview.rows] == ["applied", "applied"]
    assert preview.bucket_event_ids == ()
    catalogue = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    )
    for row in ctx.payload.rows:
        persisted = catalogue.get(row.transaction_id)
        assert persisted is not None
        assert persisted.modified_at.isoformat() == row.expected_modified_at


def assert_ledger_batch_update_outcome(ctx: ExecutorOutcome) -> None:
    """Check the reviewed batch edit wrote both rows under the reviewed plan."""
    assert isinstance(ctx.payload, LedgerBatchUpdateRequest)
    applied = ctx.resolve(LedgerBatchUpdateResult)
    assert isinstance(applied, LedgerBatchUpdateResult)
    assert applied.profile_id == ctx.profile_id
    assert applied.outcome == "applied"
    assert applied.plan_digest == ctx.payload.reviewed_plan_digest
    assert applied.counts.applied == len(ctx.payload.rows) == 2
    assert applied.bucket_event_ids
    catalogue = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    )
    category = ctx.payload.rows[0].properties.category_id
    for row in applied.rows:
        assert row.result_transaction_id is not None
        persisted = catalogue.get(row.result_transaction_id)
        assert persisted is not None
        assert persisted.business_classification is BusinessClassification.BUSINESS
        assert persisted.category_id == category


def _applied_row_batch(ctx: ExecutorOutcome) -> LedgerRowBatchResult:
    result = ctx.resolve(LedgerRowBatchResult)
    assert isinstance(result, LedgerRowBatchResult)
    assert result.profile_id == ctx.profile_id
    assert all(row.outcome == "applied" and row.bucket_event_count for row in result.rows)
    return result


def assert_ledger_exclude_batch_outcome(ctx: ExecutorOutcome) -> None:
    """Check every named row was reviewed-excluded under the one batch operation."""
    assert isinstance(ctx.payload, LedgerExcludeBatchRequest)
    result = _applied_row_batch(ctx)
    assert result.counts.applied == len(ctx.payload.rows) == 2
    catalogue = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    )
    for row in ctx.payload.rows:
        persisted = catalogue.get(row.transaction_id)
        assert persisted is not None
        assert persisted.business_classification is BusinessClassification.REVIEWED_EXCLUDED


def assert_ledger_link_batch_outcome(ctx: ExecutorOutcome) -> None:
    """Check the named row and its invoice cite each other."""
    assert isinstance(ctx.payload, LedgerLinkBatchRequest)
    result = _applied_row_batch(ctx)
    assert result.counts.applied == 1
    (row,) = ctx.payload.rows
    persisted = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    ).get(row.transaction_id)
    assert persisted is not None and persisted.invoice_id == row.invoice_id
    invoice = (
        InvoiceCatalogueRepository(bucket_id=str(ctx.profile_id)).load(operation=ctx.operation).invoices[row.invoice_id]
    )
    assert row.transaction_id in invoice.linked_transaction_ids


def assert_ledger_attach_batch_outcome(ctx: ExecutorOutcome) -> None:
    """Check the named row cites the attachment it was given."""
    assert isinstance(ctx.payload, LedgerAttachBatchRequest)
    result = _applied_row_batch(ctx)
    assert result.counts.applied == 1
    (row,) = ctx.payload.rows
    persisted = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    ).get(row.transaction_id)
    assert persisted is not None and set(row.attachment_ids) <= set(persisted.attachment_ids)


def assert_ledger_reset_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.reset public result and effects."""
    assert isinstance(ctx.payload, LedgerResetRequest)
    reset = ctx.resolve(LedgerResetOperationResult)
    assert isinstance(reset, LedgerResetOperationResult)
    assert reset.profile_id == ctx.profile_id
    assert reset.report.reset is True
    assert reset.report.dry_run is False
    assert reset.report.reason == ctx.payload.reason
    assert len(reset.report.removed_transaction_ids) == reset.report.removed_transaction_count == 1
    assert reset.report.receipt_truncated is False
    assert reset.report.bucket_event_ids
    assert (
        tuple(
            every_transaction(
                TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
            ).values()
        )
        == ()
    )


def assert_ledger_import_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.import public result and effects."""
    assert isinstance(ctx.payload, LedgerImportRequest)
    imported = ctx.resolve(LedgerImportResultProjection)
    assert isinstance(imported, LedgerImportResultProjection)
    assert imported.profile_id == ctx.profile_id
    assert imported.bucket_id == str(ctx.profile_id)
    assert imported.dry_run is True
    assert imported.rows == imported.imported == imported.skipped == imported.likely_duplicates == 0
    assert len(imported.refused_files) == 1
    assert imported.refused_files[0].file_name == "missing.csv"
    assert imported.refused_files[0].reason_code == "transaction_validation"
    assert (
        tuple(
            every_transaction(
                TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
            ).values()
        )
        == ()
    )


def assert_ledger_add_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.add public result and effects."""
    assert isinstance(ctx.payload, LedgerAddRequest)
    added = ctx.resolve(LedgerAddOperationResult)
    assert isinstance(added, LedgerAddOperationResult)
    assert added.profile_id == ctx.profile_id
    assert added.outcome == "created"
    assert added.transaction is not None
    assert added.transaction.description == ctx.payload.description
    assert added.bucket_event_ids
    persisted_add = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    ).get(added.transaction.transaction_id)
    assert persisted_add is not None
    assert persisted_add.raw.description == ctx.payload.description


def assert_ledger_status_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.status public result and effects."""
    assert isinstance(ctx.payload, LedgerStatusRequest)
    status = ctx.resolve(LedgerStatusProjection)
    assert isinstance(status, LedgerStatusProjection)
    assert status.profile_id == ctx.profile_id
    assert status.period is None
    assert Decimal(status.business_income_total) == Decimal("0")
    assert Decimal(status.business_expense_total) == Decimal("0")
    assert Decimal(status.business_net_total) == Decimal("0")
    assert status.total_count == 0
    assert status.active_count == status.archived_count == status.stashed_count == 0
    assert status.readiness_issues == ()
    assert status.stale_filings == ()


def assert_ledger_check_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.check public result and effects."""
    assert isinstance(ctx.payload, LedgerCheckRequest)
    check = ctx.resolve(LedgerCheckProjection)
    assert isinstance(check, LedgerCheckProjection)
    assert ctx.payload.period is not None
    assert check.profile_id == ctx.profile_id
    assert check.period == ctx.payload.period
    assert check.periods == (str(ctx.payload.period.to_period()),)
    assert check.checked_transaction_count == 0
    assert check.issues == ()
    assert not check.ready
    invoices = InvoiceCatalogueRepository(bucket_id=str(ctx.profile_id)).load(operation=ctx.operation).invoices
    assert len(invoices) == 1
    invoice = next(iter(invoices.values()))
    assert check.link_inconsistencies == (
        LinkInconsistency(
            invoice_id=invoice.invoice_id,
            transaction_id="f" * 64,
            direction=LinkInconsistencyDirection.INVOICE_ONLY,
        ),
    )
    assert (
        len(every_transaction(TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation))
        == 0
    )
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def _stored_documents(ctx: ExecutorOutcome) -> InvoiceDocumentIndex:
    return InvoiceDocumentIndex.read(AttachmentStore(bucket_id=str(ctx.profile_id)))


def _stored_movements(ctx: ExecutorOutcome, *, operation: PinnedAuthorityOperation) -> Mapping[str, Transaction]:
    """The profile's movements, from which a read says what an invoice's linked movements pay."""
    return every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=operation
    ).transactions


def assert_ledger_invoice_add_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.invoice.add public result and effects."""
    created = ctx.resolve(InvoiceAddResult)
    assert isinstance(created, InvoiceAddResult)
    assert created.profile_id == ctx.profile_id
    assert created.outcome == "created"
    catalogue = InvoiceCatalogueRepository(bucket_id=str(ctx.profile_id)).load(operation=ctx.operation)
    assert len(catalogue.invoices) == 1
    assert created.invoice is not None
    invoice = catalogue.invoices[created.invoice.invoice_id]
    assert invoice.invoice_number == "CONFORMANCE-INVOICE-2025-ADD"
    assert invoice.grand_total == Decimal("121.00")
    assert created.invoice == CatalogueInvoiceSnapshot.from_invoice(
        invoice, documents=_stored_documents(ctx), authority=ctx.operation
    )


def assert_ledger_invoice_preview_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.invoice.preview answer, which acceptance would reach and nothing stores."""
    assert isinstance(ctx.payload, InvoiceFiguresPreviewRequest)
    answer = ctx.resolve(InvoiceFiguresPreviewResult)
    assert isinstance(answer, InvoiceFiguresPreviewResult)
    assert answer.profile_id == ctx.profile_id
    assert answer.verdict == "would_accept"
    assert answer.invoice_id is not None
    assert answer.refusal_code is None
    # 100.00 at 21 percent: 21.00 of IVA, 121.00 in all.
    assert (answer.totals.base, answer.totals.iva, answer.totals.total) == (
        PublicDecimal(decimal="100.00"),
        PublicDecimal(decimal="21.00"),
        PublicDecimal(decimal="121.00"),
    )
    assert not InvoiceCatalogueRepository(bucket_id=str(ctx.profile_id)).load(operation=ctx.operation).invoices
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_invoice_presented_declarations_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.invoice.presented-declarations answer: a profile with no filing names none, and nothing is stored."""
    assert isinstance(ctx.payload, InvoicePresentedDeclarationsRequest)
    answer = ctx.resolve(InvoicePresentedDeclarationsResult)
    assert isinstance(answer, InvoicePresentedDeclarationsResult)
    assert answer.profile_id == ctx.profile_id
    assert answer.declarations == ()
    assert not InvoiceCatalogueRepository(bucket_id=str(ctx.profile_id)).load(operation=ctx.operation).invoices
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_invoice_list_outcome(ctx: ExecutorOutcome) -> None:
    """Check the INVOICE_LIST_OPERATION_DEFINITION_ID public result and effects."""
    assert isinstance(ctx.payload, InvoiceListRequest)
    inventory = ctx.resolve(InvoiceListProjection)
    assert isinstance(inventory, InvoiceListProjection)
    assert inventory.profile_id == ctx.profile_id
    assert inventory.kind is None
    assert ctx.invoice_catalogue_before is not None
    assert tuple(inventory.items) == tuple(
        CatalogueInvoiceSnapshot.from_invoice(
            invoice,
            documents=_stored_documents(ctx),
            transactions=_stored_movements(ctx, operation=ctx.operation),
            authority=ctx.operation,
        )
        for invoice in ctx.invoice_catalogue_before.values()
    )
    assert len(inventory.items) == 1
    assert inventory.next_cursor is None
    assert_invoice_catalogue_unchanged(ctx)


def assert_invoice_view_outcome(ctx: ExecutorOutcome) -> None:
    """Check the INVOICE_VIEW_OPERATION_DEFINITION_ID public result and effects."""
    assert isinstance(ctx.payload, InvoiceViewRequest)
    selection = ctx.resolve(InvoiceViewProjection)
    assert isinstance(selection, InvoiceViewProjection)
    assert selection.profile_id == ctx.profile_id
    assert selection.invoice_id == ctx.payload.invoice_id
    assert isinstance(selection.outcome, InvoiceViewSuccess)
    assert ctx.invoice_catalogue_before is not None
    assert selection.outcome.invoice == CatalogueInvoiceSnapshot.from_invoice(
        ctx.invoice_catalogue_before.invoices[ctx.payload.invoice_id],
        documents=_stored_documents(ctx),
        transactions=_stored_movements(ctx, operation=ctx.operation),
        authority=ctx.operation,
    )
    assert_invoice_catalogue_unchanged(ctx)


def assert_invoice_remove_outcome(ctx: ExecutorOutcome) -> None:
    """Check the INVOICE_REMOVE_OPERATION_DEFINITION_ID public result and effects."""
    assert isinstance(ctx.payload, InvoiceRemoveRequest)
    removal = ctx.resolve(InvoiceRemoveResult)
    assert isinstance(removal, InvoiceRemoveResult)
    assert removal.profile_id == ctx.profile_id
    assert removal.invoice_id == ctx.payload.invoice_id
    assert ctx.invoice_catalogue_before is not None
    removed_invoice = ctx.invoice_catalogue_before.invoices[ctx.payload.invoice_id]
    assert removal.invoice == CatalogueInvoiceSnapshot.from_invoice(
        removed_invoice, documents=_stored_documents(ctx), authority=ctx.operation
    )
    expected_catalogue = InvoiceCatalogue(
        invoices={
            invoice_id: invoice
            for invoice_id, invoice in ctx.invoice_catalogue_before.invoices.items()
            if invoice_id != ctx.payload.invoice_id
        }
    )
    assert InvoiceCatalogueRepository(bucket_id=str(ctx.profile_id)).load(operation=ctx.operation) == expected_catalogue


def assert_invoice_update_outcome(ctx: ExecutorOutcome) -> None:
    """Check the INVOICE_UPDATE_OPERATION_DEFINITION_ID public result and effects."""
    assert isinstance(ctx.payload, InvoiceUpdateRequest)
    update = ctx.resolve(InvoiceUpdateResult)
    assert isinstance(update, InvoiceUpdateResult)
    assert update.profile_id == ctx.profile_id
    assert update.invoice_id == ctx.payload.invoice_id
    assert update.invoice.invoice_id == ctx.payload.invoice_id
    assert update.invoice.counterparty_name == "Updated conformance supplier"
    assert update.invoice.retention_amount is not None
    assert Decimal(update.invoice.retention_amount.decimal) == Decimal("0.00")
    assert update.bucket_event_ids
    assert ctx.invoice_catalogue_before is not None
    original = ctx.invoice_catalogue_before.invoices[ctx.payload.invoice_id]
    persisted = InvoiceCatalogueRepository(bucket_id=str(ctx.profile_id)).load(operation=ctx.operation)
    assert set(persisted.invoices) == set(ctx.invoice_catalogue_before.invoices)
    corrected = persisted.invoices[ctx.payload.invoice_id]
    assert corrected.invoice_id == original.invoice_id
    assert corrected.counterparty_name == "Updated conformance supplier"
    assert corrected.retention_amount == Decimal("0.00")
    assert corrected.notes == original.notes
    assert corrected.linked_transaction_ids == original.linked_transaction_ids
    assert (
        corrected.model_copy(
            update={
                "counterparty_name": original.counterparty_name,
                "retention_amount": original.retention_amount,
                "updated_at": original.updated_at,
            }
        )
        == original
    )
    for invoice_id, invoice in ctx.invoice_catalogue_before.invoices.items():
        if invoice_id != ctx.payload.invoice_id:
            assert persisted.invoices[invoice_id] == invoice
    event_catalogue = BucketEventHistoryRepository().load()
    assert all(event_id in event_catalogue.events for event_id in update.bucket_event_ids)
    assert any(
        event_catalogue.events[event_id].object_id == ctx.payload.invoice_id
        and event_catalogue.events[event_id].event_type is BucketEventType.PAYABLE_INVOICE_UPDATED
        for event_id in update.bucket_event_ids
    )


def assert_invoice_catalogue_unchanged(ctx: ExecutorOutcome) -> None:
    """Check the invoice catalogue is unchanged by a read."""
    assert ctx.invoice_catalogue_before is not None
    assert (
        InvoiceCatalogueRepository(bucket_id=str(ctx.profile_id)).load(operation=ctx.operation)
        == ctx.invoice_catalogue_before
    )


def assert_ledger_preflight_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.preflight public result and effects."""
    assert isinstance(ctx.payload, LedgerPreflightRequest)
    preflight = ctx.resolve(LedgerPreflightProjection)
    assert isinstance(preflight, LedgerPreflightProjection)
    assert preflight.profile_id == ctx.profile_id
    assert preflight.period == ctx.payload.period
    assert preflight.checked_transaction_count == 1
    assert not preflight.ready
    transactions = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    )
    assert len(transactions) == 2
    transaction_ids_by_description = {
        transaction.raw.description: transaction.transaction_id for transaction in transactions.values()
    }
    selected_transaction_id = transaction_ids_by_description["conformance preflight selected-period issue"]
    outside_transaction_id = transaction_ids_by_description["conformance preflight outside-period issue"]
    # The selected-period expense names no category, and with no invoice attached
    # or linked its cuota stays out of the deducible IVA (LIVA art. 97.Uno).
    assert {(issue.transaction_id, issue.reason) for issue in preflight.issues} == {
        (selected_transaction_id, LedgerPreflightIssueReason.MISSING_CATEGORY),
        (selected_transaction_id, LedgerPreflightIssueReason.MISSING_DEDUCTION_INVOICE),
    }
    assert len(preflight.issues) == 2
    assert outside_transaction_id not in {issue.transaction_id for issue in preflight.issues}
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_rule_trial_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.rule.trial answer, which tries a pattern and stores nothing."""
    assert isinstance(ctx.payload, LedgerRuleTrialRequest)
    answer = ctx.resolve(LedgerRuleTrialResult)
    assert isinstance(answer, LedgerRuleTrialResult)
    assert answer.profile_id == ctx.profile_id
    assert answer.outcome == "invalid_pattern"
    assert answer.hits == ()
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_invoice_match_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.invoice.match answer, which weighs stored records and stores nothing."""
    assert isinstance(ctx.payload, LedgerInvoiceMatchRequest)
    answer = ctx.resolve(LedgerInvoiceMatchResult)
    assert isinstance(answer, LedgerInvoiceMatchResult)
    assert answer.profile_id == ctx.profile_id
    # Nothing is stored for the conformance profile to propose.
    assert answer.suggestions == ()
    assert answer.invoice_choices is None
    assert answer.movement_choices is None
    assert [(one.transaction_id, one.invoice_id, one.found, one.mismatches) for one in answer.judgements] == [
        ("a" * 64, "b" * 64, False, ())
    ]
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_invoice_duplicate_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.invoice.duplicate answer, which compares a document and stores nothing."""
    assert isinstance(ctx.payload, LedgerInvoiceDuplicateRequest)
    answer = ctx.resolve(LedgerInvoiceDuplicateResult)
    assert isinstance(answer, LedgerInvoiceDuplicateResult)
    assert answer.profile_id == ctx.profile_id
    assert answer.invoice_id is None
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_split_check_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.split.check answer, which judges unsaved parts and stores nothing."""
    assert isinstance(ctx.payload, LedgerSplitCheckRequest)
    answer = ctx.resolve(LedgerSplitCheckResult)
    assert isinstance(answer, LedgerSplitCheckResult)
    assert answer.profile_id == ctx.profile_id
    # No stored movement carries that id.
    assert answer.problem is not None
    assert answer.problem.kind == "gone"
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_staged_check_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.staged.check answer, which judges staged work and stores nothing."""
    assert isinstance(ctx.payload, LedgerStagedCheckRequest)
    answer = ctx.resolve(LedgerStagedCheckResult)
    assert isinstance(answer, LedgerStagedCheckResult)
    assert answer.profile_id == ctx.profile_id
    # No stored movement carries that id, and a new movement with no fields lacks every required one.
    assert answer.rows[0].found is False
    assert [blocker.kind for blocker in answer.drafts[0].blockers] == ["draft_incomplete"]
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_entry_options_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.entry-options public result and effects."""
    assert isinstance(ctx.payload, LedgerEntryOptionsRequest)
    options = ctx.resolve(LedgerEntryOptionsProjection)
    assert isinstance(options, LedgerEntryOptionsProjection)
    assert options.profile_id == ctx.profile_id
    # Every vocabulary the projection declares, once each: the declared family names are the oracle.
    declared = set(get_args(EntryOptionFamily.__value__))
    assert [family.family for family in options.families] != []
    assert len({family.family for family in options.families}) == len(options.families)
    assert {family.family for family in options.families} == declared
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_known_values_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.known-values public result and effects."""
    assert isinstance(ctx.payload, LedgerKnownValuesRequest)
    values = ctx.resolve(LedgerKnownValuesProjection)
    assert isinstance(values, LedgerKnownValuesProjection)
    assert values.profile_id == ctx.profile_id
    assert [(row.text, row.uses) for row in values.descriptions] == [
        ("known value other", 1),
        ("KNOWN VALUE KEPT", 2),
    ]
    assert values.truncated == ()
    assert ctx.definition.capabilities.permitted_effects == frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def assert_ledger_list_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.list public result and effects."""
    assert isinstance(ctx.payload, LedgerListRequest)
    selection = ctx.resolve(LedgerListProjection)
    assert isinstance(selection, LedgerListProjection)
    assert selection.profile_id == ctx.profile_id
    assert selection.total == 3
    assert ctx.payload.limit == 2
    assert selection.next_cursor is not None
    assert selection.by_group is False
    assert [row.transaction.description for row in selection.items] == [
        "ledger list page A",
        "ledger list page B",
    ]
    assert all(row.group_label == LEDGER_LIST_PRIVATE_FILTER_SENTINEL for row in selection.items)
    materialization = asyncio.run(
        ctx.driver.services.observation.reader.read_observation(
            ctx.submitted.receipt.operation_id,
            0,
            limit=256,
        )
    )
    assert materialization.snapshot.request_storage is OperationRequestStoragePolicy.SECURE_REFERENCE
    assert materialization.snapshot.credential_free_request_json is None
    journal_file = (
        ctx.tmp_path
        / ctx.case.definition_id
        / "cadrumo-storage"
        / "operations"
        / storage_location(StorageCategory.OPERATION_JOURNAL).relative_path()
        / f"{ctx.submitted.receipt.operation_id}.json"
    )
    assert journal_file.is_file()
    assert LEDGER_LIST_PRIVATE_FILTER_SENTINEL.encode() not in journal_file.read_bytes()


def assert_ledger_history_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.history public result and effects."""
    assert isinstance(ctx.payload, LedgerHistoryRequest)
    history = ctx.resolve(LedgerHistoryProjection)
    assert isinstance(history, LedgerHistoryProjection)
    assert history.profile_id == ctx.profile_id
    assert history.transaction_prefix == ctx.payload.transaction_prefix
    assert history.include_split_siblings is False
    assert len(history.items) == 1
    assert history.next_cursor is None
    assert history.transaction_id in history.object_ids


def assert_ledger_view_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.view public result and effects."""
    assert isinstance(ctx.payload, LedgerViewRequest)
    view = ctx.resolve(LedgerViewProjection)
    assert isinstance(view, LedgerViewProjection)
    assert view.profile_id == ctx.profile_id
    assert view.transaction_prefix == ctx.payload.transaction_prefix
    assert view.transaction.transaction_id.startswith(ctx.payload.transaction_prefix)
    assert view.transaction.description == "conformance view seed"
    assert view.review_status is LedgerReviewStatus.PENDING
    assert view.latest_llm_rejection is not None
    assert view.latest_llm_rejection.operator_reason == "operator rejected the conformance suggestion"


def assert_ledger_track_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.track public result and effects."""
    assert_ledger_track_result(
        ctx.driver,
        ctx.registry,
        profile_id=ctx.profile_id,
        operation=ctx.operation,
        payload=ctx.payload,
        operation_id=ctx.submitted.receipt.operation_id,
        terminal_revision=ctx.observed.projection.revision,
    )


def assert_ledger_participation_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.participation public result and effects."""
    assert isinstance(ctx.payload, LedgerParticipationRequest)
    assert_ledger_participation_lookup_result(
        ctx.driver,
        ctx.registry,
        profile_id=ctx.profile_id,
        payload=ctx.payload,
        operation_id=ctx.submitted.receipt.operation_id,
        terminal_revision=ctx.observed.projection.revision,
        operation=ctx.operation,
    )


def assert_ledger_participation_rebuild_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.participation.rebuild public result and effects."""
    assert isinstance(ctx.payload, LedgerParticipationRebuildRequest)
    assert_ledger_participation_rebuild_result(
        ctx.driver,
        ctx.registry,
        profile_id=ctx.profile_id,
        operation=ctx.operation,
        operation_id=ctx.submitted.receipt.operation_id,
        terminal_revision=ctx.observed.projection.revision,
    )


def assert_ledger_review_outcome(ctx: ExecutorOutcome) -> None:
    """Check the ledger.review public result and effects."""
    review = resolve_result_projection(
        ctx.driver,
        ctx.registry,
        definition_id=ctx.definition_id,
        operation_id=ctx.submitted.receipt.operation_id,
        terminal_revision=ctx.observed.projection.revision,
        projection_type=LedgerReviewProjection,
    )
    assert_ledger_review_projection(ctx.payload, review, profile_id=ctx.profile_id)


def assert_ledger_bulk_classify_outcome(ctx: ExecutorOutcome) -> None:
    """Check the LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID public result and effects."""
    assert isinstance(ctx.payload, LedgerBulkClassifyRequest)
    bulk_projection = ctx.resolve(LedgerBulkClassifyProjection)
    assert isinstance(bulk_projection, LedgerBulkClassifyProjection)
    assert bulk_projection.profile_id == ctx.profile_id
    assert bulk_projection.outcome == "classified"
    assert bulk_projection.result is not None
    result = bulk_projection.result
    assert result.total == 2
    assert result.applied == 1
    assert result.skipped == 0
    assert len(result.failures) == 1

    csv_rows = tuple(csv.DictReader(ctx.payload.csv_text.splitlines()))
    assert len(csv_rows) == 2
    valid_row, invalid_row = csv_rows
    valid_transaction_id = valid_row["transaction_id"]
    invalid_transaction_id = invalid_row["transaction_id"]
    assert valid_transaction_id is not None
    assert invalid_transaction_id is not None
    assert valid_row["iva_category"] == "domestic_general"
    assert invalid_row["iva_category"] == "not-a-declared-category"
    assert result.failures[0].row_index == 1
    assert result.failures[0].transaction_id == invalid_transaction_id
    assert "not declared by the facts registry" in result.failures[0].reason

    assert ctx.bulk_classify_before is not None
    transactions_before, history_before = ctx.bulk_classify_before
    transactions_after = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(ctx.profile_id)), operation=ctx.operation
    )
    history_after = bucket_event_history_repository(bucket_id=str(ctx.profile_id)).load()
    assert transactions_after.transactions.keys() == transactions_before.transactions.keys()
    assert transactions_after.get(invalid_transaction_id) == transactions_before.get(invalid_transaction_id)
    assert all(history_after.events.get(event_id) == event for event_id, event in history_before.events.items())
    new_events = tuple(
        event for event_id, event in history_after.events.items() if event_id not in history_before.events
    )
    assert len(new_events) == 1
    event = new_events[0]
    assert result.bucket_event_ids == (event.event_id,)

    before_transaction = transactions_before.get(valid_transaction_id)
    after_transaction = transactions_after.get(valid_transaction_id)
    assert before_transaction is not None
    assert after_transaction is not None
    assert_canonical_bulk_classification_update(
        profile_id=ctx.profile_id,
        operation=ctx.operation,
        before=before_transaction,
        after=after_transaction,
        patch=ManualLedgerTransactionPatch(
            business_classification=BusinessClassification.BUSINESS,
            iva_category=IvaCategory("domestic_general"),
        ),
        actor=ctx.payload.actor or str(ctx.profile_id),
        event=event,
    )

    expected_transactions = dict(transactions_before.transactions)
    expected_transactions[valid_transaction_id] = after_transaction
    assert transactions_after == TransactionCatalogue.from_transactions(
        expected_transactions.values(), authority=ctx.operation
    )


LEDGER_OUTCOME_ASSERTIONS: dict[str, Callable[[ExecutorOutcome], None]] = {
    "ledger.counterparty": assert_ledger_counterparty_outcome,
    "ledger.own_account": assert_ledger_own_account_outcome,
    "ledger.remove": assert_ledger_remove_outcome,
    "ledger.allocate": assert_ledger_allocate_outcome,
    "ledger.classify.single": assert_ledger_classify_single_outcome,
    LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID: assert_ledger_bulk_classify_outcome,
    "ledger.evidence.add": assert_ledger_evidence_add_outcome,
    "ledger.evidence.add-stream": assert_ledger_evidence_add_outcome,
    "ledger.evidence.list": assert_ledger_evidence_list_outcome,
    "ledger.evidence.view": assert_ledger_evidence_view_outcome,
    "ledger.evidence.update": assert_ledger_evidence_update_outcome,
    "ledger.evidence.remove": assert_ledger_evidence_remove_outcome,
    "ledger.split.manual": assert_ledger_split_manual_outcome,
    "ledger.merge": assert_ledger_merge_outcome,
    "ledger.update": assert_ledger_update_outcome,
    LEDGER_BATCH_UPDATE_PREVIEW_OPERATION_DEFINITION_ID: assert_ledger_batch_update_preview_outcome,
    LEDGER_BATCH_UPDATE_OPERATION_DEFINITION_ID: assert_ledger_batch_update_outcome,
    "ledger.reset": assert_ledger_reset_outcome,
    LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID: assert_ledger_exclude_batch_outcome,
    LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID: assert_ledger_link_batch_outcome,
    LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID: assert_ledger_attach_batch_outcome,
    "ledger.import": assert_ledger_import_outcome,
    "ledger.add": assert_ledger_add_outcome,
    "ledger.status": assert_ledger_status_outcome,
    "ledger.check": assert_ledger_check_outcome,
    "ledger.invoice.add": assert_ledger_invoice_add_outcome,
    "ledger.invoice.preview": assert_ledger_invoice_preview_outcome,
    "ledger.invoice.presented-declarations": assert_ledger_invoice_presented_declarations_outcome,
    INVOICE_LIST_OPERATION_DEFINITION_ID: assert_invoice_list_outcome,
    INVOICE_VIEW_OPERATION_DEFINITION_ID: assert_invoice_view_outcome,
    INVOICE_REMOVE_OPERATION_DEFINITION_ID: assert_invoice_remove_outcome,
    INVOICE_UPDATE_OPERATION_DEFINITION_ID: assert_invoice_update_outcome,
    "ledger.preflight": assert_ledger_preflight_outcome,
    "ledger.entry-options": assert_ledger_entry_options_outcome,
    "ledger.rule.trial": assert_ledger_rule_trial_outcome,
    "ledger.invoice.duplicate": assert_ledger_invoice_duplicate_outcome,
    "ledger.invoice.match": assert_ledger_invoice_match_outcome,
    "ledger.split.check": assert_ledger_split_check_outcome,
    "ledger.staged.check": assert_ledger_staged_check_outcome,
    "ledger.known-values": assert_ledger_known_values_outcome,
    "ledger.list": assert_ledger_list_outcome,
    "ledger.history": assert_ledger_history_outcome,
    "ledger.view": assert_ledger_view_outcome,
    "ledger.track": assert_ledger_track_outcome,
    "ledger.sealed.read": assert_ledger_sealed_read_outcome,
    "ledger.participation": assert_ledger_participation_outcome,
    "ledger.participation.rebuild": assert_ledger_participation_rebuild_outcome,
    "ledger.review": assert_ledger_review_outcome,
}
