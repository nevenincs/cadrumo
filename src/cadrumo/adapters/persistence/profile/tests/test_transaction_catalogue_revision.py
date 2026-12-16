"""The transaction catalogue revision changes with every stored change and never lies.

A capture that reuses ledger work keys it on this revision, so a revision that
stayed equal across a real change would serve stale data. Every case writes
through the real encrypted store; the revision is read without decrypting rows.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Connection

from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from cadrumo.adapters.persistence.storage.sql.secure_object_records import SecureObjectDeletion
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger.persistence_ports import LedgerPersistenceConflictError
from cadrumo.core.aggregation import BindingSourceKind
from cadrumo.core.secure_object_write import SecureObjectRevisionAssertion, SecureObjectWrite
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from cadrumo.domain.transactions.repository import transaction_object_key

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.transactions.ledger_walk import every_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "33333333-3333-4333-8333-333333333333"


def _transaction(provider_id: str, *, description: str = "ledger row") -> Transaction:
    booked = date(2026, 4, 5)
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=booked,
        value_date=booked,
        amount=Decimal("121.00"),
        currency="EUR",
        counterparty="Proveedor",
        description=f"{description} {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(2026, 4, 6, 12, 0, tzinfo=UTC),
            provider_name="manual-ledger",
        ),
        raw_fields={"source_kind": BindingSourceKind.LEDGER_TRANSACTION.value},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "business_pct": None,
            "category_id": None,
            "taxable_base": Decimal("100.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("21.00"),
            "iva_category": None,
            "counterparty_country": None,
            "counterparty_identification_state": None,
            "irpf_category": None,
            "usage_ratio_id": None,
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": datetime(2026, 4, 6, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def _catalogue(*transactions: Transaction, authority: GovernedFactSource) -> TransactionCatalogue:
    return TransactionCatalogue.from_transactions(transactions, authority=authority)


@pytest.mark.usefixtures("operation")
def test_the_revision_follows_every_stored_change(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        reader = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        writer = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        first, second = _transaction("row-1"), _transaction("row-2")

        empty = reader.load_revision()
        writer.save(_catalogue(first, authority=operation), operation=operation)
        one_row = reader.load_revision()
        writer.save(_catalogue(first, authority=operation), operation=operation)
        unchanged = reader.load_revision()
        writer.save(_catalogue(first, second, authority=operation), operation=operation)
        added = reader.load_revision()
        edited_first = first.model_copy(update={"group_label": "edited", "modified_at": datetime.now(UTC)})
        writer.save(_catalogue(edited_first, second, authority=operation), operation=operation)
        edited = reader.load_revision()
        writer.save(_catalogue(edited_first, authority=operation), operation=operation)
        deleted = reader.load_revision()

    states = [empty, one_row, added, edited, deleted]
    assert None not in states
    assert len(set(states)) == len(states), "every stored change must move the revision"
    assert unchanged == one_row, "rewriting identical content is not a change"


@pytest.mark.usefixtures("operation")
def test_a_row_removed_under_its_index_entry_moves_the_revision(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        first, second = _transaction("row-a"), _transaction("row-b")
        repository.save(_catalogue(first, second, authority=operation), operation=operation)
        before = repository.load_revision()
        objects = profile.repository
        assert objects.delete(
            TRANSACTION_CATALOGUE_NAMESPACE.namespace,
            transaction_object_key(profile.bucket_id, second.transaction_id),
        )

        after = repository.load_revision()

    assert after != before, "a row that is gone must not leave the revision of the catalogue that held it"


@pytest.mark.usefixtures("operation")
def test_full_snapshot_cas_assertions_catch_a_row_change_at_batch_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        repository = TransactionCatalogueRepository(bucket_id=profile.bucket_id, objects=objects)
        parent, other = _transaction("split-parent"), _transaction("unrelated-row")
        repository.save(_catalogue(parent, other, authority=operation), operation=operation)
        snapshot, expected_revision = repository.load_revisioned(operation=operation)
        current_parent = snapshot.get(parent.transaction_id)
        current_other = snapshot.get(other.transaction_id)
        assert current_parent is not None and current_other is not None
        operation_parent = current_parent.model_copy(
            update={"notes": "stale full-catalogue operation", "modified_at": datetime.now(UTC)},
        )
        operation_catalogue = _catalogue(operation_parent, current_other, authority=operation)
        concurrent_other = current_other.model_copy(
            update={"notes": "concurrent unrelated writer", "modified_at": datetime.now(UTC)},
        )
        concurrent_catalogue = _catalogue(current_parent, concurrent_other, authority=operation)

        original_apply_batch = objects.apply_batch
        race_triggered = False

        def race_before_asserted_batch(
            writes: tuple[SecureObjectWrite, ...],
            deletions: tuple[SecureObjectDeletion, ...] = (),
            *,
            assertions: tuple[SecureObjectRevisionAssertion, ...] = (),
            update_routing: Callable[[Connection], None] | None = None,
        ) -> None:
            nonlocal race_triggered
            if assertions and not race_triggered:
                race_triggered = True
                repository.save(concurrent_catalogue, operation=operation)
            original_apply_batch(writes, deletions, assertions=assertions, update_routing=update_routing)

        monkeypatch.setattr(objects, "apply_batch", race_before_asserted_batch)
        with pytest.raises(LedgerPersistenceConflictError):
            repository.save_if_revision_with_secure_object_writes(
                operation_catalogue, expected_revision_id=expected_revision, extra_writes=(), operation=operation
            )

        saved = every_transaction(repository, operation=operation)
        saved_parent = saved.get(parent.transaction_id)
        saved_other = saved.get(other.transaction_id)

    assert race_triggered
    assert saved_parent is not None
    assert saved_parent.notes == current_parent.notes
    assert saved_other is not None
    assert saved_other.notes == "concurrent unrelated writer"
