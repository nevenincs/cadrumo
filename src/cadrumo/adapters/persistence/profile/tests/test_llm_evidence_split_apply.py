"""Apply-path tests for evidence-driven LLM split suggestions."""

from __future__ import annotations

from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....application.ledger.actions_split_merge import split_transaction_with_classified_children
from .....application.ledger.llm_classification_ports import LLMSplitApplyResult
from .....application.ledger.llm_evidence_split import apply_evidence_split, suggest_evidence_split
from .....application.ledger.models import ManualLedgerTransactionPatch, SplitChildCommand
from .....core.config import load_settings
from .....core.iva_deduction_fact import IvaDeductionFactKind
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.iva.schema import IvaCategory
from .....domain.transactions.enums import BusinessClassification, SplitRole, TransactionLifecycleState
from .....domain.transactions.errors import TransactionValidationError
from .....domain.transactions.ledger_walk import every_transaction
from ...storage.sql.secure_objects import SecureObjectRepository
from ..buckets import BucketEventHistoryRepository
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test
from .llm_evidence_split_support import (
    BUCKET,
    NOW,
    seed_parent,
    seed_received_invoice,
    split_subprocess_proposer,
    two_line_proposal,
)
from .llm_evidence_split_support import repositories as repositories
from .llm_no_evidence_ports_support import NO_EVIDENCE_LLM_PORTS

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]
__all__ = ["repositories"]


def _suggest_two_line_split(repository: TransactionCatalogueRepository, tx_id: str):
    """Ask the split proposer for its two-line answer on ``tx_id``."""
    with bundled_indexed_authority().operation() as operation:
        return suggest_evidence_split(
            bucket_id=BUCKET,
            transaction_id=tx_id,
            operation=operation,
            proposer=split_subprocess_proposer(response=two_line_proposal(), operation=operation),
            transaction_repository=repository,
            read_evidence=False,
            settings=load_settings(),
            ports=NO_EVIDENCE_LLM_PORTS,
        )


def _apply_split(
    suggestion,
    repository: TransactionCatalogueRepository,
    events: BucketEventHistoryRepository,
    objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
):
    with ledger_ports_for_test(
        bucket_id=BUCKET,
        objects=objects,
        transaction_repository=repository,
        bucket_event_repository=events,
    ) as ports:
        return apply_evidence_split(
            suggestion,
            bucket_id=BUCKET,
            source_command="aeat app ledger split --llm --apply",
            ports=ports,
            occurred_at=NOW,
            operation=operation,
        )


def _suggest_and_apply_two_line_split(
    repository: TransactionCatalogueRepository,
    events: BucketEventHistoryRepository,
    objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
):
    """Seed an invoice-backed parent, suggest the two-line split and apply it; return the evidence id, parent id and result."""
    evidence_id = seed_received_invoice(objects, operation=operation)
    tx_id = seed_parent(repository, evidence_id=evidence_id, operation=operation)

    suggestion = _suggest_two_line_split(repository, tx_id)
    result = _apply_split(suggestion, repository, events, objects, operation=operation)
    return evidence_id, tx_id, result


def test_apply_splits_parent_and_classifies_children(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    repository, events, _objects = repositories
    gross = Decimal("121.00")
    tx_id = seed_parent(repository, amount=gross, operation=operation)

    suggestion = _suggest_two_line_split(repository, tx_id)
    result = _apply_split(suggestion, repository, events, _objects, operation=operation)

    assert isinstance(result, LLMSplitApplyResult)
    assert result.classified_child_count == 2
    assert len(result.child_transaction_ids) == 2

    catalogue = every_transaction(repository, operation=operation)
    parent = catalogue.get(tx_id)
    assert parent is not None
    assert parent.lifecycle_state is TransactionLifecycleState.SPLIT

    persisted_sum = Decimal("0")
    for child_id in result.child_transaction_ids:
        child = catalogue.get(child_id)
        assert child is not None
        assert child.lifecycle_state is TransactionLifecycleState.ACTIVE
        assert child.business_classification is BusinessClassification.BUSINESS
        assert child.iva_category == IvaCategory("domestic_general")
        assert child.iva_rate == Decimal("0.21")
        assert child.classified_by == "llm:claude:test-model"
        assert child.taxable_base is not None and child.iva_amount is not None
        assert child.taxable_base + child.iva_amount == child.raw.amount
        persisted_sum += child.raw.amount
    assert persisted_sum == gross


def test_apply_links_parent_invoice_evidence_to_each_child(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    repository, events, objects = repositories
    evidence_id, _tx_id, result = _suggest_and_apply_two_line_split(repository, events, objects, operation=operation)

    catalogue = every_transaction(repository, operation=operation)
    for child_id in result.child_transaction_ids:
        child = catalogue.get(child_id)
        assert child is not None
        assert child.purchase_invoice_evidence_id == evidence_id


def test_apply_child_numbers_are_registry_derived_not_model(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    repository, events, _objects = repositories
    tx_id = seed_parent(repository, amount=Decimal("242.00"), operation=operation)

    suggestion = _suggest_two_line_split(repository, tx_id)
    result = _apply_split(suggestion, repository, events, _objects, operation=operation)

    catalogue = every_transaction(repository, operation=operation)
    children = []
    for child_id in result.child_transaction_ids:
        child = catalogue.get(child_id)
        assert child is not None
        children.append(child)
    assert sorted(child.raw.amount for child in children) == [Decimal("96.80"), Decimal("145.20")]
    for child in children:
        assert child.iva_rate == Decimal("0.21")


def test_split_children_retain_lineage_and_evidence_provenance(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    # The atomic writer persists classification AND split lineage AND inherited
    # evidence provenance for every child in one transaction: no child is left
    # split-but-unclassified or lineage-less.
    repository, events, objects = repositories
    evidence_id, tx_id, result = _suggest_and_apply_two_line_split(repository, events, objects, operation=operation)

    catalogue = every_transaction(repository, operation=operation)
    parent = catalogue.get(tx_id)
    assert parent is not None
    assert parent.lifecycle_state is TransactionLifecycleState.SPLIT
    assert parent.split_lineage is not None
    assert parent.split_lineage.role is SplitRole.PARENT
    for child_id in result.child_transaction_ids:
        child = catalogue.get(child_id)
        assert child is not None
        assert child.business_classification is BusinessClassification.BUSINESS
        assert child.split_lineage is not None
        assert child.split_lineage.role is SplitRole.CHILD
        assert child.split_lineage.split_group_id == result.split_group_id
        assert tx_id in child.split_lineage.sibling_transaction_ids
        assert child.purchase_invoice_evidence_id == evidence_id
        provenance_ids = {entry.evidence_id for entry in child.evidence_provenance}
        assert evidence_id in provenance_ids


def test_split_children_keep_the_parents_deduction_kind(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Each part is still the purchase the kind describes; without it the 303 drops the part's deduction."""
    repository, events, objects = repositories
    evidence_id = seed_received_invoice(objects, operation=operation)
    kind = IvaDeductionFactKind.from_registry("domestic_current")
    tx_id = seed_parent(repository, evidence_id=evidence_id, deduction_fact_kind=kind, operation=operation)

    result = _apply_split(_suggest_two_line_split(repository, tx_id), repository, events, objects, operation=operation)

    catalogue = every_transaction(repository, operation=operation)
    for child_id in result.child_transaction_ids:
        child = catalogue.get(child_id)
        assert child is not None
        assert child.deduction_fact_kind == kind


def test_split_child_evidence_failure_leaves_everything_unchanged(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    # A parent carrying an evidence id whose record does not exist forces the
    # per-child evidence validation to fail during the atomic build. Because the
    # single save never runs, the parent stays ACTIVE, no child is persisted, and
    # the event history is unchanged.
    repository, events, _objects = repositories
    tx_id = seed_parent(repository, evidence_id="nonexistent-evidence-record", operation=operation)
    events_before = dict(events.load().events)

    suggestion = _suggest_two_line_split(repository, tx_id)

    with (
        pytest.raises(TransactionValidationError),
        ledger_ports_for_test(
            bucket_id=BUCKET,
            objects=_objects,
            transaction_repository=repository,
            bucket_event_repository=events,
        ) as ports,
    ):
        apply_evidence_split(
            suggestion,
            bucket_id=BUCKET,
            source_command="aeat app ledger split --llm --apply",
            ports=ports,
            occurred_at=NOW,
            operation=operation,
        )

    catalogue = every_transaction(repository, operation=operation)
    parent = catalogue.get(tx_id)
    assert parent is not None
    assert parent.lifecycle_state is TransactionLifecycleState.ACTIVE
    assert parent.split_lineage is None
    # Only the parent row exists: no split children were persisted.
    assert tuple(catalogue.transactions) == (tx_id,)
    assert events.load().events == events_before


def test_split_child_classification_that_changes_raw_id_is_refused(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
) -> None:
    # A per-child classification patch that alters a raw movement field (here the
    # amount) would re-address the child under a new content-addressed id while
    # its siblings, lineage, and the result still name the stale id. The atomic
    # writer must refuse before persisting anything.
    repository, events, _objects = repositories
    tx_id = seed_parent(repository, amount=Decimal("121.00"), operation=pinned_operation_for_tests())
    children = (
        SplitChildCommand(amount=Decimal("72.60"), description="child a"),
        SplitChildCommand(amount=Decimal("48.40"), description="child b"),
    )
    classifications = (
        ManualLedgerTransactionPatch(business_classification=BusinessClassification.BUSINESS),
        ManualLedgerTransactionPatch(
            business_classification=BusinessClassification.BUSINESS,
            amount=Decimal("40.00"),
        ),
    )

    with (
        pytest.raises(TransactionValidationError, match="transaction id"),
        ledger_ports_for_test(
            bucket_id=BUCKET,
            objects=_objects,
            transaction_repository=repository,
            bucket_event_repository=events,
        ) as ports,
    ):
        split_transaction_with_classified_children(
            bucket_id=BUCKET,
            transaction_id=tx_id,
            children=children,
            child_classifications=classifications,
            classified_by="llm:test-model",
            actor="operator",
            source_command="aeat app ledger split --llm --apply",
            ports=ports,
            occurred_at=NOW,
        )

    catalogue = every_transaction(repository, operation=pinned_operation_for_tests())
    parent = catalogue.get(tx_id)
    assert parent is not None
    assert parent.lifecycle_state is TransactionLifecycleState.ACTIVE
    assert tuple(catalogue.transactions) == (tx_id,)
