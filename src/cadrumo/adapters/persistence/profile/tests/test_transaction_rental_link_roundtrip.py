"""The rental link fields persist through the encrypted transaction store and load back unchanged."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import TransactionCatalogue
from .....domain.transactions.tests.rental_link_rows import rental_row
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transactions import TransactionCatalogueRepository

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "18181818-1818-4181-8181-181818181818"


@pytest.fixture(autouse=True)
def _authority_operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def test_rental_links_round_trip_through_the_store(
    tmp_path: Path, _authority_operation: PinnedAuthorityOperation
) -> None:
    rows = (
        rental_row(provider_id="income", arrendamiento_ref="lease-1"),
        rental_row(provider_id="expense", inmueble_ref="finca-1", gasto_capital_inmobiliario="comunidad"),
        rental_row(provider_id="plain"),
    )
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=profile.bucket_id, objects=profile.repository)
        repository.save(
            TransactionCatalogue.from_transactions(rows, authority=_authority_operation), operation=_authority_operation
        )

        authenticated = every_transaction(
            TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository),
            operation=_authority_operation,
        )
        full = every_transaction(
            TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository),
            operation=_authority_operation,
            fully_validated=True,
        )

    for loaded in (authenticated, full):
        by_id = {row.transaction_id: row for row in loaded.transactions.values()}
        for saved in rows:
            restored = by_id[saved.transaction_id]
            assert restored == saved
            assert restored.arrendamiento_ref == saved.arrendamiento_ref
            assert restored.inmueble_ref == saved.inmueble_ref
            assert restored.gasto_capital_inmobiliario == saved.gasto_capital_inmobiliario
    expense = next(row for row in full.transactions.values() if row.inmueble_ref is not None)
    assert str(expense.gasto_capital_inmobiliario) == "comunidad"
