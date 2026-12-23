"""The events of named objects are found by key, whatever else the history records.

These tests run the real repository over real encrypted storage. An appended
event is found by the object it is anchored on and by the ledger transaction
it names while anchored elsewhere, a page at a time, newest recorded first. A history stored before the
lookups existed is refused until it is adopted, adoption keeps every event by
count and by digest of ids, and a second adoption writes nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, select

from .....domain.buckets import event as event_module
from .....domain.buckets.errors import BucketEventValidationError
from .....domain.buckets.event import (
    BucketEvent,
    BucketEventHistoryCatalogue,
    BucketEventObjectType,
    BucketEventType,
)
from .....domain.buckets.event_repository import build_bucket_event
from .....domain.buckets.protocols import BucketEventSelection
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ...storage.runtime_repository import secure_object_repository_for_active_bucket
from ...storage.secure_object_namespaces import BUCKET_EVENT_HISTORY_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.session import session_scope
from ...storage.sql.tables import secure_objects_table
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..bucket_event_segments import SEGMENT_LOOKUP
from ..buckets import BucketEventHistoryRepository
from ..store_upgrade import ProfileStoreNeedsUpgradeError

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_NAMESPACE = BUCKET_EVENT_HISTORY_NAMESPACE.namespace
_ROW_A = "a" * 64
_ROW_B = "b" * 64
_DOCUMENT = "d" * 64


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _at() -> datetime:
    return datetime(_anchor_year(), 7, 1, 9, 0, tzinfo=UTC)


def _row_event(bucket_id: str, row: str, minutes: int) -> BucketEvent:
    return build_bucket_event(
        bucket_id=bucket_id,
        event_type=BucketEventType.LEDGER_TRANSACTION_ARCHIVED,
        occurred_at=_at() + timedelta(minutes=minutes),
        actor="test",
        object_type=BucketEventObjectType.LEDGER_TRANSACTION,
        object_id=row,
        payload={"step": str(minutes)},
        payload_version=1,
    )


def _document_event(bucket_id: str, row: str, minutes: int) -> BucketEvent:
    return build_bucket_event(
        bucket_id=bucket_id,
        event_type=BucketEventType.PURCHASE_INVOICE_EVIDENCE_ATTACHED,
        occurred_at=_at() + timedelta(minutes=minutes),
        actor="test",
        object_type=BucketEventObjectType.PURCHASE_INVOICE_EVIDENCE,
        object_id=_DOCUMENT,
        payload={"transaction_id": row},
        payload_version=1,
    )


def _ids(events: tuple[BucketEvent, ...]) -> set[str]:
    return {event.event_id for event in events}


def _keep_all(_event: BucketEvent) -> bool:
    return True


def _found(
    repository: BucketEventHistoryRepository,
    *,
    objects: frozenset[str] = frozenset(),
    named: frozenset[str] = frozenset(),
    limit: int = 500,
) -> tuple[BucketEvent, ...]:
    """Every event the lookups find, following the pages."""
    events: list[BucketEvent] = []
    before: int | None = None
    while True:
        page = repository.page_events(
            selection=BucketEventSelection(object_ids=frozenset(objects), named_transaction_ids=frozenset(named)),
            keep=_keep_all,
            before=before,
            limit=limit,
        )
        events.extend(page.events)
        if page.next_before is None:
            return tuple(events)
        before = page.next_before


def _stored_objects(objects: SecureObjectRepository) -> int:
    with session_scope(objects.engine) as session:
        return session.execute(
            select(func.count()).select_from(secure_objects_table).where(secure_objects_table.c.namespace == _NAMESPACE)
        ).scalar_one()


def _adopted_repository() -> tuple[SecureObjectRepository, BucketEventHistoryRepository]:
    objects = secure_object_repository_for_active_bucket()
    objects.adopt_row_layout()
    repository = BucketEventHistoryRepository(objects=objects)
    repository.adopt_stored_layout()
    return objects, repository


def test_appended_events_are_found_by_the_object_anchored_and_the_transaction_named(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _objects, repository = _adopted_repository()
        on_a = (_row_event(profile.bucket_id, _ROW_A, 1), _row_event(profile.bucket_id, _ROW_A, 2))
        on_b = _row_event(profile.bucket_id, _ROW_B, 3)
        naming_a = _document_event(profile.bucket_id, _ROW_A, 4)
        repository.append_events((on_a[0],))
        repository.append_events((on_a[1], on_b))
        repository.append_events((naming_a,))

        assert _ids(_found(repository, objects=frozenset({_ROW_A}))) == _ids(on_a)
        assert _ids(_found(repository, objects=frozenset({_ROW_B}))) == {on_b.event_id}
        assert _ids(_found(repository, objects=frozenset({_ROW_A, _ROW_B}))) == _ids((*on_a, on_b))
        assert _ids(_found(repository, objects=frozenset({_DOCUMENT}))) == {naming_a.event_id}
        assert _ids(_found(repository, named=frozenset({_ROW_A}))) == {naming_a.event_id}
        assert _found(repository, named=frozenset({_ROW_B})) == ()
        assert _found(repository, objects=frozenset({"c" * 64})) == ()
        both = _found(repository, objects=frozenset({_ROW_A}), named=frozenset({_ROW_A}))
        assert [event.event_id for event in both] == [naming_a.event_id, on_a[1].event_id, on_a[0].event_id]


def test_an_append_derives_each_event_id_once_and_stores_events_a_read_validates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _objects, repository = _adopted_repository()
        events = tuple(_row_event(profile.bucket_id, _ROW_A, minutes) for minutes in range(3))
        derivations: list[str] = []
        derive = event_module.derive_bucket_event_id

        def counting(**fields: Any) -> str:
            derivations.append(str(fields["payload"]))
            return derive(**fields)

        monkeypatch.setattr(event_module, "derive_bucket_event_id", counting)
        repository.append_events(events)
        assert len(derivations) == len(events), "the append checks each event's id once"

        monkeypatch.setattr(event_module, "derive_bucket_event_id", derive)
        assert _ids(_found(repository, objects=frozenset({_ROW_A}))) == _ids(events)


def test_an_append_refuses_an_event_whose_id_is_not_its_derivation(tmp_path: Path) -> None:
    """TEETH: an event changed after it was built cannot be written under its old id."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects, repository = _adopted_repository()
        built = _row_event(profile.bucket_id, _ROW_A, 1)
        forged = built.model_copy(update={"payload": {"step": "tampered"}})
        stored_before = _stored_objects(objects)

        with pytest.raises(BucketEventValidationError) as refused:
            repository.append_write((built, forged))

        context = refused.value.context
        assert context is not None
        assert context["event_id_matches_derivation"] is False
        assert _stored_objects(objects) == stored_before


def test_pages_serve_every_event_once_newest_first_while_others_are_appended(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _objects, repository = _adopted_repository()
        first = tuple(_row_event(profile.bucket_id, _ROW_A, minutes) for minutes in range(7))
        repository.append_events(first[:3])
        repository.append_events(first[3:])
        # The document event names row A while anchored on the document, so both lookups find it.
        both_ways = _document_event(profile.bucket_id, _ROW_A, 8)
        repository.append_events((both_ways,))

        served: list[str] = []
        page = repository.page_events(
            selection=BucketEventSelection(
                object_ids=frozenset({_ROW_A, _DOCUMENT}), named_transaction_ids=frozenset({_ROW_A})
            ),
            keep=_keep_all,
            before=None,
            limit=3,
        )
        served.extend(event.event_id for event in page.events)
        later = (_row_event(profile.bucket_id, _ROW_A, 20), _row_event(profile.bucket_id, _ROW_B, 21))
        repository.append_events(later)
        while page.next_before is not None:
            page = repository.page_events(
                selection=BucketEventSelection(
                    object_ids=frozenset({_ROW_A, _DOCUMENT}), named_transaction_ids=frozenset({_ROW_A})
                ),
                keep=_keep_all,
                before=page.next_before,
                limit=3,
            )
            assert len(page.events) <= 3
            served.extend(event.event_id for event in page.events)

        assert served == [both_ways.event_id, *(event.event_id for event in reversed(first))]
        newest = repository.page_events(
            selection=BucketEventSelection(object_ids=frozenset({_ROW_A}), named_transaction_ids=frozenset(())),
            keep=_keep_all,
            before=None,
            limit=1,
        )
        assert [event.event_id for event in newest.events] == [later[0].event_id]


def test_a_page_reads_the_same_statements_beside_a_large_history(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects, repository = _adopted_repository()
        mine = tuple(_row_event(profile.bucket_id, _ROW_A, minutes) for minutes in range(60))
        repository.append_events(mine)

        def statements_of_one_page() -> tuple[int, tuple[str, ...]]:
            executed: list[str] = []

            def count(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
                executed.append(statement)

            sqlalchemy_event.listen(objects.engine, "before_cursor_execute", count)
            try:
                page = repository.page_events(
                    selection=BucketEventSelection(
                        object_ids=frozenset({_ROW_A}), named_transaction_ids=frozenset({_ROW_A})
                    ),
                    keep=_keep_all,
                    before=None,
                    limit=50,
                )
            finally:
                sqlalchemy_event.remove(objects.engine, "before_cursor_execute", count)
            return len(executed), tuple(event.event_id for event in page.events)

        alone = statements_of_one_page()
        for batch in range(20):
            repository.append_events(
                tuple(_row_event(profile.bucket_id, f"{batch:02d}" + "e" * 62, minutes) for minutes in range(1000))
            )
        beside = statements_of_one_page()

        assert alone == beside
        assert len(alone[1]) == 50


def test_a_history_stored_before_its_lookups_is_refused_until_adopted_and_then_keeps_every_event(
    tmp_path: Path,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        objects.adopt_row_layout()
        repository = BucketEventHistoryRepository(objects=objects)
        whole = (_row_event(profile.bucket_id, _ROW_A, 1), _row_event(profile.bucket_id, _ROW_B, 2))
        earlier = repository.load()
        repository.save(
            BucketEventHistoryCatalogue(events={**earlier.events, **{event.event_id: event for event in whole}})
        )
        unrouted = (_row_event(profile.bucket_id, _ROW_A, 3), _document_event(profile.bucket_id, _ROW_A, 4))
        objects.save_many((repository.append_write(unrouted).model_copy(update={"routes": None}),))
        recorded = set(repository.load().events)

        with pytest.raises(ProfileStoreNeedsUpgradeError):
            _found(repository, objects=frozenset({_ROW_A}))

        repository.adopt_stored_layout()

        assert set(repository.load().events) == recorded
        assert [event.event_id for event in _found(repository, objects=frozenset({_ROW_A}))] == [
            unrouted[0].event_id,
            whole[0].event_id,
        ]
        assert _ids(_found(repository, objects=frozenset({_ROW_B}))) == {whole[1].event_id}
        assert _ids(_found(repository, named=frozenset({_ROW_A}))) == {unrouted[1].event_id}
        stored = _stored_objects(objects)
        _catalogue, revision = repository.load_revisioned()

        repository.adopt_stored_layout()

        assert _stored_objects(objects) == stored
        assert repository.load_revisioned()[1] == revision
        assert set(repository.load().events) == recorded


def test_a_history_stored_whole_after_adoption_is_still_served_and_adopted_again(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects, repository = _adopted_repository()
        appended = _row_event(profile.bucket_id, _ROW_A, 1)
        repository.append_events((appended,))
        whole = _row_event(profile.bucket_id, _ROW_A, 2)
        loaded = repository.load()
        repository.save(BucketEventHistoryCatalogue(events={**loaded.events, whole.event_id: whole}))
        recorded = set(repository.load().events)

        # The whole-stored event has no route, so it follows every routed one.
        assert [event.event_id for event in _found(repository, objects=frozenset({_ROW_A}), limit=1)] == [
            appended.event_id,
            whole.event_id,
        ]

        repository.adopt_stored_layout()

        assert set(repository.load().events) == recorded
        assert _ids(_found(repository, objects=frozenset({_ROW_A}))) == {appended.event_id, whole.event_id}
        assert objects.routed_row_count(_NAMESPACE, SEGMENT_LOOKUP) == _stored_objects(objects) - 1


def _import_event(bucket_id: str, row: str, minutes: int, *, batch: str, kind: str | None = None) -> BucketEvent:
    return build_bucket_event(
        bucket_id=bucket_id,
        event_type=(
            BucketEventType.LEDGER_TRANSACTION_IMPORTED
            if kind is None
            else BucketEventType.LEDGER_IMPORT_DIAGNOSTIC_RECORDED
        ),
        occurred_at=_at() + timedelta(minutes=minutes),
        actor="test",
        object_type=BucketEventObjectType.LEDGER_TRANSACTION,
        object_id=row,
        payload={"import_batch_id": batch} if kind is None else {"import_batch_id": batch, "diagnostic_kind": kind},
        payload_version=1,
    )


def test_an_import_and_a_diagnostic_kind_find_their_transactions_by_key(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects, repository = _adopted_repository()
        row_c = "c" * 64
        bucket = profile.bucket_id
        repository.append_events(
            (
                _import_event(bucket, _ROW_A, 1, batch="lote-1"),
                _import_event(bucket, _ROW_B, 2, batch="lote-1"),
                _import_event(bucket, _ROW_A, 3, batch="lote-1", kind="duplicate"),
            )
        )
        repository.append_events(
            (
                _import_event(bucket, row_c, 4, batch="lote-2"),
                _import_event(bucket, row_c, 5, batch="lote-2", kind="duplicate"),
            )
        )
        # An archive of a row is no import event, whatever it carries.
        repository.append_events((_row_event(bucket, _ROW_B, 6),))
        # Stored whole after adoption: no route, still found from the history document.
        whole = _import_event(bucket, _ROW_B, 7, batch="lote-2", kind="foreign_currency")
        repository.save(BucketEventHistoryCatalogue(events={**repository.load().events, whole.event_id: whole}))

        assert repository.transactions_of_import("lote-1", diagnostic_kind=None) == {_ROW_A, _ROW_B}
        assert repository.transactions_of_import("lote-1", diagnostic_kind="duplicate") == {_ROW_A}
        assert repository.transactions_of_import("lote-2", diagnostic_kind=None) == {row_c, _ROW_B}
        assert repository.transactions_of_import("lote-2", diagnostic_kind="foreign_currency") == {_ROW_B}
        assert repository.transactions_of_import("lote-1", diagnostic_kind="foreign_currency") == frozenset()
        assert repository.transactions_flagged_by("duplicate") == {_ROW_A, row_c}
        assert repository.transactions_flagged_by("foreign_currency") == {_ROW_B}
        assert repository.transactions_of_import("lote-3", diagnostic_kind=None) == frozenset()

        def statements_of_one_import() -> tuple[int, frozenset[str]]:
            executed: list[str] = []

            def count(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
                executed.append(statement)

            sqlalchemy_event.listen(objects.engine, "before_cursor_execute", count)
            try:
                found = repository.transactions_of_import("lote-1", diagnostic_kind="duplicate")
            finally:
                sqlalchemy_event.remove(objects.engine, "before_cursor_execute", count)
            return len(executed), found

        alone = statements_of_one_import()
        for batch in range(20):
            repository.append_events(
                tuple(
                    _import_event(bucket, f"{batch:02d}" + "e" * 62, minutes, batch=f"otro-{batch}", kind="duplicate")
                    for minutes in range(500)
                )
            )

        assert statements_of_one_import() == alone


def test_every_event_and_a_modelo_s_events_are_found_by_key(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _objects, repository = _adopted_repository()
        bucket = profile.bucket_id

        def filed(minutes: int, modelo: str) -> BucketEvent:
            return build_bucket_event(
                bucket_id=bucket,
                event_type=BucketEventType.LEDGER_TRANSACTION_ARCHIVED,
                occurred_at=_at() + timedelta(minutes=minutes),
                actor="test",
                object_type=BucketEventObjectType.LEDGER_TRANSACTION,
                object_id=f"{minutes:02d}" + "f" * 62,
                payload={"modelo": modelo},
                payload_version=1,
            )

        on_303 = (filed(1, "303"), filed(3, "303"))
        on_130 = filed(2, "130")
        plain = _row_event(bucket, _ROW_A, 4)
        repository.append_events((on_303[0], on_130))
        repository.append_events((on_303[1], plain))

        def found(selection: BucketEventSelection) -> list[str]:
            events: list[str] = []
            before: int | None = None
            while True:
                page = repository.page_events(selection=selection, keep=_keep_all, before=before, limit=1)
                events.extend(event.event_id for event in page.events)
                if page.next_before is None:
                    return events
                before = page.next_before

        assert found(BucketEventSelection(modelos=frozenset({"303"}))) == [on_303[1].event_id, on_303[0].event_id]
        assert found(BucketEventSelection(modelos=frozenset({"130"}))) == [on_130.event_id]
        assert found(BucketEventSelection(modelos=frozenset({"111"}))) == []
        every = found(BucketEventSelection(every=True))
        # The profile's own creation events come before these four.
        assert set(every) == set(repository.load().events)
        assert every[:4] == [
            plain.event_id,
            on_303[1].event_id,
            on_130.event_id,
            on_303[0].event_id,
        ]
