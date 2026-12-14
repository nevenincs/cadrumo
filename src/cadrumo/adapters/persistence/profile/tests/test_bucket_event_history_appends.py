"""An appended bucket event is stored as an object of its own.

The event history only grows, so a write that records events must not load
and rewrite everything recorded before it. These tests run the real
repository over real encrypted storage: an append leaves the object holding
the earlier history untouched, the history read back is the earlier events
plus every append, the same events offered twice are stored once, and a full
profile export carries each appended object under the key it was stored at.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from .....core.storage_taxonomy import StorageCustodyProfile
from .....domain.buckets.errors import BucketEventValidationError
from .....domain.buckets.event import (
    BucketEvent,
    BucketEventHistoryCatalogue,
    BucketEventObjectType,
    BucketEventType,
)
from .....domain.buckets.event_repository import (
    BucketEventHistoryPersistenceError,
    bucket_event_history_write,
    build_bucket_event,
    emit_bucket_event,
    emit_bucket_events,
)
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ...storage.crypto.encrypted_columns import secure_object_key_digest
from ...storage.profile_custody_carry import collect_profile_custody_carry
from ...storage.runtime_repository import secure_object_repository_for_active_bucket
from ...storage.secure_object_namespaces import BUCKET_EVENT_HISTORY_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.session import session_scope
from ...storage.sql.tables import secure_objects_table
from ...storage.tests.secure_sql import isolated_runtime_profile, mutate_encrypted_secure_object_json
from ..bucket_event_segments import event_segment_id, event_segment_object_key
from ..buckets import BucketEventHistoryRepository

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_NAMESPACE = BUCKET_EVENT_HISTORY_NAMESPACE.namespace
_CATALOGUE_KEY = BUCKET_EVENT_HISTORY_NAMESPACE.require_default_object_key()
_EARLIER = 40


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _at() -> datetime:
    return datetime(_anchor_year(), 7, 1, 9, 0, tzinfo=UTC)


def _event(bucket_id: str, marker: str, *, payload_version: int = 1, minutes: int = 0) -> BucketEvent:
    return build_bucket_event(
        bucket_id=bucket_id,
        event_type=BucketEventType.PROFILE_VALUES_UPDATED,
        occurred_at=_at() + timedelta(minutes=minutes),
        actor="test",
        object_type=BucketEventObjectType.PROFILE,
        object_id=marker,
        payload={"marker": marker},
        payload_version=payload_version,
    )


def _marked(catalogue: BucketEventHistoryCatalogue, prefix: str) -> list[str]:
    """The markers this module recorded; the runtime fixture records lifecycle events of its own."""
    return sorted(event.object_id for event in catalogue.events.values() if event.object_id.startswith(prefix))


def _stored_objects(objects: SecureObjectRepository) -> int:
    with session_scope(objects.engine) as session:
        return session.execute(
            select(func.count()).select_from(secure_objects_table).where(secure_objects_table.c.namespace == _NAMESPACE)
        ).scalar_one()


def _with_earlier_history(repository: BucketEventHistoryRepository, bucket_id: str) -> str:
    """Store ``_EARLIER`` events in the object holding the whole history and return its revision."""
    catalogue = repository.load()
    earlier = {
        event.event_id: event for event in (_event(bucket_id, f"earlier-{n}", minutes=n) for n in range(_EARLIER))
    }
    repository.save(BucketEventHistoryCatalogue(events={**catalogue.events, **earlier}))
    _loaded, revision = repository.load_revisioned()
    return revision


def test_an_append_stores_its_own_object_and_leaves_the_earlier_history_object_untouched(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        repository = BucketEventHistoryRepository(objects=objects)
        revision = _with_earlier_history(repository, profile.bucket_id)
        stored_before = _stored_objects(objects)

        emit_bucket_event(
            repository=repository,
            bucket_id=profile.bucket_id,
            event_type=BucketEventType.PROFILE_VALUES_UPDATED,
            occurred_at=_at(),
            actor="test",
            object_type=BucketEventObjectType.PROFILE,
            object_id="appended-one",
            payload={"marker": "appended-one"},
            payload_version=1,
        )
        emit_bucket_events(
            repository=repository,
            events=(_event(profile.bucket_id, "appended-two"), _event(profile.bucket_id, "appended-three")),
        )

        loaded, revision_after = repository.load_revisioned()
        assert revision_after == revision
        assert _stored_objects(objects) == stored_before + 2
        assert len(_marked(loaded, "earlier-")) == _EARLIER
        assert _marked(loaded, "appended-") == ["appended-one", "appended-three", "appended-two"]
        assert repository.exists()


def test_a_co_committed_append_is_written_by_the_callers_transaction_without_rewriting_the_history(
    tmp_path: Path,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        repository = BucketEventHistoryRepository(objects=objects)
        revision = _with_earlier_history(repository, profile.bucket_id)
        events = (_event(profile.bucket_id, "appended-co"),)

        write = bucket_event_history_write(repository, events)

        assert write.object_key == event_segment_object_key(event_segment_id(event.event_id for event in events))
        assert _marked(repository.load(), "appended-") == []
        objects.save_many((write,))
        loaded, revision_after = repository.load_revisioned()
        assert revision_after == revision
        assert _marked(loaded, "appended-") == ["appended-co"]


def test_the_same_events_appended_again_are_stored_once(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        repository = BucketEventHistoryRepository(objects=objects)
        events = (_event(profile.bucket_id, "appended-a"), _event(profile.bucket_id, "appended-b"))

        repository.append_events(events)
        stored = _stored_objects(objects)
        repository.append_events(tuple(reversed(events)))

        assert _stored_objects(objects) == stored
        assert _marked(repository.load(), "appended-") == ["appended-a", "appended-b"]


def test_an_event_recorded_in_the_earlier_history_and_appended_again_is_read_once(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repository = BucketEventHistoryRepository(objects=secure_object_repository_for_active_bucket())
        _with_earlier_history(repository, profile.bucket_id)
        recorded = _event(profile.bucket_id, "earlier-3", minutes=3)
        before = repository.load()

        repository.append_events((recorded, _event(profile.bucket_id, "appended-new")))

        loaded = repository.load()
        assert len(loaded.events) == len(before.events) + 1
        assert loaded.events[recorded.event_id] == before.events[recorded.event_id]


def test_events_appended_with_a_different_payload_version_than_recorded_are_refused(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        repository = BucketEventHistoryRepository(objects=objects)
        repository.append_events((_event(profile.bucket_id, "appended-v"),))
        stored = _stored_objects(objects)

        with pytest.raises(BucketEventValidationError) as refused:
            repository.append_events((_event(profile.bucket_id, "appended-v", payload_version=2),))

        assert (refused.value.context or {}).get("payload_versions_agree") is False
        assert _stored_objects(objects) == stored
        assert [e.payload_version for e in repository.load().events.values() if e.object_id == "appended-v"] == [1]


def test_storing_the_whole_history_after_appends_keeps_every_event_once(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repository = BucketEventHistoryRepository(objects=secure_object_repository_for_active_bucket())
        _with_earlier_history(repository, profile.bucket_id)
        repository.append_events((_event(profile.bucket_id, "appended-kept"),))
        before = repository.load()

        repository.save(before)

        assert repository.load() == before


def test_an_appended_object_that_no_longer_names_its_events_refuses_the_history(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        repository = BucketEventHistoryRepository(objects=objects)
        events = (_event(profile.bucket_id, "appended-x"),)
        repository.append_events(events)
        digest = secure_object_key_digest(event_segment_object_key(event_segment_id(e.event_id for e in events)))

        def _rename(document: dict[str, object]) -> None:
            payload = document["payload"]
            assert isinstance(payload, dict)
            payload["segment_id"] = "0" * 64

        mutate_encrypted_secure_object_json(
            objects.engine,
            row_statement=select(secure_objects_table).where(
                secure_objects_table.c.namespace == _NAMESPACE,
                secure_objects_table.c.object_key == digest,
            ),
            mutate=_rename,
        )

        with pytest.raises(BucketEventHistoryPersistenceError):
            repository.load()


def test_one_event_is_found_wherever_the_history_holds_it_and_an_unrecorded_one_is_absent(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repository = BucketEventHistoryRepository(objects=secure_object_repository_for_active_bucket())
        _with_earlier_history(repository, profile.bucket_id)
        in_catalogue = _event(profile.bucket_id, "earlier-7", minutes=7)
        alone = _event(profile.bucket_id, "appended-alone")
        together = (_event(profile.bucket_id, "appended-with-a"), _event(profile.bucket_id, "appended-with-b"))
        repository.append_events((alone,))
        repository.append_events(together)

        assert repository.event(in_catalogue.event_id) == in_catalogue
        assert repository.event(alone.event_id) == alone
        assert [repository.event(event.event_id) for event in together] == list(together)
        assert repository.event(_event(profile.bucket_id, "never-recorded").event_id) is None
        whole = repository.load()
        assert all(repository.event(event_id) == event for event_id, event in whole.events.items())


def test_an_event_appended_alone_is_read_by_its_key_without_reading_the_rest_of_the_history(tmp_path: Path) -> None:
    """A profile record names one event as its witness; reading it must not cost the whole history."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        repository = BucketEventHistoryRepository(objects=objects)
        revision = _with_earlier_history(repository, profile.bucket_id)
        wanted = _event(profile.bucket_id, "appended-wanted")
        other = (_event(profile.bucket_id, "appended-other"),)
        repository.append_events((wanted,))
        repository.append_events(other)
        digest = secure_object_key_digest(event_segment_object_key(event_segment_id(e.event_id for e in other)))

        def _rename(document: dict[str, object]) -> None:
            payload = document["payload"]
            assert isinstance(payload, dict)
            payload["segment_id"] = "0" * 64

        mutate_encrypted_secure_object_json(
            objects.engine,
            row_statement=select(secure_objects_table).where(
                secure_objects_table.c.namespace == _NAMESPACE,
                secure_objects_table.c.object_key == digest,
            ),
            mutate=_rename,
        )

        # The other append's object no longer reads, which refuses any read of the whole history.
        with pytest.raises(BucketEventHistoryPersistenceError):
            repository.load()
        assert repository.event(wanted.event_id) == wanted
        assert repository.event(_event(profile.bucket_id, "earlier-3", minutes=3).event_id) is not None
        # An append leaves the catalogue object as it was, so its revision is read without the appends too.
        assert repository.catalogue_revision() == revision


def test_a_full_profile_export_carries_each_appended_object_under_its_stored_key(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        repository = BucketEventHistoryRepository(objects=objects)
        _with_earlier_history(repository, profile.bucket_id)
        first = (_event(profile.bucket_id, "appended-1"),)
        second = (_event(profile.bucket_id, "appended-2"), _event(profile.bucket_id, "appended-3"))
        repository.append_events(first)
        repository.append_events(second)

        material = collect_profile_custody_carry(
            bucket_id=profile.bucket_id,
            profile=StorageCustodyProfile.FULL,
            profile_decode_context=operation.profile_decode_context(),
            operation=operation,
        )

        carried = sorted(item.object_key for item in material.carried_objects if item.namespace == _NAMESPACE)
        expected = sorted(
            [
                _CATALOGUE_KEY,
                event_segment_object_key(event_segment_id(event.event_id for event in first)),
                event_segment_object_key(event_segment_id(event.event_id for event in second)),
            ]
        )
        assert len(carried) == _stored_objects(objects)
        assert set(expected) <= set(carried)
        assert all(objects.peek_many_revision_ids(_NAMESPACE, [key]).get(key) is not None for key in carried)
