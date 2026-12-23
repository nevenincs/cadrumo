"""An import reads only its batch's keys from the stored ledger and adds its rows in one transaction.

These tests store real encrypted rows and ask the real repository which of a
batch's ids, fingerprints and day keys it holds, refuse that question for rows
stored before rows carried the lookups until their store is adopted, and show
that an import planned against keys that went stale meanwhile adds nothing.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete

from .....adapters.inbound.financial.ledger_import import build_ledger_import_ports
from .....adapters.inbound.financial.providers.base import ParsedLedgerRow
from .....application.ledger.actions_import import (
    evaluate_import_rows,
    import_ledger_transactions,
    import_row_keys,
    stored_import_keys_of_batch,
)
from .....application.ledger.import_ports import LedgerImportInvalidRowsError
from .....application.ledger.models import (
    LedgerImportDuplicateRule,
    LedgerImportLikelyDuplicate,
    LedgerImportOperationResult,
)
from .....application.ledger.persistence_ports import LedgerPersistenceConflictError
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import TransactionDirection
from .....domain.transactions.import_fingerprints import (
    StoredImportKeys,
    derive_import_fingerprint,
    derive_movement_day_key,
    existing_transaction_import_fingerprints,
)
from .....domain.transactions.models import Transaction
from ...storage.crypto.encrypted_columns import HashedLookup
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.tables import secure_object_route_table
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..store_upgrade import ProfileStoreNeedsUpgradeError
from ..transaction_row_writes import transaction_row_routes
from ..transactions import TransactionCatalogueRepository
from .ledger_action_persistence_support import BUCKET_ID, parsed_import_transaction, repositories
from .test_transaction_date_index import dated_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_ROWS = 12


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _rows() -> tuple[Transaction, ...]:
    return tuple(
        dated_transaction(
            provider_id=f"import-key-row-{index}",
            filing_date=date(_anchor_year() - 2, 1 + index % 12, 1 + index % 27),
            amount=Decimal("10.00") + index,
            description=f"synthetic imported row {index}",
        )
        for index in range(_ROWS)
    )


def _keys_of(rows: tuple[Transaction, ...]) -> tuple[list[str], list[str], list[str]]:
    return (
        [row.transaction_id for row in rows],
        [fingerprint for row in rows for fingerprint in sorted(existing_transaction_import_fingerprints(row))],
        [derive_movement_day_key(row.raw) for row in rows],
    )


def test_exactly_the_stored_ids_fingerprints_and_day_keys_of_a_batch_are_found(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    stored_rows, absent_rows = _rows()[:6], _rows()[6:]
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile:
        ledger = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=profile.repository)
        ledger.adopt_stored_layout(operation=authority_operation)
        ledger.insert_with_secure_object_writes(stored_rows, (), operation=authority_operation)

        ids, fingerprints, day_keys = _keys_of(stored_rows + absent_rows)
        found = ledger.stored_import_keys(ids, fingerprints, day_keys, operation=authority_operation)

        held_ids, held_fingerprints, held_days = _keys_of(stored_rows)
        assert found.transaction_ids == frozenset(held_ids)
        assert found.fingerprints == frozenset(held_fingerprints)
        assert found.day_keys == {day: row.transaction_id for day, row in zip(held_days, stored_rows, strict=True)}
        empty = ledger.stored_import_keys((), (), (), operation=authority_operation)
        assert (empty.transaction_ids, empty.fingerprints, empty.day_keys) == (frozenset(), frozenset(), {})


def test_rows_stored_before_they_carried_the_import_lookups_are_refused_until_adopted(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    rows = _rows()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile:
        objects = profile.repository
        TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=objects).insert_with_secure_object_writes(
            rows, (), operation=authority_operation
        )
        with objects._engine.begin() as connection:
            connection.execute(delete(secure_object_route_table))
        ledger = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=objects)

        with pytest.raises(ProfileStoreNeedsUpgradeError):
            ledger.stored_import_keys(*_keys_of(rows[:1]), operation=authority_operation)
        ledger.adopt_stored_layout(operation=authority_operation)

        assert ledger.stored_import_keys(*_keys_of(rows[:1]), operation=authority_operation).fingerprints == frozenset(
            _keys_of(rows[:1])[1]
        )


def test_an_import_planned_against_keys_stored_meanwhile_adds_nothing(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    first = parsed_import_transaction()
    second = parsed_import_transaction(transaction_id="provider-row-2", amount=Decimal("48.40"), description="second")
    stale = stored_import_keys_of_batch(transactions, import_row_keys((first, second)), operation=authority_operation)
    occurred = datetime(_anchor_year(), 5, 4, 9, 30, tzinfo=UTC)
    import_ledger_transactions(
        bucket_id=BUCKET_ID,
        parsed_rows=(first,),
        ports=build_ledger_import_ports(),
        transaction_repository=transactions,
        bucket_event_repository=events,
        occurred_at=occurred,
        operation=authority_operation,
    )
    events_before = set(events.load().events)

    with pytest.raises(LedgerPersistenceConflictError):
        import_ledger_transactions(
            bucket_id=BUCKET_ID,
            parsed_rows=(first, second),
            ports=build_ledger_import_ports(),
            transaction_repository=transactions,
            bucket_event_repository=events,
            occurred_at=occurred,
            stored=stale,
            operation=authority_operation,
        )

    assert set(events.load().events) == events_before, "the refused batch leaves no event behind"
    fresh = stored_import_keys_of_batch(transactions, import_row_keys((first, second)), operation=authority_operation)
    assert len(fresh.transaction_ids) == 1, "the refused batch adds none of its rows"


def test_each_distinct_lookup_text_is_digested_once_and_as_compute_would() -> None:
    digests = HashedLookup.compute_many(["a", "b", "a"])
    assert set(digests) == {"a", "b"}
    assert digests["a"] == HashedLookup.compute("a")
    assert digests["a"] != digests["b"]


def test_a_row_routed_by_the_fingerprint_its_caller_derived_carries_the_routes_derived_here() -> None:
    stamped = _rows()[0].model_copy(update={"import_fingerprint": "f" * 64})
    for row in (*_rows(), stamped):
        derived = derive_import_fingerprint(row.raw, direction=row.direction, own_account_id=row.own_account_id)

        assert transaction_row_routes(BUCKET_ID, row, derived_import_fingerprint=derived) == transaction_row_routes(
            BUCKET_ID, row
        )


def test_an_import_row_whose_carried_id_is_not_its_derivation_is_refused() -> None:
    """TEETH: the row model still checks the id the import derived once and carried to it."""
    parsed = parsed_import_transaction()
    (keys,) = import_row_keys((parsed,))
    nothing = StoredImportKeys(transaction_ids=frozenset(), fingerprints=frozenset(), day_keys={})
    evaluate_import_rows(bucket_id=BUCKET_ID, stored=nothing, parsed_rows=(parsed,), row_keys=(keys,))

    with pytest.raises(LedgerImportInvalidRowsError):
        evaluate_import_rows(
            bucket_id=BUCKET_ID,
            stored=nothing,
            parsed_rows=(parsed,),
            row_keys=(replace(keys, transaction_id="0" * 64),),
        )


def test_a_likely_duplicate_names_the_movement_it_matched_and_the_rule(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A row matching a stored movement names it; one matching an earlier row of its own file names that row too."""
    transactions, events = repositories(secure_objects)

    def imported(*rows: ParsedLedgerRow) -> LedgerImportOperationResult:
        return import_ledger_transactions(
            bucket_id=BUCKET_ID,
            parsed_rows=rows,
            ports=build_ledger_import_ports(),
            transaction_repository=transactions,
            bucket_event_repository=events,
            occurred_at=datetime(_anchor_year(), 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    charge = parsed_import_transaction()
    refund = parsed_import_transaction(
        transaction_id="provider-row-2", description="the refund", direction=TransactionDirection.INCOMING
    )
    first = imported(charge, refund)
    charge_ref, refund_ref = first.summary.imported_refs

    assert first.likely_duplicate_matches == (
        LedgerImportLikelyDuplicate(
            transaction_id=refund_ref.transaction_id,
            row=refund.raw.provenance.source_row_index,
            matched_transaction_id=charge_ref.transaction_id,
            matched_row=charge.raw.provenance.source_row_index,
            rule=LedgerImportDuplicateRule.SAME_DATE_AND_AMOUNT,
        ),
    )

    later = imported(parsed_import_transaction(transaction_id="provider-row-3", description="a third row"))
    (match,) = later.likely_duplicate_matches

    assert match.matched_transaction_id == min(charge_ref.transaction_id, refund_ref.transaction_id)
    assert match.matched_row is None
    assert [ref.transaction_id for ref in later.summary.likely_duplicate_refs] == [match.transaction_id]


def test_an_import_of_no_row_names_no_batch_and_a_full_reimport_names_the_first(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)

    def batch_id(*rows: ParsedLedgerRow) -> str | None:
        return import_ledger_transactions(
            bucket_id=BUCKET_ID,
            parsed_rows=rows,
            ports=build_ledger_import_ports(),
            transaction_repository=transactions,
            bucket_event_repository=events,
            occurred_at=datetime(_anchor_year(), 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        ).import_batch_id

    assert batch_id() is None
    first = batch_id(parsed_import_transaction())
    assert first is not None
    assert batch_id(parsed_import_transaction()) == first
