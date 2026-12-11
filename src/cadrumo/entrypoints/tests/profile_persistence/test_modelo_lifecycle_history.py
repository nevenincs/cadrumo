"""Tests for the per-modelo lifecycle history page.

The sibling of ``test_history.py``, which covers the per-work-unit grain. The
two reads share a module and a substrate, but they answer different questions
and neither narrows to the other, so their coverage is kept apart rather than
parameterised together. The store is opened as a profile worker opens it, so
every event is read by its keyed route.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.profile.tests.event_history_adoption import adopt_event_history
from cadrumo.application.modelo.history import (
    ModeloLifecycleHistory,
    admitted_modelo_history_event_types,
    read_modelo_lifecycle_history_page,
)
from cadrumo.application.modelo.history_ports import ModeloHistoryPorts
from cadrumo.application.modelo.work_lifecycle import create_work_unit, discard_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.operations.page_contract import PAGE_LIMIT_MAX, PageCursorRefusedError, PageRequest
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years
from cadrumo.domain.modelos.errors import ModeloValidationError
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import FILE_FLOW_PROFILE_ID, FileFlowRepos

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_T0 = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
_T1 = datetime(2026, 1, 15, 13, 0, tzinfo=UTC)


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _history_ports(repos: FileFlowRepos) -> ModeloHistoryPorts:
    """Adapt the real persistence repositories to the application history port."""
    wu_repo, cr_repo, fr_repo, vr_repo, bv_repo = repos
    return ModeloHistoryPorts(
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        filing_repository=fr_repo,
        verification_repository=vr_repo,
        bucket_event_repository=bv_repo,
    )


@pytest.fixture(autouse=True)
def _opened_as_a_worker_opens_it(repos: FileFlowRepos) -> Iterator[None]:
    """Give the reopened store its event routes before the test writes, as profile admission does.

    ``repos`` is asked for only so the store is reopened first.
    """
    del repos
    adopt_event_history(FILE_FLOW_PROFILE_ID)
    yield


def _history(
    repos: FileFlowRepos,
    modelo: str,
    *,
    filing_year: int | None = None,
    period: str | None = None,
    limit: int = PAGE_LIMIT_MAX,
    cursor: str | None = None,
) -> ModeloLifecycleHistory:
    return read_modelo_lifecycle_history_page(
        modelo,
        filing_year=filing_year,
        period=period,
        ports=_history_ports(repos),
        page=PageRequest(limit=limit, cursor=cursor),
        operation="modelo.history",
        profile_id=UUID(FILE_FLOW_PROFILE_ID),
    )


def _create(
    repos: FileFlowRepos, *, period: str = "1T", filing_year: int | None = None, operation: PinnedAuthorityOperation
):
    """Create one modelo 130 work unit through the real lifecycle service."""
    wu_repo, _, _, _, bv_repo = repos
    year = filing_year if filing_year is not None else _anchor_year()
    return create_work_unit(
        bucket_id=FILE_FLOW_PROFILE_ID,
        modelo="130",
        filing_year=year,
        period=Period.from_year_and_code(year, period),
        revision_id="2019-y-siguientes",
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=bv_repo),
        clock=_T0,
        operation=operation,
    )


class TestAdmission:
    """The admitted set is derived from the taxonomy, never recorded as a literal."""

    def test_every_modelo_named_event_type_is_admitted(self) -> None:
        """Admission must equal the declared MODELO family, with nothing dropped.

        Asserted as an equality against the live enum rather than a count, so
        that declaring a new ``MODELO_*`` event type cannot leave this history
        silently narrower than the taxonomy it claims to cover.
        """
        assert admitted_modelo_history_event_types() == frozenset(
            event_type for event_type in BucketEventType if event_type.name.startswith("MODELO_")
        )

    def test_the_event_types_the_adapter_literal_dropped_are_admitted(self) -> None:
        """The confirmed drift casualties must be admitted.

        Each carries the ``modelo``, ``filing_year`` and ``period`` payload keys
        this history filters on, and each was absent from the hand-written set
        this policy replaced. ``MODELO_WORK_UNIT_DISCARDED`` was admitted while
        its own creation counterpart was not, so the operator was shown a work
        unit being discarded but never created.
        """
        admitted = admitted_modelo_history_event_types()

        assert BucketEventType.MODELO_WORK_UNIT_CREATED in admitted
        assert BucketEventType.MODELO_WORK_UNIT_DISCARDED in admitted
        assert BucketEventType.MODELO_LIVE_EVIDENCE_STAMPED in admitted

    def test_censo_declarations_are_not_admitted(self) -> None:
        """Keying on the member name rather than the value string is load-bearing.

        ``CENSO_DECLARATION_*`` values begin ``modelo.036.`` while belonging to a
        different declared family, so a value-prefix derivation would widen this
        command into censo territory. That is a product decision, not a
        projection detail.
        """
        admitted = admitted_modelo_history_event_types()
        censo = {
            BucketEventType.CENSO_DECLARATION_ALTA,
            BucketEventType.CENSO_DECLARATION_BAJA,
            BucketEventType.CENSO_DECLARATION_MODIFICACION,
        }

        assert censo.isdisjoint(admitted)
        assert all(event_type.value.startswith("modelo.") for event_type in censo)


class TestAssembly:
    """Subject selection, narrowing, ordering, paging and refusal over the real emitters."""

    def test_the_creation_event_reaches_the_history(
        self, repos: FileFlowRepos, *, operation: PinnedAuthorityOperation
    ) -> None:
        """A work unit created through the real lifecycle service appears in its modelo's history.

        The teeth for the drift this service was extracted to fix: the event is
        emitted by production code, and the literal set it replaced dropped it.
        """
        _, _, _, _, _bv_repo = repos
        created = _create(repos, operation=operation)

        history = _history(repos, "130")

        assert history.modelo == "130"
        assert BucketEventType.MODELO_WORK_UNIT_CREATED in [event.event_type for event in history.events]
        assert all(event.payload["modelo"] == "130" for event in history.events)
        assert any(event.object_id == created.work_unit_id for event in history.events)

    def test_a_modelo_with_no_events_returns_an_empty_history(
        self, repos: FileFlowRepos, *, operation: PinnedAuthorityOperation
    ) -> None:
        """Selection is on the event's own subject key, so an unrelated modelo sees nothing."""
        _, _, _, _, _bv_repo = repos
        _create(repos, operation=operation)

        assert _history(repos, "303").events == ()

    def test_filing_year_narrows_the_history(
        self, repos: FileFlowRepos, *, operation: PinnedAuthorityOperation
    ) -> None:
        """A filing year the events do not declare yields nothing; the declared one yields rows."""
        _, _, _, _, _bv_repo = repos
        _create(repos, operation=operation)

        assert _history(repos, "130", filing_year=2025).events == ()
        assert _history(repos, "130", filing_year=_anchor_year()).events

    def test_period_narrows_the_history(self, repos: FileFlowRepos, *, operation: PinnedAuthorityOperation) -> None:
        """Two periods of the same modelo stay separable."""
        _, _, _, _, _bv_repo = repos
        first = _create(repos, period="1T", operation=operation)
        _create(repos, period="2T", operation=operation)

        narrowed = _history(repos, "130", period=first.period.registry_token)

        assert narrowed.events
        assert {event.payload["period"] for event in narrowed.events} == {first.period.registry_token}

    def test_rows_come_newest_recorded_first_a_page_at_a_time(
        self, repos: FileFlowRepos, *, operation: PinnedAuthorityOperation
    ) -> None:
        """The page serves the newest recorded event first and its cursor serves each other event once.

        The discard is recorded after the creation, so it leads; a page of one
        continues to the rest through its cursor, and the cursor of one filter
        does not continue another.
        """
        wu_repo, _, _, _, bv_repo = repos
        created = _create(repos, operation=operation)
        discard_work_unit(
            created.work_unit_id,
            actor="test-operator",
            ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=bv_repo),
            clock=_T1,
        )

        events = _history(repos, "130").events

        assert len(events) >= 2
        assert events[0].event_type is BucketEventType.MODELO_WORK_UNIT_DISCARDED
        assert events[-1].event_type is BucketEventType.MODELO_WORK_UNIT_CREATED

        served: list[str] = []
        cursor: str | None = None
        while True:
            page = _history(repos, "130", limit=1, cursor=cursor)
            assert len(page.events) <= 1
            served.extend(event.event_id for event in page.events)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert served == [event.event_id for event in events]

        continued = _history(repos, "130", limit=1).next_cursor
        assert continued is not None
        with pytest.raises(PageCursorRefusedError):
            _history(repos, "130", filing_year=_anchor_year(), limit=1, cursor=continued)

    def test_a_malformed_modelo_is_refused_rather_than_answered_empty(self, repos: FileFlowRepos) -> None:
        """An unusable identifier must refuse, not return an empty timeline.

        An empty result means the modelo has no history. That is a different
        fact from an identifier that could never have had one, and collapsing
        the two hides the operator's typo behind a plausible answer.
        """
        _, _, _, _, _bv_repo = repos

        with pytest.raises(ModeloValidationError):
            _history(repos, "abc")

    def test_rows_keep_the_fields_a_restated_read_model_dropped(
        self, repos: FileFlowRepos, *, operation: PinnedAuthorityOperation
    ) -> None:
        """The history carries validated domain events, not a lossy copy of them.

        ``bucket_id`` and ``payload_version`` were both absent from the read
        model this projection replaced. ``payload_version`` is the discriminator
        that says which payload shape a persisted row has, which is exactly what
        the filing-year fallback below turns on, so dropping it here would have
        hidden the evidence for the decision it informs.
        """
        _, _, _, _, _bv_repo = repos
        _create(repos, operation=operation)

        events = _history(repos, "130").events

        assert events
        assert all(event.bucket_id == FILE_FLOW_PROFILE_ID for event in events)
        assert all(event.payload_version >= 1 for event in events)


class TestPersistedPayloadFallback:
    """The ``year`` fallback serves persisted payloads no live emitter writes."""

    def test_a_legacy_year_payload_still_matches_the_filing_year(self, repos: FileFlowRepos) -> None:
        """An event carrying ``year`` instead of ``filing_year`` must still narrow correctly.

        No current emitter writes ``year`` into a bucket-event payload, but the
        log is append-only and the modelo payload schema has already moved a
        version, so payloads under the older shape may still be on disk.
        Dropping the fallback would lose those rows with no error anywhere.
        """
        from cadrumo.domain.buckets.event import BucketEvent, BucketEventObjectType, derive_bucket_event_id
        from cadrumo.domain.buckets.event_repository import emit_bucket_events

        _, _, _, _, bv_repo = repos
        fields = {
            "bucket_id": FILE_FLOW_PROFILE_ID,
            "event_type": BucketEventType.MODELO_EXPORTED,
            "occurred_at": _T0,
            "actor": "legacy-emitter",
            "object_type": BucketEventObjectType.CALCULATION_REVISION,
            "object_id": "d" * 64,
            "payload": {"modelo": "130", "year": str(_anchor_year()), "period": "1T"},
        }
        emit_bucket_events(
            repository=bv_repo,
            events=(
                BucketEvent(
                    event_id=derive_bucket_event_id(**fields),
                    payload_version=1,
                    **fields,
                ),
            ),
        )

        narrowed = _history(repos, "130", filing_year=_anchor_year())

        assert [event.actor for event in narrowed.events] == ["legacy-emitter"]
