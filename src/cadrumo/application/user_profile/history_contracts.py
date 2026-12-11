"""Typed public and private contracts for exact-profile history reads.

The history returns each event's payload, a name-and-value list every producer
in the application fills as it sees fit. The timeline serves the same events
without that payload. Both serve a page at a time, newest recorded first.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.hex import Hex64Str
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.time.utc import validate_utc_aware
from ...domain.buckets.event import (
    BUCKET_ACTOR_LABEL_MAX_LENGTH,
    BucketEvent,
    BucketEventObjectType,
    BucketEventType,
)
from ..bucket_event_projection import BucketEventProjection
from ..operations.page_contract import PageRequest, PageResult

_FilterValue = Annotated[str, Field(min_length=1, max_length=4096)]


class ProfileHistoryRequest(PageRequest):
    """An explicit profile target, the inclusive history filters and the page asked for.

    ``cursor`` is the ``next_cursor`` of the page before; it continues only a
    read with the same filters.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    event_types: tuple[BucketEventType, ...] | None = None
    since: datetime | None = None
    until: datetime | None = None
    object_id: _FilterValue | None = None
    actor: _FilterValue | None = None

    @field_validator("since", "until")
    @classmethod
    @pydantic_validation_boundary
    def _filters_are_utc(cls, value: datetime | None) -> datetime | None:
        return validate_utc_aware(value) if value is not None else None

    @model_validator(mode="after")
    def _valid_range(self) -> Self:
        _require_profile_history_range(self.since, self.until)
        return self


class ProfileHistoryProjection(PageResult[BucketEventProjection]):
    """One page of the selected events with every canonical field, newest recorded first, and its filters."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    event_types: tuple[BucketEventType, ...] | None = None
    since: datetime | None = None
    until: datetime | None = None
    object_id: _FilterValue | None = None
    actor: _FilterValue | None = None

    @field_validator("since", "until")
    @classmethod
    @pydantic_validation_boundary
    def _filters_are_utc(cls, value: datetime | None) -> datetime | None:
        return validate_utc_aware(value) if value is not None else None

    @model_validator(mode="after")
    def _exact_filtered_history(self) -> Self:
        _require_profile_history_range(self.since, self.until)
        if len({event.event_id for event in self.items}) != len(self.items):
            raise ValueError("profile history repeats an event")
        for event in self.items:
            _require_event_matches_profile_history(self, event)
        return self


class ProfileHistoryExecutionResult(BaseModel):
    """Private encrypted operand retained until the current result release."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    projection: ProfileHistoryProjection


class ProfileTimelineEvent(BaseModel):
    """One event's identity, kind, instant, actor and subject, without its payload."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    event_id: Hex64Str
    event_type: BucketEventType
    occurred_at: datetime
    actor: str = Field(min_length=1, max_length=BUCKET_ACTOR_LABEL_MAX_LENGTH)
    object_type: BucketEventObjectType
    object_id: str = Field(min_length=1, max_length=128)
    withheld_detail_count: int = Field(ge=0)

    @field_validator("occurred_at")
    @classmethod
    @pydantic_validation_boundary
    def _occurred_at_is_utc(cls, value: datetime) -> datetime:
        return validate_utc_aware(value)

    @classmethod
    def from_event(cls, event: BucketEvent) -> Self:
        """Copy the event's declared facts and count the payload entries left in custody."""
        return cls(
            event_id=event.event_id,
            event_type=event.event_type,
            occurred_at=event.occurred_at,
            actor=event.actor,
            object_type=event.object_type,
            object_id=event.object_id,
            withheld_detail_count=len(event.payload),
        )


class ProfileHistoryTimelineProjection(PageResult[ProfileTimelineEvent]):
    """One page of the selected events' declared facts, newest recorded first, and the filters that selected them."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    event_types: tuple[BucketEventType, ...] | None = None
    since: datetime | None = None
    until: datetime | None = None
    object_id: _FilterValue | None = None
    actor: _FilterValue | None = None

    @field_validator("since", "until")
    @classmethod
    @pydantic_validation_boundary
    def _filters_are_utc(cls, value: datetime | None) -> datetime | None:
        return validate_utc_aware(value) if value is not None else None

    @model_validator(mode="after")
    def _exact_filtered_timeline(self) -> Self:
        _require_profile_history_range(self.since, self.until)
        if len({event.event_id for event in self.items}) != len(self.items):
            raise ValueError("profile timeline repeats an event")
        if any(not self._selects(event) for event in self.items):
            raise ValueError("profile timeline event does not match its filters")
        return self

    def _selects(self, event: ProfileTimelineEvent) -> bool:
        return not (
            (self.event_types is not None and event.event_type not in self.event_types)
            or (self.since is not None and event.occurred_at < self.since)
            or (self.until is not None and event.occurred_at > self.until)
            or (self.object_id is not None and event.object_id != self.object_id)
            or (self.actor is not None and event.actor != self.actor)
        )


class ProfileHistoryTimelineExecutionResult(BaseModel):
    """Private encrypted operand retained until the current timeline release."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    projection: ProfileHistoryTimelineProjection


def _require_profile_history_range(since: datetime | None, until: datetime | None) -> None:
    if since is not None and until is not None and since > until:
        raise ValueError("profile history since is after until")


def _require_event_matches_profile_history(projection: ProfileHistoryProjection, event: BucketEventProjection) -> None:
    _require_history_event_profile(projection.profile_id, event)
    _require_history_event_type(projection.event_types, event)
    _require_history_event_since(projection.since, event)
    _require_history_event_until(projection.until, event)
    _require_history_event_object(projection.object_id, event)
    _require_history_event_actor(projection.actor, event)


def _require_history_event_profile(profile_id: UUID, event: BucketEventProjection) -> None:
    if event.bucket_id != profile_id:
        raise ValueError("profile history event does not match its profile or filters")


def _require_history_event_type(event_types: tuple[BucketEventType, ...] | None, event: BucketEventProjection) -> None:
    if event_types is not None and event.event_type not in event_types:
        raise ValueError("profile history event does not match its profile or filters")


def _require_history_event_since(since: datetime | None, event: BucketEventProjection) -> None:
    if since is not None and event.occurred_at < since:
        raise ValueError("profile history event does not match its profile or filters")


def _require_history_event_until(until: datetime | None, event: BucketEventProjection) -> None:
    if until is not None and event.occurred_at > until:
        raise ValueError("profile history event does not match its profile or filters")


def _require_history_event_object(object_id: str | None, event: BucketEventProjection) -> None:
    if object_id is not None and event.object_id != object_id:
        raise ValueError("profile history event does not match its profile or filters")


def _require_history_event_actor(actor: str | None, event: BucketEventProjection) -> None:
    if actor is not None and event.actor != actor:
        raise ValueError("profile history event does not match its profile or filters")


def event_matches_profile_history_request(event: BucketEvent, payload: ProfileHistoryRequest) -> bool:
    """Apply the request's event kinds and inclusive filter bounds to one event of the profile."""
    return not (
        (payload.event_types is not None and event.event_type not in payload.event_types)
        or (payload.since is not None and event.occurred_at < payload.since)
        or (payload.until is not None and event.occurred_at > payload.until)
        or (payload.object_id is not None and event.object_id != payload.object_id)
        or (payload.actor is not None and event.actor != payload.actor)
    )


__all__ = [
    "ProfileHistoryExecutionResult",
    "ProfileHistoryProjection",
    "ProfileHistoryRequest",
    "ProfileHistoryTimelineExecutionResult",
    "ProfileHistoryTimelineProjection",
    "ProfileTimelineEvent",
    "event_matches_profile_history_request",
]
