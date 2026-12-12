"""A profile's history serves one page at a time, newest recorded first.

Every event of the profile is found by key, or only one object's events when
the request names it; the pages together hold every event once while others
are recorded, and a cursor continues only the operation, profile and filters
it was served for.

Real behaviour throughout: an isolated encrypted profile, the production
history store and the registered history executors.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from ...adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ...adapters.persistence.profile.tests.event_history_adoption import adopt_event_history
from ...adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ...adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ...application.operations.models import OperationRequest
from ...application.operations.page_contract import PAGE_LIMIT_DEFAULT, PageCursorRefusedError, encode_page_cursor
from ...application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ...application.user_profile.history_contracts import (
    ProfileHistoryExecutionResult,
    ProfileHistoryProjection,
    ProfileHistoryRequest,
    ProfileHistoryTimelineExecutionResult,
    ProfileHistoryTimelineProjection,
)
from ...application.user_profile.history_operation import (
    PROFILE_HISTORY_OPERATION_DEFINITION_ID,
    PROFILE_HISTORY_TIMELINE_OPERATION_DEFINITION_ID,
    ProfileHistoryExecutor,
    ProfileHistoryTimelineExecutor,
)
from ...core.operations import profile_operation_subject
from ...domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType
from ...domain.buckets.event_repository import build_bucket_event
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..operation_composition_inputs import build_profile_history_read_ports

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROFILE = UUID("29029029-0290-4290-8290-290290290290")
_BUCKET = str(_PROFILE)
_AT = datetime(filing_year_envelope().horizon, 3, 1, 9, 0, tzinfo=UTC)
_OBJECT = "profile-history-pages-object"


@pytest.fixture
def profile(tmp_path: Path) -> Generator[tuple[str, ...]]:
    """An isolated profile opened as a worker opens it; yields the events it held before the test."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET):
        adopt_event_history(_BUCKET)
        held = BucketEventHistoryRepository(objects=secure_object_repository_for_bucket(_BUCKET)).load()
        yield tuple(event.event_id for event in held.events.values() if event.bucket_id == _BUCKET)


def _event(minutes: int, *, object_id: str = _OBJECT, actor: str = "profile-history-pages") -> BucketEvent:
    return build_bucket_event(
        bucket_id=_BUCKET,
        event_type=BucketEventType.PROFILE_VALUES_UPDATED,
        occurred_at=_AT + timedelta(minutes=minutes),
        actor=actor,
        object_type=BucketEventObjectType.PROFILE,
        object_id=object_id,
        payload={"path": f"step-{minutes}"},
        payload_version=1,
    )


def _record(*events: BucketEvent) -> None:
    BucketEventHistoryRepository(objects=secure_object_repository_for_bucket(_BUCKET)).append_events(events)


def _read(
    payload: ProfileHistoryRequest, operation: PinnedAuthorityOperation, *, timeline: bool = False
) -> ProfileHistoryProjection | ProfileHistoryTimelineProjection:
    definition_id = (
        PROFILE_HISTORY_TIMELINE_OPERATION_DEFINITION_ID if timeline else PROFILE_HISTORY_OPERATION_DEFINITION_ID
    )
    executor = (ProfileHistoryTimelineExecutor if timeline else ProfileHistoryExecutor)(
        build_profile_history_read_ports
    )
    operands = RecordingOperands("0" * 64)
    asyncio.run(
        executor.execute(
            OperationRequest[ProfileHistoryRequest](
                definition_id=definition_id, subject_ref=profile_operation_subject(_BUCKET), payload=payload
            ),
            executor_context(
                definition_id,
                profile_id=_BUCKET,
                operation=operation,
                cancellation=IrreversibleSectionGrant(),
                events=RecordingEvents(),
                operands=operands,
            ),
        )
    )
    (stored,) = operands.stored
    assert isinstance(stored, ProfileHistoryTimelineExecutionResult if timeline else ProfileHistoryExecutionResult)
    return stored.projection


def _page(
    operation: PinnedAuthorityOperation, *, timeline: bool = False, **request: object
) -> tuple[list[str], str | None]:
    projection = _read(
        ProfileHistoryRequest.model_validate({"profile_id": _PROFILE, **request}), operation, timeline=timeline
    )
    return [event.event_id for event in projection.items], projection.next_cursor


def test_the_pages_serve_every_event_once_newest_first_while_others_are_recorded(
    profile: tuple[str, ...], authority_operation: PinnedAuthorityOperation
) -> None:
    for timeline in (False, True):
        steps = tuple(_event(minutes) for minutes in range(1 + 10 * timeline, 8 + 10 * timeline))
        _record(*steps[:4])
        _record(*steps[4:])
        recorded_before = {event.event_id for event in steps} | set(profile)

        served, cursor = _page(authority_operation, timeline=timeline, limit=3)
        late = _event(100 + timeline)
        _record(late)
        while cursor is not None:
            page, cursor = _page(authority_operation, timeline=timeline, limit=3, cursor=cursor)
            assert len(page) <= 3
            served.extend(page)

        assert served[: len(steps)] == [event.event_id for event in reversed(steps)]
        assert len(served) == len(set(served))
        assert recorded_before <= set(served)
        assert late.event_id not in served
        assert _page(authority_operation, timeline=timeline, limit=1)[0] == [late.event_id]


def test_an_object_filter_reads_only_that_objects_events(
    profile: tuple[str, ...], authority_operation: PinnedAuthorityOperation
) -> None:
    del profile
    chosen = (_event(1), _event(3))
    _record(chosen[0], _event(2, object_id="another-object"), chosen[1])

    served, cursor = _page(authority_operation, object_id=_OBJECT)

    assert served == [chosen[1].event_id, chosen[0].event_id]
    assert cursor is None


def test_the_default_page_holds_fifty_events_and_a_cursor_for_the_rest(
    profile: tuple[str, ...], authority_operation: PinnedAuthorityOperation
) -> None:
    del profile
    _record(*(_event(minutes) for minutes in range(1, 61)))

    first, cursor = _page(authority_operation)
    rest, after = _page(authority_operation, limit=500, cursor=cursor)

    assert len(first) == PAGE_LIMIT_DEFAULT
    assert cursor is not None and after is None
    assert len(set(first) | set(rest)) == len(first) + len(rest) >= 60


def test_a_cursor_continues_only_its_own_operation_profile_and_filters(
    profile: tuple[str, ...], authority_operation: PinnedAuthorityOperation
) -> None:
    del profile
    _record(*(_event(minutes) for minutes in range(1, 4)))
    _, cursor = _page(authority_operation, limit=1, actor="profile-history-pages")
    assert cursor is not None

    refused = (
        cursor[:-1] + ("0" if cursor[-1] != "0" else "1"),
        _page(authority_operation, timeline=True, limit=1, actor="profile-history-pages")[1],
        encode_page_cursor(("0" * 32, 1), operation=PROFILE_HISTORY_OPERATION_DEFINITION_ID, profile_id=UUID(int=1)),
        encode_page_cursor(("0" * 32, 1), operation=PROFILE_HISTORY_OPERATION_DEFINITION_ID, profile_id=_PROFILE),
    )
    for foreign in refused:
        assert foreign is not None
        with pytest.raises(PageCursorRefusedError):
            _page(authority_operation, limit=1, actor="profile-history-pages", cursor=foreign)
    # The same cursor under other filters continues nothing.
    with pytest.raises(PageCursorRefusedError):
        _page(authority_operation, limit=1, actor="someone-else", cursor=cursor)
