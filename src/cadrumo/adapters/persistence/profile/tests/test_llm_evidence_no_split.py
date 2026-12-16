"""No-split verdict tests for evidence-driven LLM split suggestions."""

from __future__ import annotations

from decimal import Decimal

import pytest

from .....application.ledger.llm_classification import apply_evidence_classification
from .....application.ledger.llm_evidence_split import apply_evidence_split, suggest_evidence_split
from .....core.config import load_settings
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.categories.spending_category import SpendingCategory
from .....domain.iva.schema import IvaCategory
from .....domain.transactions.enums import BusinessClassification, TransactionLifecycleState
from .....domain.transactions.errors import TransactionValidationError
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import TransactionCatalogue
from ...storage.sql.secure_objects import SecureObjectRepository
from ..buckets import BucketEventHistoryRepository
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test
from .llm_evidence_split_support import (
    BUCKET,
    NOW,
    seed_parent,
    single_line_proposal,
    split_subprocess_proposer,
    two_line_proposal,
)
from .llm_evidence_split_support import (
    repositories as repositories,
)
from .llm_no_evidence_ports_support import NO_EVIDENCE_LLM_PORTS

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

__all__ = ["repositories"]


def _suggest_single_line_split(repository: TransactionCatalogueRepository, tx_id: str):
    """Ask the split proposer for its single-line (no split) answer on ``tx_id``."""
    with bundled_indexed_authority().operation() as operation:
        return suggest_evidence_split(
            bucket_id=BUCKET,
            transaction_id=tx_id,
            operation=operation,
            proposer=split_subprocess_proposer(response=single_line_proposal(), operation=operation),
            transaction_repository=repository,
            read_evidence=False,
            settings=load_settings(),
            ports=NO_EVIDENCE_LLM_PORTS,
        )


def test_single_child_suggestion_does_not_recommend_split(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    repository, _events, _objects = repositories
    tx_id = seed_parent(repository, amount=Decimal("121.00"), operation=operation)

    suggestion = _suggest_single_line_split(repository, tx_id)

    assert suggestion.recommends_split is False
    assert len(suggestion.children) == 1
    assert suggestion.children[0].amount == Decimal("121.00")
    assert suggestion.children[0].iva_rate == Decimal("0.21")


def test_apply_evidence_split_refuses_a_no_split_verdict(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    repository, events, objects = repositories
    tx_id = seed_parent(repository, amount=Decimal("121.00"), operation=operation)
    suggestion = _suggest_single_line_split(repository, tx_id)
    with (
        ledger_ports_for_test(
            bucket_id=BUCKET,
            objects=objects,
            transaction_repository=repository,
            bucket_event_repository=events,
        ) as ports,
        pytest.raises(TransactionValidationError, match="no-split verdict"),
    ):
        apply_evidence_split(
            suggestion,
            bucket_id=BUCKET,
            source_command="aeat app ledger split --llm --apply",
            ports=ports,
            occurred_at=NOW,
            operation=operation,
        )


def test_apply_evidence_classification_writes_in_place_from_the_lone_child(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    repository, events, objects = repositories
    tx_id = seed_parent(repository, amount=Decimal("121.00"), operation=operation)
    suggestion = _suggest_single_line_split(repository, tx_id)

    with ledger_ports_for_test(
        bucket_id=BUCKET,
        objects=objects,
        transaction_repository=repository,
        bucket_event_repository=events,
    ) as ports:
        result = apply_evidence_classification(
            suggestion,
            bucket_id=BUCKET,
            source_command="aeat app ledger classify --read-evidence --auto-split --apply",
            ports=ports,
            occurred_at=NOW,
            operation=operation,
        )

    catalogue = every_transaction(repository, operation=operation)
    parent = catalogue.get(tx_id)
    assert parent is not None
    assert parent.lifecycle_state is TransactionLifecycleState.ACTIVE
    assert parent.business_classification is BusinessClassification.BUSINESS
    assert parent.category_id == SpendingCategory.from_registry("material_oficina").value
    assert parent.iva_category == IvaCategory("domestic_general")
    assert parent.iva_rate == Decimal("0.21")
    assert parent.taxable_base is not None and parent.iva_amount is not None
    assert parent.taxable_base + parent.iva_amount == Decimal("121.00")
    assert result.transaction.classified_by == "llm:claude:test-model"


def test_apply_evidence_classification_refuses_a_multi_child_split(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    repository, events, objects = repositories
    tx_id = seed_parent(repository, amount=Decimal("121.00"), operation=operation)
    with bundled_indexed_authority().operation() as operation:
        suggestion = suggest_evidence_split(
            bucket_id=BUCKET,
            transaction_id=tx_id,
            operation=operation,
            proposer=split_subprocess_proposer(response=two_line_proposal(), operation=operation),
            transaction_repository=repository,
            read_evidence=False,
            settings=load_settings(),
            ports=NO_EVIDENCE_LLM_PORTS,
        )
    with (
        ledger_ports_for_test(
            bucket_id=BUCKET,
            objects=objects,
            transaction_repository=repository,
            bucket_event_repository=events,
        ) as ports,
        pytest.raises(TransactionValidationError, match="recommends a split"),
    ):
        apply_evidence_classification(
            suggestion,
            bucket_id=BUCKET,
            source_command="aeat app ledger classify --read-evidence --auto-split --apply",
            ports=ports,
            operation=operation,
        )


def test_no_split_reviewed_classification_refuses_stale_parent_and_preserves_encrypted_row(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """The lone-child apply cannot replace a row edited after evidence review."""
    repository, events, objects = repositories
    tx_id = seed_parent(repository, amount=Decimal("121.00"), operation=operation)
    reviewed = every_transaction(repository, operation=operation).get(tx_id)
    assert reviewed is not None
    suggestion = suggest_evidence_split(
        bucket_id=BUCKET,
        transaction_id=tx_id,
        operation=operation,
        proposer=split_subprocess_proposer(response=single_line_proposal(), operation=operation),
        transaction_repository=repository,
        read_evidence=False,
        settings=load_settings(),
        ports=NO_EVIDENCE_LLM_PORTS,
    )
    newer = reviewed.model_copy(update={"notes": "newer evidence-review row"})
    repository.save(TransactionCatalogue.from_transactions([newer], authority=operation), operation=operation)
    before_events = events.load()
    with (
        ledger_ports_for_test(
            bucket_id=BUCKET,
            objects=objects,
            transaction_repository=repository,
            bucket_event_repository=events,
        ) as ports,
        pytest.raises(TransactionValidationError, match="changed since it was"),
    ):
        apply_evidence_classification(
            suggestion,
            bucket_id=BUCKET,
            source_command="aeat app ledger classify --read-evidence --auto-split --apply",
            ports=ports,
            occurred_at=NOW,
            expected_current=reviewed,
            operation=operation,
        )
    stored = every_transaction(repository, operation=operation)
    assert stored.get(tx_id) == newer
    assert tuple(stored.values()) == (newer,)
    assert newer.lifecycle_state is TransactionLifecycleState.ACTIVE
    assert events.load() == before_events
