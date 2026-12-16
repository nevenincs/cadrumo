"""The evidence a movement holds is found by key, without reading the ledger.

A review of stored evidence asks which evidence and attachment ids some
movement already holds. These tests store real encrypted rows and ask the
real repository: the answer names exactly the held ids, costs the same
statements for one id as for many, follows a row that drops its attachment,
and is refused for rows stored before rows carried the lookup until their
store is adopted.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, event

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.models import Transaction, TransactionCatalogue
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.tables import secure_object_route_table
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..store_upgrade import ProfileStoreNeedsUpgradeError
from ..transactions import TransactionCatalogueRepository
from .test_transaction_date_index import dated_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_BUCKET = "55555555-5555-4555-8555-555555555555"
_ROWS = 40


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _attachment(index: int) -> str:
    return f"{index:064x}"


def _rows() -> tuple[Transaction, ...]:
    rows = []
    for index in range(_ROWS):
        row = dated_transaction(
            provider_id=f"evidence-row-{index}",
            filing_date=date(_anchor_year(), 1 + index % 12, 1 + index % 27),
            amount=Decimal("10.00") + index,
            description=f"synthetic row holding evidence {index}",
        )
        held = (_attachment(index), _attachment(1000 + index)) if index % 2 == 0 else ()
        rows.append(Transaction.model_validate({**row.model_dump(), "attachment_ids": held}))
    return tuple(rows)


def _admitted_ledger(
    objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> TransactionCatalogueRepository:
    """The ledger of a profile as its worker serves it: its stored layout adopted before its first operation."""
    ledger = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    ledger.adopt_stored_layout(operation=operation)
    return ledger


@contextmanager
def _statements(objects: SecureObjectRepository) -> Generator[list[str]]:
    seen: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        seen.append(statement.split(None, 1)[0].upper())

    event.listen(objects._engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(objects._engine, "before_cursor_execute", record)


def test_exactly_the_references_a_stored_movement_holds_are_found_in_the_same_statements_for_one_or_many(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        objects = profile.repository
        ledger = _admitted_ledger(objects, operation=authority_operation)
        ledger.save(
            TransactionCatalogue.from_transactions(_rows(), authority=authority_operation),
            operation=authority_operation,
        )
        held = {_attachment(index) for index in range(0, _ROWS, 2)} | {
            _attachment(1000 + index) for index in range(0, _ROWS, 2)
        }
        never_held = {_attachment(index) for index in range(1, _ROWS, 2)}

        ledger.evidence_references_held((_attachment(0),), operation=authority_operation)
        with _statements(objects) as one:
            assert ledger.evidence_references_held((_attachment(0),), operation=authority_operation) == {_attachment(0)}
        with _statements(objects) as many:
            assert ledger.evidence_references_held(held | never_held, operation=authority_operation) == held

        assert len(many) == len(one)
        assert ledger.evidence_references_held((), operation=authority_operation) == frozenset()


def test_a_row_stored_again_without_its_attachment_no_longer_holds_it(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        ledger = _admitted_ledger(profile.repository, operation=authority_operation)
        rows = _rows()
        ledger.save(
            TransactionCatalogue.from_transactions(rows, authority=authority_operation), operation=authority_operation
        )
        kept = Transaction.model_validate({**rows[0].model_dump(), "attachment_ids": (_attachment(0),)})

        ledger.save(
            TransactionCatalogue.from_transactions((kept, *rows[1:]), authority=authority_operation),
            operation=authority_operation,
        )

        assert ledger.evidence_references_held((_attachment(0), _attachment(1000)), operation=authority_operation) == {
            _attachment(0)
        }


def test_rows_stored_before_they_carried_the_lookup_are_refused_until_adopted_and_then_found(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        objects = profile.repository
        TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects).save(
            TransactionCatalogue.from_transactions(_rows(), authority=authority_operation),
            operation=authority_operation,
        )
        with objects._engine.begin() as connection:
            connection.execute(delete(secure_object_route_table))
        ledger = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)

        with pytest.raises(ProfileStoreNeedsUpgradeError):
            ledger.evidence_references_held((_attachment(0),), operation=authority_operation)
        ledger.adopt_stored_layout(operation=authority_operation)
        with _statements(objects) as again:
            ledger.adopt_stored_layout(operation=authority_operation)

        assert ledger.evidence_references_held(
            (_attachment(0), _attachment(1), _attachment(1038)), operation=authority_operation
        ) == {
            _attachment(0),
            _attachment(1038),
        }
        assert ledger.transaction_ids_citing_invoices(("0" * 64,), operation=authority_operation) == {"0" * 64: ()}
        assert "INSERT" not in again
        assert "DELETE" not in again
