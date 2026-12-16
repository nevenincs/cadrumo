"""Split-suggestion rejection tests for ledger LLM decisions."""

from __future__ import annotations

from decimal import Decimal

import pytest

from .....application.ledger.llm_classification import reject_llm_suggestion
from .....application.ledger.llm_classification_ports import LLMClassificationSuggestion
from .....application.ledger.llm_evidence_split import apply_evidence_split, suggest_evidence_split
from .....core.config import load_settings
from .....domain.buckets.event import BucketEventType
from .....domain.calculations.registry.authority import (
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from .....domain.categories.spending_category import SpendingCategory
from .....domain.transactions.enums import BusinessClassification, TransactionLifecycleState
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
    split_subprocess_proposer,
    two_line_proposal,
)
from .llm_evidence_split_support import repositories as repositories
from .llm_no_evidence_ports_support import NO_EVIDENCE_LLM_PORTS

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]
__all__ = ["repositories"]


def _classification_suggestion(tx_id: str) -> LLMClassificationSuggestion:
    return LLMClassificationSuggestion(
        transaction_id=tx_id,
        provenance="llm:claude:test-model",
        classification=BusinessClassification.BUSINESS,
        category=SpendingCategory.from_registry("material_oficina"),
        confidence=Decimal("0.9"),
        reason="looks like office supplies",
    )


def test_reject_split_suggestion_records_kind_split(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        repository, events, _objects = repositories
        tx_id = seed_parent(repository, operation=_authority_operation_for_test)
        suggestion = suggest_evidence_split(
            bucket_id=BUCKET,
            transaction_id=tx_id,
            proposer=split_subprocess_proposer(response=two_line_proposal(), operation=operation),
            transaction_repository=repository,
            read_evidence=False,
            operation=_authority_operation_for_test,
            settings=load_settings(),
            ports=NO_EVIDENCE_LLM_PORTS,
        )

        result = reject_llm_suggestion(
            suggestion,
            bucket_id=BUCKET,
            reason="do not split this",
            source_command="aeat app ledger classify --llm --reject",
            transaction_repository=repository,
            bucket_event_repository=events,
            occurred_at=NOW,
            operation=_authority_operation_for_test,
        )

        assert result.suggestion_kind == "split"
        recorded = events.load().for_bucket(
            BUCKET,
            event_types=(BucketEventType.LEDGER_TRANSACTION_LLM_SUGGESTION_REJECTED,),
        )
        payload = recorded[0].payload
        assert payload["suggestion_kind"] == "split"
        assert payload["child_count"] == "2"
        txn = every_transaction(repository, operation=_authority_operation_for_test).get(tx_id)
        assert txn is not None
        assert txn.lifecycle_state is TransactionLifecycleState.ACTIVE


def test_reject_non_active_transaction_raises(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        repository, events, _objects = repositories
        tx_id = seed_parent(repository, amount=Decimal("121.00"), operation=_authority_operation_for_test)
        suggestion = suggest_evidence_split(
            bucket_id=BUCKET,
            transaction_id=tx_id,
            proposer=split_subprocess_proposer(response=two_line_proposal(), operation=operation),
            transaction_repository=repository,
            read_evidence=False,
            operation=_authority_operation_for_test,
            settings=load_settings(),
            ports=NO_EVIDENCE_LLM_PORTS,
        )
        with ledger_ports_for_test(
            bucket_id=BUCKET,
            objects=_objects,
            transaction_repository=repository,
            bucket_event_repository=events,
        ) as ports:
            apply_evidence_split(
                suggestion,
                bucket_id=BUCKET,
                source_command="aeat app ledger split --llm --apply",
                ports=ports,
                operation=_authority_operation_for_test,
            )

        with pytest.raises(TransactionValidationError, match="active"):
            reject_llm_suggestion(
                _classification_suggestion(tx_id),
                bucket_id=BUCKET,
                source_command="aeat app ledger classify --llm --reject",
                transaction_repository=repository,
                bucket_event_repository=events,
                operation=_authority_operation_for_test,
            )
