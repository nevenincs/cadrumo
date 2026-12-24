"""The per-profile index a history read pages instead of scanning the shared journal.

The journal is one record per run for the whole installation, so finding one
profile's runs by reading it costs every run ever recorded. The index names,
in the profile's own store, each run its custody admitted with the public
facts a page is ordered and narrowed by. It only routes: every listed run is
still read from its journal record and proven by the profile's admission
record.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final, Protocol

from ...core.operations import OperationTerminalCondition
from ..operations.models import OperationDefinitionId, OperationId

UNREADABLE_OPERATION_IDS_MAX: Final = 100
"""How many unreadable records a history read names; their count stays complete."""


class OperationRunStanding(StrEnum):
    """What a profile's custody could establish about one journal record."""

    OWN = "own"
    UNVERIFIABLE = "unverifiable"
    UNREADABLE = "unreadable"


@dataclass(frozen=True, slots=True)
class OperationRunIndexEntry:
    """One indexed record; an unreadable record has no start and names no operation."""

    operation_id: OperationId
    standing: OperationRunStanding
    started_at: datetime | None
    definition_id: OperationDefinitionId | None
    outcome: OperationTerminalCondition | None


@dataclass(frozen=True, slots=True)
class OperationRunSelection:
    """Which of the profile's own runs a page and its count cover; every bound is optional."""

    definition_ids: frozenset[OperationDefinitionId] | None = None
    outcome: OperationTerminalCondition | None = None
    started_from: datetime | None = None
    started_before: datetime | None = None


@dataclass(frozen=True, slots=True)
class OperationRunIndexView:
    """What the index holds besides its pages.

    ``journal_indexed`` is false until the records that predate the index have
    been read into it once. ``unsettled`` names own runs the index has no
    outcome for, newest first and bounded. ``unreadable`` counts every record
    that could not be read; ``unreadable_ids`` names the first
    :data:`UNREADABLE_OPERATION_IDS_MAX` of them in identifier order.
    """

    journal_indexed: bool
    definition_ids: tuple[OperationDefinitionId, ...]
    unreadable: int
    unreadable_ids: tuple[OperationId, ...]
    unverifiable: int
    unsettled: tuple[OperationId, ...]


type OperationRunPosition = tuple[datetime, OperationId]
"""A run's place in the newest-first order of start time then identity."""


class OperationRunIndex(Protocol):
    """One profile's run index. Every call refuses as its store does when the store cannot be read."""

    async def view(self) -> OperationRunIndexView:
        """Describe the index as it stands."""
        ...

    async def record(self, entries: Sequence[OperationRunIndexEntry]) -> None:
        """Write each entry, replacing an entry of the same run."""
        ...

    async def mark_journal_indexed(self) -> None:
        """Witness that every record that predates the index has been recorded."""
        ...

    async def settle(self, outcomes: Mapping[OperationId, OperationTerminalCondition]) -> None:
        """Record how each named own run settled."""
        ...

    async def count(self, selection: OperationRunSelection) -> int:
        """Count the own runs ``selection`` covers."""
        ...

    async def page(
        self, selection: OperationRunSelection, *, after: OperationRunPosition | None, limit: int
    ) -> tuple[OperationRunIndexEntry, ...]:
        """Return up to ``limit`` own runs ``selection`` covers, newest first, strictly after ``after``."""
        ...


__all__ = [
    "UNREADABLE_OPERATION_IDS_MAX",
    "OperationRunIndex",
    "OperationRunIndexEntry",
    "OperationRunIndexView",
    "OperationRunPosition",
    "OperationRunSelection",
    "OperationRunStanding",
]
