"""An ordinary catalogue read is one addressed snapshot, never a migration pass."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, override

import pytest
from sqlalchemy import update

from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.transactions import models as transaction_models
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.errors import LedgerStorageError, StoredTransactionDriftError
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction, TransactionCatalogue
from .....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from .....domain.transactions.repository import transaction_object_key
from ...storage.crypto.encrypted_columns import secure_object_key_digest
from ...storage.errors import EnvelopeVersionError
from ...storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.session import session_scope
from ...storage.sql.tables import secure_objects_table
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transactions import TransactionCatalogueRepository

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "34343434-3434-4343-8343-343434343434"


@pytest.fixture(autouse=True)
def _authority_operation() -> Iterator[PinnedAuthorityOperation]:
    """Transactions resolve their IVA vocabulary inside a caller-held operation."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _transaction(provider_id: str) -> Transaction:
    booked = date(2025, 2, 3)
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=provider_id,
                booked_date=booked,
                value_date=booked,
                amount=Decimal("42.00"),
                currency="EUR",
                counterparty="Snapshot Read SL",
                description=f"snapshot read {provider_id}",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="e" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.CSV,
                    ingested_at=datetime(2025, 2, 4, 9, 0, tzinfo=UTC),
                    provider_name="snapshot read provider",
                ),
                raw_fields={"Concepto": provider_id},
            ),
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
        },
    )


def _count(monkeypatch: pytest.MonkeyPatch, name: str) -> list[str]:
    calls: list[str] = []
    original: Callable[..., Any] = getattr(SecureObjectRepository, name)

    def counting(self: SecureObjectRepository, *args: Any, **kwargs: Any) -> Any:
        calls.append(name)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SecureObjectRepository, name, counting)
    return calls


def test_loading_current_rows_runs_no_migration_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _authority_operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        saved = TransactionCatalogue.from_transactions(
            [_transaction("row-1"), _transaction("row-2")], authority=_authority_operation
        )
        TransactionCatalogueRepository(bucket_id=profile.bucket_id).save(saved, operation=_authority_operation)
        migrations = _count(monkeypatch, "migrate_targets_atomically")
        version_scans = _count(monkeypatch, "peek_many_schema_versions")

        loaded = every_transaction(
            TransactionCatalogueRepository(bucket_id=profile.bucket_id), operation=_authority_operation
        )

    assert migrations == []
    assert version_scans == []
    assert sorted(loaded.transactions) == sorted(saved.transactions)


@pytest.mark.parametrize("fully_validated", (False, True))
def test_catalogue_order_does_not_depend_on_index_set_iteration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fully_validated: bool,
    _authority_operation: PinnedAuthorityOperation,
) -> None:
    """The same encrypted rows retain their canonical order across index permutations."""

    class IndexIds(set[str]):
        def __init__(self, order: tuple[str, ...]) -> None:
            super().__init__(order)
            self._iteration_order = order

        @override
        def __iter__(self) -> Iterator[str]:
            return iter(self._iteration_order)

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        saved = TransactionCatalogue.from_transactions(
            [_transaction(f"row-{index}") for index in range(3)], authority=_authority_operation
        )
        repository = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        repository.save(saved, operation=_authority_operation)
        expected = tuple(sorted(saved.transactions))
        observed: list[tuple[str, ...]] = []
        for order in (expected, tuple(reversed(expected))):
            index_ids = IndexIds(order)
            monkeypatch.setattr(repository, "_load_index_ids", lambda selected=index_ids, *, operation: selected)
            loaded = (
                every_transaction(repository, operation=_authority_operation, fully_validated=True)
                if fully_validated
                else every_transaction(repository, operation=_authority_operation)
            )
            observed.append(tuple(loaded.transactions))

    assert observed == [expected, expected]


def test_one_stale_row_still_refuses_the_whole_read(
    tmp_path: Path, _authority_operation: PinnedAuthorityOperation
) -> None:
    """TEETH: a row below the current schema is never read as if it were current."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        stale = _transaction("row-stale")
        TransactionCatalogueRepository(bucket_id=profile.bucket_id).save(
            TransactionCatalogue.from_transactions(
                [_transaction("row-current"), stale], authority=_authority_operation
            ),
            operation=_authority_operation,
        )
        stored_key = secure_object_key_digest(transaction_object_key(profile.bucket_id, stale.transaction_id))
        with session_scope(profile.repository.engine) as session:
            session.execute(
                update(secure_objects_table)
                .where(
                    secure_objects_table.c.namespace == TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                    secure_objects_table.c.object_key == stored_key,
                )
                .values(schema_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version - 1),
            )

        with pytest.raises(LedgerStorageError, match="explicit IVA authority migration before read"):
            every_transaction(
                TransactionCatalogueRepository(bucket_id=profile.bucket_id), operation=_authority_operation
            )


def test_the_explicit_revalidation_read_proves_every_stored_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _authority_operation: PinnedAuthorityOperation
) -> None:
    """An ordinary read trusts the store's binding for each row's id; the explicit re-validation re-derives it."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        TransactionCatalogueRepository(bucket_id=profile.bucket_id).save(
            TransactionCatalogue.from_transactions(
                [_transaction(f"row-{index}") for index in range(3)], authority=_authority_operation
            ),
            operation=_authority_operation,
        )
        derivations: list[str] = []
        derive = transaction_models.derive_transaction_id

        def counting(*args: Any, **kwargs: Any) -> str:
            derivations.append("derived")
            return derive(*args, **kwargs)

        monkeypatch.setattr(transaction_models, "derive_transaction_id", counting)
        every_transaction(TransactionCatalogueRepository(bucket_id=profile.bucket_id), operation=_authority_operation)
        ordinary = len(derivations)
        every_transaction(
            TransactionCatalogueRepository(bucket_id=profile.bucket_id),
            operation=_authority_operation,
            fully_validated=True,
        )

    assert ordinary == 0
    assert len(derivations) >= 3


def test_a_tampered_stored_row_is_refused_by_the_explicit_revalidation(
    tmp_path: Path, _authority_operation: PinnedAuthorityOperation
) -> None:
    """TEETH: a stored row whose body no longer derives its id fails the explicit re-validation read."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        target = _transaction("row-tampered")
        TransactionCatalogueRepository(bucket_id=profile.bucket_id).save(
            TransactionCatalogue.from_transactions(
                [_transaction("row-intact"), target], authority=_authority_operation
            ),
            operation=_authority_operation,
        )
        object_key = transaction_object_key(profile.bucket_id, target.transaction_id)
        record = profile.repository.load(
            TRANSACTION_CATALOGUE_NAMESPACE.namespace,
            object_key,
            expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
            max_supported_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
        )
        assert record is not None
        envelope = json.loads(record.payload.decode("utf-8"))
        envelope["payload"]["raw"]["description"] = "rewritten after the id was derived"
        profile.repository.save(
            namespace=TRANSACTION_CATALOGUE_NAMESPACE.namespace,
            object_key=object_key,
            classification=record.classification,
            schema_version=record.schema_version,
            written_at=record.written_at,
            payload=json.dumps(envelope).encode("utf-8"),
        )

        with pytest.raises(StoredTransactionDriftError):
            every_transaction(
                TransactionCatalogueRepository(bucket_id=profile.bucket_id),
                operation=_authority_operation,
                fully_validated=True,
            )


def _mark_row_stale(profile: Any, transaction: Transaction) -> None:
    stored_key = secure_object_key_digest(transaction_object_key(profile.bucket_id, transaction.transaction_id))
    with session_scope(profile.repository.engine) as session:
        session.execute(
            update(secure_objects_table)
            .where(
                secure_objects_table.c.namespace == TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                secure_objects_table.c.object_key == stored_key,
            )
            .values(schema_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version - 1),
        )


def test_the_iva_authority_migration_reads_no_row_of_a_current_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _authority_operation: PinnedAuthorityOperation
) -> None:
    """A ledger stored wholly under the current schema is answered by its version column, not by its rows."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        TransactionCatalogueRepository(bucket_id=profile.bucket_id).save(
            TransactionCatalogue.from_transactions(
                [_transaction(f"row-{index}") for index in range(3)], authority=_authority_operation
            ),
            operation=_authority_operation,
        )
        migrations = _count(monkeypatch, "migrate_targets_atomically")
        version_scans = _count(monkeypatch, "peek_many_schema_versions")
        row_reads = _count(monkeypatch, "load_many_current")

        register = TransactionCatalogueRepository(bucket_id=profile.bucket_id).migrate_iva_deduction_authority(
            asset_profile_id=profile.bucket_id, operation=_authority_operation
        )

    assert migrations == []
    assert version_scans == []
    assert row_reads == []
    assert register.records == ()


def test_one_stale_row_still_runs_the_iva_authority_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _authority_operation: PinnedAuthorityOperation
) -> None:
    """TEETH: a row below the current schema reaches the whole-ledger migration exactly as before."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        stale = _transaction("row-stale")
        TransactionCatalogueRepository(bucket_id=profile.bucket_id).save(
            TransactionCatalogue.from_transactions(
                [_transaction("row-current"), stale], authority=_authority_operation
            ),
            operation=_authority_operation,
        )
        _mark_row_stale(profile, stale)
        migrations = _count(monkeypatch, "migrate_targets_atomically")

        # The stored version has no upgrade path, so the migration refuses the row it was asked to upgrade.
        with pytest.raises(EnvelopeVersionError):
            TransactionCatalogueRepository(bucket_id=profile.bucket_id).migrate_iva_deduction_authority(
                asset_profile_id=profile.bucket_id, operation=_authority_operation
            )

    assert migrations == ["migrate_targets_atomically"]
