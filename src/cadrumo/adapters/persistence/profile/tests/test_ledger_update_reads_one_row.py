"""A ledger field update reads the row it edits and never the bucket's whole catalogue.

Loading the catalogue decrypts and re-validates every row of the bucket, so an
update that did so would cost more the more the ledger holds. The count is
taken on the real encrypted repository.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, override

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....application.ledger.action_ports import LedgerActionPorts
from .....application.ledger.manual_update import update_manual_transaction, update_manual_transaction_fields
from .....application.ledger.models import ManualLedgerTransactionCommand, ManualLedgerTransactionPatch
from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.models import Transaction, TransactionCatalogue
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..buckets import BucketEventHistoryRepository
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_BUCKET = "41414141-4141-4141-8141-414141414141"


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


class _CountingTransactionRepository(TransactionCatalogueRepository):
    """The real encrypted repository, counting whole-catalogue decrypts."""

    loads = 0

    @override
    def _load_catalogue(self, *args: Any, **kwargs: Any) -> TransactionCatalogue:
        self.loads += 1
        return super()._load_catalogue(*args, **kwargs)

    @override
    def iter_filed_pages(self, *args: Any, **kwargs: Any) -> Iterator[tuple[Transaction, ...]]:
        self.loads += 1
        return super().iter_filed_pages(*args, **kwargs)


type _Counted = tuple[_CountingTransactionRepository, str, LedgerActionPorts]


@pytest.fixture
def profile(tmp_path: Path) -> Iterator[TestRuntimeProfile]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as runtime:
        yield runtime


def _seed_command() -> ManualLedgerTransactionCommand:
    return ManualLedgerTransactionCommand(
        bucket_id=_BUCKET,
        booked_date=date(_anchor_year(), 2, 11),
        amount=Decimal("121.00"),
        direction=TransactionDirection.OUTGOING,
        description="material oficina",
        business_classification=BusinessClassification.BUSINESS,
        idempotency_key="loads-once",
    )


def _seed(
    profile: TestRuntimeProfile, repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation
) -> str:
    with ledger_ports_for_test(
        bucket_id=_BUCKET,
        objects=profile.repository,
        transaction_repository=repository,
        bucket_event_repository=BucketEventHistoryRepository(objects=profile.repository),
        work_unit_repository=WorkUnitCatalogueRepository(objects=profile.repository),
        calculation_repository=CalculationRevisionCatalogueRepository(objects=profile.repository),
    ) as ports:
        created = create_manual_transaction(
            _seed_command(),
            ports=ports,
            occurred_at=datetime(_anchor_year(), 2, 11, 8, 0, tzinfo=UTC),
            operation=operation,
        )
    return created.ref.transaction_id


@pytest.fixture
def counted(profile: TestRuntimeProfile) -> Iterator[_Counted]:
    repository = _CountingTransactionRepository(bucket_id=_BUCKET, objects=profile.repository)
    transaction_id = _seed(profile, repository, operation=pinned_operation_for_tests())
    with ledger_ports_for_test(
        bucket_id=_BUCKET,
        objects=profile.repository,
        transaction_repository=repository,
        bucket_event_repository=BucketEventHistoryRepository(objects=profile.repository),
        work_unit_repository=WorkUnitCatalogueRepository(objects=profile.repository),
        calculation_repository=CalculationRevisionCatalogueRepository(objects=profile.repository),
    ) as ports:
        repository.loads = 0
        yield repository, transaction_id, ports


def test_a_field_update_never_loads_the_catalogue(counted: _Counted) -> None:
    repository, transaction_id, ports = counted

    result = update_manual_transaction_fields(
        bucket_id=_BUCKET,
        transaction_id=transaction_id,
        patch=ManualLedgerTransactionPatch(group_label="Cierre 2025"),
        actor="operator",
        source_command="aeat app ledger update",
        ports=ports,
    )

    assert result.bucket_event_ids, "the update must actually write, or the count proves nothing"
    assert repository.loads == 0


def test_an_update_handed_no_snapshot_reads_its_row_alone(counted: _Counted) -> None:
    repository, transaction_id, ports = counted

    result = update_manual_transaction(
        transaction_id=transaction_id,
        command=_seed_command().model_copy(update={"notes": "revisado"}),
        ports=ports,
    )

    assert result.transaction.notes == "revisado"
    assert repository.loads == 0
