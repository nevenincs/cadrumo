"""SQL store of one profile's operation run index, beside its secure objects.

The rows carry what the shared journal already states in the clear for the
same runs: identity, start time, operation and terminal condition. Reads go
through the repository's session-checked scope and writes through its
sibling-table transaction, so a sealed or moved session reaches neither.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, override

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ....application.operation_history.run_index import (
    UNREADABLE_OPERATION_IDS_MAX,
    OperationRunIndex,
    OperationRunIndexEntry,
    OperationRunIndexView,
    OperationRunPosition,
    OperationRunSelection,
    OperationRunStanding,
)
from ....application.operations.models import OperationId
from ....application.operations.persistence.journal import OperationPersistedSnapshot
from ....core.bucket_pointer import resolve_active_bucket_id
from ....core.logging import get_logger
from ....core.operations import OperationTerminalCondition
from ..storage.runtime_readiness import StorageRuntimeReadinessCode, runtime_not_ready_error
from ..storage.runtime_repository import secure_object_repository_for_active_bucket
from ..storage.sql.secure_objects import SecureObjectRepository
from ..storage.sql.tables import operation_run_index_state_table, operation_run_index_table

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    from sqlalchemy import ColumnElement, Connection

_log = get_logger(__name__)

_RUNS = operation_run_index_table
_STATE = operation_run_index_state_table
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_OWN: Final = OperationRunStanding.OWN.value
_WRITE_CHUNK: Final = 500
_UNSETTLED_LIMIT: Final = 256
"""How many unsettled own runs one read reconciles; in-flight runs are few, so more means stale rows."""


def _microseconds(instant: datetime) -> int:
    return (instant - _EPOCH) // timedelta(microseconds=1)


def _instant(microseconds: int) -> datetime:
    return _EPOCH + timedelta(microseconds=microseconds)


def _row(bucket_id: str, entry: OperationRunIndexEntry) -> dict[str, object]:
    return {
        "bucket_id": bucket_id,
        "operation_id": entry.operation_id,
        "standing": entry.standing.value,
        "started_at_us": 0 if entry.started_at is None else _microseconds(entry.started_at),
        "definition_id": entry.definition_id or "",
        "outcome": None if entry.outcome is None else entry.outcome.value,
    }


def snapshot_run_entry(snapshot: OperationPersistedSnapshot) -> OperationRunIndexEntry:
    """The index entry of a run this profile's custody admitted, as its journal record stands."""
    return OperationRunIndexEntry(
        operation_id=snapshot.operation_id,
        standing=OperationRunStanding.OWN,
        started_at=snapshot.started_at,
        definition_id=snapshot.identity.definition_id,
        outcome=snapshot.terminal_condition,
    )


class OperationRunIndexStore:
    """Synchronous statements over one bucket's index rows."""

    def __init__(self, *, objects: Callable[[], SecureObjectRepository], bucket_id: str) -> None:
        """Bind the store to ``bucket_id``'s rows in the repository ``objects`` opens when first used."""
        self._objects = objects
        self._bucket_id = bucket_id

    def _selected(self, selection: OperationRunSelection) -> list[ColumnElement[bool]]:
        clauses: list[ColumnElement[bool]] = [_RUNS.c.bucket_id == self._bucket_id, _RUNS.c.standing == _OWN]
        if selection.definition_ids is not None:
            clauses.append(_RUNS.c.definition_id.in_(sorted(selection.definition_ids)))
        if selection.outcome is not None:
            clauses.append(_RUNS.c.outcome == selection.outcome.value)
        if selection.started_from is not None:
            clauses.append(_RUNS.c.started_at_us >= _microseconds(selection.started_from))
        if selection.started_before is not None:
            clauses.append(_RUNS.c.started_at_us < _microseconds(selection.started_before))
        return clauses

    def view(self) -> OperationRunIndexView:
        """Read the witness, the operations the own runs executed, the unaccounted tallies and the unsettled runs."""
        mine = _RUNS.c.bucket_id == self._bucket_id
        with self._objects().guarded_session_scope() as session:
            indexed = session.execute(
                select(_STATE.c.journal_indexed).where(_STATE.c.bucket_id == self._bucket_id)
            ).scalar_one_or_none()
            tallies = {
                str(standing): int(total)
                for standing, total in session.execute(
                    select(_RUNS.c.standing, func.count())
                    .where(mine, _RUNS.c.standing != _OWN)
                    .group_by(_RUNS.c.standing)
                )
            }
            unreadable_ids = session.execute(
                select(_RUNS.c.operation_id)
                .where(mine, _RUNS.c.standing == OperationRunStanding.UNREADABLE.value)
                .order_by(_RUNS.c.operation_id)
                .limit(UNREADABLE_OPERATION_IDS_MAX)
            ).scalars()
            definitions = session.execute(
                select(_RUNS.c.definition_id).where(mine, _RUNS.c.standing == _OWN).distinct()
            ).scalars()
            unsettled = session.execute(
                select(_RUNS.c.operation_id)
                .where(mine, _RUNS.c.standing == _OWN, _RUNS.c.outcome.is_(None))
                .order_by(_RUNS.c.started_at_us.desc(), _RUNS.c.operation_id.desc())
                .limit(_UNSETTLED_LIMIT)
            ).scalars()
            return OperationRunIndexView(
                journal_indexed=bool(indexed),
                definition_ids=tuple(sorted(str(definition) for definition in definitions)),
                unreadable=tallies.get(OperationRunStanding.UNREADABLE.value, 0),
                unreadable_ids=tuple(str(operation_id) for operation_id in unreadable_ids),
                unverifiable=tallies.get(OperationRunStanding.UNVERIFIABLE.value, 0),
                unsettled=tuple(str(operation_id) for operation_id in unsettled),
            )

    def record(self, entries: Sequence[OperationRunIndexEntry]) -> None:
        """Write each entry, replacing an entry of the same run."""
        rows = [_row(self._bucket_id, entry) for entry in entries]
        if not rows:
            return

        def write(session: Connection) -> None:
            upsert = sqlite_insert(_RUNS)
            statement = upsert.on_conflict_do_update(
                index_elements=[_RUNS.c.bucket_id, _RUNS.c.operation_id],
                set_={
                    "standing": upsert.excluded.standing,
                    "started_at_us": upsert.excluded.started_at_us,
                    "definition_id": upsert.excluded.definition_id,
                    # A scan that read a run before it settled never erases the outcome its settlement wrote.
                    "outcome": func.coalesce(upsert.excluded.outcome, _RUNS.c.outcome),
                },
            )
            for start in range(0, len(rows), _WRITE_CHUNK):
                session.execute(statement, rows[start : start + _WRITE_CHUNK])

        self._objects().write_transaction(write)

    def withdraw(self, operation_id: OperationId) -> None:
        """Remove the entry of a run whose journal record was not created."""

        def write(session: Connection) -> None:
            session.execute(
                _RUNS.delete().where(_RUNS.c.bucket_id == self._bucket_id, _RUNS.c.operation_id == operation_id)
            )

        self._objects().write_transaction(write)

    def mark_journal_indexed(self) -> None:
        """Witness that every record that predates the index has been recorded."""

        def write(session: Connection) -> None:
            session.execute(
                sqlite_insert(_STATE)
                .values(bucket_id=self._bucket_id, journal_indexed=1)
                .on_conflict_do_update(index_elements=[_STATE.c.bucket_id], set_={"journal_indexed": 1})
            )

        self._objects().write_transaction(write)

    def settle(self, outcomes: Mapping[OperationId, OperationTerminalCondition]) -> None:
        """Record how each named own run settled; a run the index does not hold is left out."""
        if not outcomes:
            return

        def write(session: Connection) -> None:
            for operation_id, outcome in sorted(outcomes.items()):
                session.execute(
                    update(_RUNS)
                    .where(_RUNS.c.bucket_id == self._bucket_id, _RUNS.c.operation_id == operation_id)
                    .values(outcome=outcome.value)
                )

        self._objects().write_transaction(write)

    def count(self, selection: OperationRunSelection) -> int:
        """Count the own runs ``selection`` covers."""
        with self._objects().guarded_session_scope() as session:
            return int(
                session.execute(select(func.count()).select_from(_RUNS).where(*self._selected(selection))).scalar_one()
            )

    def page(
        self, selection: OperationRunSelection, *, after: OperationRunPosition | None, limit: int
    ) -> tuple[OperationRunIndexEntry, ...]:
        """Return up to ``limit`` own runs ``selection`` covers, newest first, strictly after ``after``."""
        clauses = self._selected(selection)
        if after is not None:
            started, operation_id = _microseconds(after[0]), after[1]
            clauses.append(
                or_(
                    _RUNS.c.started_at_us < started,
                    and_(_RUNS.c.started_at_us == started, _RUNS.c.operation_id < operation_id),
                )
            )
        with self._objects().guarded_session_scope() as session:
            rows = session.execute(
                select(_RUNS.c.operation_id, _RUNS.c.started_at_us, _RUNS.c.definition_id, _RUNS.c.outcome)
                .where(*clauses)
                .order_by(_RUNS.c.started_at_us.desc(), _RUNS.c.operation_id.desc())
                .limit(limit)
            ).all()
        return tuple(
            OperationRunIndexEntry(
                operation_id=str(operation_id),
                standing=OperationRunStanding.OWN,
                started_at=_instant(int(started_at_us)),
                definition_id=str(definition_id),
                outcome=None if outcome is None else OperationTerminalCondition(outcome),
            )
            for operation_id, started_at_us, definition_id, outcome in rows
        )


class OperationRunIndexRepository(OperationRunIndex):
    """The index port over :class:`OperationRunIndexStore`, each call on a worker thread."""

    def __init__(self, store: OperationRunIndexStore) -> None:
        """Serve ``store``."""
        self._store = store

    @override
    async def view(self) -> OperationRunIndexView:
        return await asyncio.to_thread(self._store.view)

    @override
    async def record(self, entries: Sequence[OperationRunIndexEntry]) -> None:
        await asyncio.to_thread(self._store.record, entries)

    @override
    async def mark_journal_indexed(self) -> None:
        await asyncio.to_thread(self._store.mark_journal_indexed)

    @override
    async def settle(self, outcomes: Mapping[OperationId, OperationTerminalCondition]) -> None:
        await asyncio.to_thread(self._store.settle, outcomes)

    @override
    async def count(self, selection: OperationRunSelection) -> int:
        return await asyncio.to_thread(self._store.count, selection)

    @override
    async def page(
        self, selection: OperationRunSelection, *, after: OperationRunPosition | None, limit: int
    ) -> tuple[OperationRunIndexEntry, ...]:
        return await asyncio.to_thread(self._store.page, selection, after=after, limit=limit)


class ActiveProfileRunIndexer:
    """Keep the active profile's run index in step with the runs its worker journals.

    A run is indexed before its journal record is created and again when it
    settles, so the index never lacks a record the journal holds. An entry
    whose record was not created names an absent record, which a history
    read passes over. Only a run whose admission record the profile's custody
    stored is indexed: that record is what later proves the run.
    """

    def __init__(self, store: Callable[[], OperationRunIndexStore]) -> None:
        """Index into the store ``store`` binds to the profile active when a run is journaled."""
        self._store = store

    async def admitted(self, snapshot: OperationPersistedSnapshot) -> bool:
        """Index a run about to be journaled; answer whether it was indexed."""
        if snapshot.admission_provenance_reference is None:
            return False
        await asyncio.to_thread(self._record, snapshot)
        return True

    async def withdrawn(self, operation_id: OperationId) -> None:
        """Drop the entry of a run whose journal record was not created."""
        await asyncio.to_thread(lambda: self._store().withdraw(operation_id))

    async def settled(self, snapshot: OperationPersistedSnapshot) -> None:
        """Record a settled run's outcome.

        The settlement is already durable, so a failure here is logged and
        left to the next history read, which settles the entry from the record.
        """
        if snapshot.admission_provenance_reference is None:
            return
        try:
            await asyncio.to_thread(self._record, snapshot)
        except Exception:  # the journal holds the settlement; the index is repaired from it on the next read
            _log.warning("operation run index not updated at settlement operation=%s", snapshot.operation_id)

    def _record(self, snapshot: OperationPersistedSnapshot) -> None:
        self._store().record((snapshot_run_entry(snapshot),))


def active_profile_run_indexer() -> ActiveProfileRunIndexer:
    """Index into whichever profile is active when a run is journaled, as its admission custody is resolved."""

    def store() -> OperationRunIndexStore:
        bucket_id = resolve_active_bucket_id()
        if bucket_id is None:
            raise runtime_not_ready_error(StorageRuntimeReadinessCode.NO_ACTIVE_SESSION)
        return OperationRunIndexStore(objects=secure_object_repository_for_active_bucket, bucket_id=bucket_id)

    return ActiveProfileRunIndexer(store)


__all__ = [
    "ActiveProfileRunIndexer",
    "OperationRunIndexRepository",
    "OperationRunIndexStore",
    "active_profile_run_indexer",
    "snapshot_run_entry",
]
