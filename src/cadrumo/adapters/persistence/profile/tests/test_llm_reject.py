"""Real-behaviour tests for the audit-trailed LLM reject terminal.

Rejecting an LLM suggestion is the fourth decision terminal (after approve =
apply and update = manual override). It records *what* the model proposed plus
the operator's reason as a ``ledger.transaction.llm_suggestion.rejected`` bucket
event and **mutates nothing** — the row stays unclassified. Exercised against
real SQLite persistence in an isolated profile, no mocks.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger.llm_classification import reject_llm_suggestion
from cadrumo.application.ledger.llm_classification_ports import (
    LLMSaturatedSuggestion,
    LLMSuggestionRejectionResult,
)
from cadrumo.application.ledger.llm_review_workflow import (
    LlmReviewDecision,
    LlmReviewInvocationOrigin,
    execute_reviewed_decision,
)
from cadrumo.domain.buckets.event import BucketEvent, BucketEventType
from cadrumo.domain.categories.spending_category import SpendingCategory
from cadrumo.domain.iva.schema import IvaCategory
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.errors import TransactionNotFoundError
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.ledger_walk import every_transaction
from .llm_suggestion_support import classification_suggestion

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_NOW = datetime(2026, 5, 4, 9, 30, tzinfo=UTC)
_BUCKET = "289258a6-d3b8-4261-9d44-6ed6657c6ea0"  # was 'bucket-reject'
_UNKNOWN_TRANSACTION_ID = "f" * 64


@pytest.fixture
def repositories(
    tmp_path: Path,
) -> Iterator[tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository]]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        objects = profile.repository
        yield (
            TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects),
            BucketEventHistoryRepository(objects=objects),
            objects,
        )


def _seed_parent(
    repository: TransactionCatalogueRepository,
    *,
    amount: Decimal = Decimal("121.00"),
    operation: PinnedAuthorityOperation,
) -> str:
    raw = RawTransaction(
        provider_transaction_id="row-reject",
        booked_date=date(2026, 5, 1),
        value_date=date(2026, 5, 1),
        amount=amount,
        currency="EUR",
        counterparty="Proveedor SL",
        description="supplier invoice",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=_NOW,
            provider_name="csv",
        ),
        raw_fields={"Concepto": "supplier invoice"},
    )
    tx = Transaction.model_validate(
        {"raw": raw, "direction": TransactionDirection.OUTGOING, "group_label": None, "source_jurisdiction": "ES"},
    )
    repository.save(TransactionCatalogue.from_transactions([tx], authority=operation), operation=operation)
    return tx.transaction_id


def _rejection_events(events: BucketEventHistoryRepository) -> tuple[BucketEvent, ...]:
    return events.load().for_bucket(
        _BUCKET,
        event_types=(BucketEventType.LEDGER_TRANSACTION_LLM_SUGGESTION_REJECTED,),
    )


def test_reject_records_event_and_does_not_mutate(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
) -> None:
    repository, events, _objects = repositories
    tx_id = _seed_parent(repository, operation=pinned_operation_for_tests())

    result = reject_llm_suggestion(
        classification_suggestion(tx_id),
        bucket_id=_BUCKET,
        reason="wrong category, this is personal",
        source_command="aeat app ledger classify --llm --reject",
        transaction_repository=repository,
        bucket_event_repository=events,
        occurred_at=_NOW,
        operation=pinned_operation_for_tests(),
    )

    assert isinstance(result, LLMSuggestionRejectionResult)
    assert result.suggestion_kind == "classification"
    assert result.provenance == "llm:claude:test-model"

    # The transaction is UNCHANGED: still unclassified, still active.
    txn = every_transaction(repository, operation=pinned_operation_for_tests()).get(tx_id)
    assert txn is not None
    assert txn.business_classification is BusinessClassification.NOT_YET_PROCESSED
    assert txn.lifecycle_state is TransactionLifecycleState.ACTIVE

    # The rejection rides the bucket-event history with the captured proposal + reason.
    recorded = _rejection_events(events)
    assert len(recorded) == 1
    payload = recorded[0].payload
    assert payload["suggestion_kind"] == "classification"
    assert payload["classification"] == BusinessClassification.BUSINESS.value
    assert payload["category"] == SpendingCategory.from_registry("material_oficina").value
    assert payload["operator_reason"] == "wrong category, this is personal"
    assert payload["mutation_kind"] == "llm_suggestion_rejected"


def test_reject_saturated_suggestion_captures_iva_category(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
) -> None:
    repository, events, _objects = repositories
    tx_id = _seed_parent(repository, operation=pinned_operation_for_tests())
    saturated = LLMSaturatedSuggestion(
        transaction_id=tx_id,
        provenance="llm:claude:test-model",
        classification=BusinessClassification.BUSINESS,
        category=SpendingCategory.from_registry("material_oficina"),
        confidence=Decimal("0.8"),
        reason="domestic purchase",
        iva_category=IvaCategory("domestic_general"),
    )

    reject_llm_suggestion(
        saturated,
        bucket_id=_BUCKET,
        reason="rate looks wrong",
        source_command="aeat app ledger classify --llm --reject",
        transaction_repository=repository,
        bucket_event_repository=events,
        occurred_at=_NOW,
        operation=pinned_operation_for_tests(),
    )

    payload = _rejection_events(events)[0].payload
    assert payload["iva_category"] == IvaCategory("domestic_general").value


def test_reject_unknown_transaction_raises(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
) -> None:
    repository, events, _objects = repositories
    with pytest.raises(TransactionNotFoundError):
        reject_llm_suggestion(
            classification_suggestion(_UNKNOWN_TRANSACTION_ID),
            bucket_id=_BUCKET,
            source_command="aeat app ledger classify --llm --reject",
            transaction_repository=repository,
            bucket_event_repository=events,
            operation=pinned_operation_for_tests(),
        )


def test_reject_via_workflow_matches_the_direct_primitive_default(
    repositories: tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, SecureObjectRepository],
) -> None:
    # CLI-route parity for reject: the post-cutover workflow route (origin
    # CLASSIFY_LLM_REJECT) persists the SAME durable source_command the
    # pre-cutover direct reject_llm_suggestion default produced — proving the
    # cutover did not drift the audit label. Two independent code paths, one
    # bucket, compared against each other (not a hardcoded copy).
    repository, events, objects = repositories
    tx_id = _seed_parent(repository, operation=pinned_operation_for_tests())

    reject_llm_suggestion(
        classification_suggestion(tx_id),
        bucket_id=_BUCKET,
        reason="direct primitive path",
        source_command="aeat app ledger classify --llm --reject",
        transaction_repository=repository,
        bucket_event_repository=events,
        occurred_at=_NOW,
        operation=pinned_operation_for_tests(),
    )
    with ledger_ports_for_test(
        bucket_id=_BUCKET,
        objects=objects,
        transaction_repository=repository,
        bucket_event_repository=events,
    ) as ports:
        execute_reviewed_decision(
            classification_suggestion(tx_id),
            origin=LlmReviewInvocationOrigin.CLASSIFY_LLM_REJECT,
            decision=LlmReviewDecision.REJECT,
            bucket_id=_BUCKET,
            reason="workflow-routed path",
            ports=ports,
            occurred_at=_NOW,
            operation=pinned_operation_for_tests(),
        )

    recorded = _rejection_events(events)
    assert len(recorded) == 2
    labels = {event.payload["source_command"] for event in recorded}
    assert labels == {"aeat app ledger classify --llm --reject"}
    assert labels == {LlmReviewInvocationOrigin.CLASSIFY_LLM_REJECT.source_command}
