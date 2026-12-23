"""Durable filesystem owner leases for supervised operations."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, override

from pydantic import BaseModel, model_validator

from ....application.journal_repository import JournalRepositoryBase
from ....application.operations.models import OperationId
from ....application.operations.persistence.journal import OperationLeaseRepository
from ....application.operations.persistence.leases import (
    OperationConflictScopeReference,
    OperationLeaseDisposition,
    OperationLeaseObservation,
    OperationLeaseObservationDisposition,
    OperationLeaseResult,
    OperationOwnerLease,
)
from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.external_constants import UTF_8_ENCODING
from ....core.link_safety import is_link_like
from ....core.locks import exclusive_file_lock
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.storage_taxonomy import StorageCategory
from ....core.storage_taxonomy_locations import storage_location
from ....core.time.utc import validate_utc_aware
from ..storage.errors import RepositoryError

_LEASE_SUFFIX = ".lease.json"


class _OperationLeaseRecord(BaseModel):
    """One versioned credential-free durable lease state."""

    model_config = STRICT_FROZEN_CONFIG

    schema_version: Literal[2] = 2
    scope_ref: OperationConflictScopeReference
    operation_id: OperationId
    recorded_at: datetime
    lease: OperationOwnerLease | None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_record(self) -> _OperationLeaseRecord:
        validate_utc_aware(self.recorded_at)
        if self.lease is not None:
            if self.lease.operation_id != self.operation_id:
                raise ValueError("durable operation lease record identity does not match its lease")
            if self.lease.scope_ref != self.scope_ref:
                raise ValueError("durable operation lease record scope does not match its lease")
            if self.lease.acquired_at > self.recorded_at:
                raise ValueError("durable operation lease record precedes lease acquisition")
        return self

    @property
    def started_at(self) -> datetime:
        """Provide the ordering field required by the journal substrate."""
        return self.recorded_at


def _smallest_held_record_bytes() -> int:
    """Return the size of the shortest record that holds a lease, written as the journal substrate writes records.

    Identifiers are fixed-width and the timestamps here take their shortest
    serialized form, so every record that holds a lease is at least this long,
    while one that holds none is hundreds of bytes shorter.
    """
    instant = datetime.min.replace(tzinfo=UTC)
    identifier = "0" * 64
    record = _OperationLeaseRecord(
        scope_ref=identifier,
        operation_id=identifier,
        recorded_at=instant,
        lease=OperationOwnerLease(
            operation_id=identifier,
            scope_ref=identifier,
            owner_id=identifier,
            token=identifier,
            acquired_at=instant,
            expires_at=instant + timedelta(seconds=1),
        ),
    )
    return len(record.model_dump_json(indent=2).encode(UTF_8_ENCODING)) + len("\n")


_SMALLEST_HELD_RECORD_BYTES: Final = _smallest_held_record_bytes()


def _listed_size(entry: os.DirEntry[str]) -> int | None:
    """Return the size the directory listing reports for ``entry``, or ``None`` when it reports none."""
    try:
        return entry.stat(follow_symlinks=False).st_size
    except OSError:
        return None


def _records_released_lease(path: Path) -> bool:
    """Tell whether a scope record decodes to an object whose ``lease`` member is null."""
    try:
        payload = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    return isinstance(payload, dict) and "lease" in payload and payload["lease"] is None


class OperationLeaseStorage(JournalRepositoryBase[_OperationLeaseRecord]):
    """Shared operation-journal-root lease storage and lock authority.

    The journal adapter uses the non-locking current-lease read only while it
    already holds this same repository lock.  Lease transitions acquire that
    lock here, preventing a nested acquisition around journal commits.
    """

    def __init__(self, *, storage_root: Path) -> None:
        """Bind the shared lease record store to the configured storage root."""
        super().__init__(
            journal_dirname=storage_location(StorageCategory.OPERATION_JOURNAL).subpath,
            storage_root=storage_root,
            parse_operation=_OperationLeaseRecord.model_validate_json,
            error_type=RepositoryError,
            not_found_type=RepositoryError,
            corrupt_type=RepositoryError,
            subject="operation lease",
            id_subject="operation",
        )

    @override
    def path_for(self, operation_id: str) -> Path:
        """Keep one lease record beside journals, using the supplied conflict-scope key."""
        return super().path_for(operation_id).with_suffix(_LEASE_SUFFIX)

    def ensure_root(self) -> None:
        """Materialize the canonical secure journal root before locking it."""
        self._ensure_root()

    def refuse_retired_operation_path(
        self,
        *,
        scope_ref: OperationConflictScopeReference,
        operation_id: OperationId,
    ) -> None:
        """Refuse a superseded operation-keyed path without opening its bytes."""
        current_path = self.path_for(scope_ref)
        retired_path = super().path_for(operation_id).with_suffix(_LEASE_SUFFIX)
        if retired_path != current_path and os.path.lexists(retired_path):
            raise RepositoryError("operation lease has a retired operation-keyed path")

    def _record_unlocked(self, scope_ref: OperationConflictScopeReference) -> _OperationLeaseRecord | None:
        """Load one current-format scope record while the caller owns :attr:`lock_target`."""
        path = self.path_for(scope_ref)
        if not os.path.lexists(path):
            return None
        if is_link_like(path):
            raise RepositoryError(f"operation lease path cannot be a link: {scope_ref}")
        try:
            record = _OperationLeaseRecord.model_validate_json(path.read_bytes())
        except (OSError, ValueError) as exc:
            raise RepositoryError(f"invalid operation lease {scope_ref}") from exc
        if record.scope_ref != scope_ref:
            raise RepositoryError("durable operation lease filename scope does not match payload")
        return record

    def root_exists(self) -> bool:
        """Report whether the journal root exists and is a valid location, creating nothing."""
        return self._validate_existing_root()

    def held_unlocked(self) -> tuple[OperationOwnerLease, ...]:
        """Return every lease a scope record still holds, while the caller owns :attr:`lock_target`.

        A released scope keeps its record with no lease and is not returned.
        Every scope ever leased keeps a record, so released ones far outnumber
        held ones: a record the listing reports shorter than any record that
        holds a lease is not opened, which keeps the cost to the records that
        may hold one. Of those, one decoding to a null ``lease`` member is
        released; every other is read and validated in full, and an
        unreadable one refuses the whole listing, as a single read does.
        """
        if not self._validate_existing_root():
            return ()
        held: list[OperationOwnerLease] = []
        with os.scandir(self.root) as entries:
            # The listing reports links itself; a link is never read here, only refused by the full read.
            names = sorted(
                (entry.name, entry.is_symlink() or entry.is_junction(), _listed_size(entry))
                for entry in entries
                if entry.name.endswith(_LEASE_SUFFIX)
            )
        for name, linked, size in names:
            if not linked and size is not None and size < _SMALLEST_HELD_RECORD_BYTES:
                continue
            if not linked and _records_released_lease(self.root / name):
                continue
            record = self._record_unlocked(name.removesuffix(_LEASE_SUFFIX))
            if record is not None and record.lease is not None:
                held.append(record.lease)
        return tuple(held)

    def current_unlocked(self, scope_ref: OperationConflictScopeReference) -> OperationOwnerLease | None:
        """Load the scope's exact lease state while the caller owns ``lock_target``."""
        record = self._record_unlocked(scope_ref)
        return None if record is None else record.lease

    def replace_unlocked(
        self,
        scope_ref: OperationConflictScopeReference,
        operation_id: OperationId,
        lease: OperationOwnerLease | None,
        *,
        observed_at: datetime,
    ) -> None:
        """Atomically replace one lease state while the caller owns the lock."""
        if lease is not None and (lease.scope_ref != scope_ref or lease.operation_id != operation_id):
            raise RepositoryError("durable operation lease replacement does not match its scope and operation identity")
        record = _OperationLeaseRecord(
            scope_ref=scope_ref,
            operation_id=operation_id,
            recorded_at=observed_at,
            lease=lease,
        )
        self._write(self.path_for(scope_ref), record)

    def require_live_exact_unlocked(
        self,
        *,
        scope_ref: OperationConflictScopeReference,
        operation_id: OperationId,
        lease: OperationOwnerLease,
        observed_at: datetime,
    ) -> None:
        """Refuse a journal writer without the exact live scope-and-operation lease."""
        validate_utc_aware(observed_at)
        if lease.scope_ref != scope_ref or lease.operation_id != operation_id:
            raise RepositoryError(
                "operation journal commit lease does not match its supplied scope and operation identity"
            )
        record = self._record_unlocked(scope_ref)
        if record is None or record.lease is None:
            raise RepositoryError("operation journal commit requires a current durable operation lease")
        if record.operation_id != operation_id:
            raise RepositoryError("operation journal commit lease does not match the current scope operation identity")
        current = record.lease
        if current != lease:
            raise RepositoryError("operation journal commit lease is not the exact current durable operation lease")
        if current.acquired_at > observed_at:
            raise RepositoryError("operation journal commit lease is not yet active at the supplied evidence time")
        if current.expires_at <= observed_at:
            raise RepositoryError("operation journal commit lease is expired at the supplied evidence time")


class OperationLeaseFilesystemRepository(OperationLeaseRepository):
    """Caller-clocked durable owner-lease port over the operation journal root.

    Each transition runs its lock wait and file access on a worker thread, so
    the awaiting event loop is never parked on lease contention or disk.
    """

    def __init__(self, *, storage_root: Path) -> None:
        """Bind the durable lease port to the configured storage root."""
        self._storage = OperationLeaseStorage(storage_root=storage_root)

    @override
    async def inspect(
        self,
        scope_ref: OperationConflictScopeReference,
        operation_id: OperationId,
        *,
        observed_at: datetime,
    ) -> OperationLeaseObservation:
        """Return absent, active, or expired durable lease state at ``observed_at``."""
        return await asyncio.to_thread(self._inspect, scope_ref, operation_id, observed_at)

    async def held(self) -> tuple[OperationOwnerLease, ...]:
        """Return every lease still recorded in this root, read under one lock hold."""
        return await asyncio.to_thread(self._held)

    @override
    async def acquire(self, candidate: OperationOwnerLease, *, observed_at: datetime) -> OperationLeaseResult:
        """Acquire only an absent lease; live and expired predecessors remain unchanged."""
        return await asyncio.to_thread(self._acquire, candidate, observed_at)

    @override
    async def compare_and_swap(
        self,
        predecessor: OperationOwnerLease,
        successor: OperationOwnerLease,
        *,
        observed_at: datetime,
    ) -> OperationLeaseResult:
        """Renew an exact live owner or take over an exact expired owner."""
        if predecessor.scope_ref != successor.scope_ref:
            raise ValueError("operation lease compare-and-swap cannot change conflict scope")
        return await asyncio.to_thread(self._compare_and_swap, predecessor, successor, observed_at)

    @override
    async def release(self, predecessor: OperationOwnerLease, *, observed_at: datetime) -> OperationLeaseResult:
        """Release only the exact current lease and persist its absent successor."""
        return await asyncio.to_thread(self._release, predecessor, observed_at)

    def _held(self) -> tuple[OperationOwnerLease, ...]:
        # A root that never held a journal has no lease, and listing it creates nothing.
        if not self._storage.root_exists():
            return ()
        self._storage.ensure_root()
        with exclusive_file_lock(self._storage.lock_target):
            return self._storage.held_unlocked()

    def _inspect(
        self,
        scope_ref: OperationConflictScopeReference,
        operation_id: OperationId,
        observed_at: datetime,
    ) -> OperationLeaseObservation:
        self._storage.ensure_root()
        with exclusive_file_lock(self._storage.lock_target):
            self._storage.refuse_retired_operation_path(
                scope_ref=scope_ref,
                operation_id=operation_id,
            )
            current = self._storage.current_unlocked(scope_ref)
            if current is None:
                return OperationLeaseObservation(
                    scope_ref=scope_ref,
                    operation_id=operation_id,
                    disposition=OperationLeaseObservationDisposition.ABSENT,
                    observed_at=observed_at,
                )
            disposition = current.observation_at(observed_at)
            return OperationLeaseObservation(
                scope_ref=scope_ref,
                operation_id=operation_id,
                disposition=disposition,
                observed_at=observed_at,
                current=current,
            )

    def _acquire(self, candidate: OperationOwnerLease, observed_at: datetime) -> OperationLeaseResult:
        self._storage.ensure_root()
        with exclusive_file_lock(self._storage.lock_target):
            self._storage.refuse_retired_operation_path(
                scope_ref=candidate.scope_ref,
                operation_id=candidate.operation_id,
            )
            current = self._storage.current_unlocked(candidate.scope_ref)
            if current is None:
                result = OperationLeaseResult(
                    scope_ref=candidate.scope_ref,
                    operation_id=candidate.operation_id,
                    disposition=OperationLeaseDisposition.ACQUIRED,
                    observed_at=observed_at,
                    current=candidate,
                )
                self._storage.replace_unlocked(
                    candidate.scope_ref,
                    candidate.operation_id,
                    candidate,
                    observed_at=observed_at,
                )
                return result
            if current.expires_at > observed_at:
                return OperationLeaseResult(
                    scope_ref=candidate.scope_ref,
                    operation_id=candidate.operation_id,
                    disposition=OperationLeaseDisposition.CONFLICT,
                    observed_at=observed_at,
                    current=current,
                )
            return OperationLeaseResult(
                scope_ref=candidate.scope_ref,
                operation_id=candidate.operation_id,
                disposition=OperationLeaseDisposition.EXPIRED,
                observed_at=observed_at,
                predecessor=current,
            )

    def _compare_and_swap(
        self,
        predecessor: OperationOwnerLease,
        successor: OperationOwnerLease,
        observed_at: datetime,
    ) -> OperationLeaseResult:
        self._storage.ensure_root()
        with exclusive_file_lock(self._storage.lock_target):
            current = self._storage.current_unlocked(predecessor.scope_ref)
            if current is None or current != predecessor:
                return OperationLeaseResult(
                    scope_ref=predecessor.scope_ref,
                    operation_id=predecessor.operation_id,
                    disposition=OperationLeaseDisposition.OWNER_LOST,
                    observed_at=observed_at,
                    predecessor=predecessor,
                    current=current,
                )
            disposition = current.succession_at(observed_at)
            result = OperationLeaseResult(
                scope_ref=predecessor.scope_ref,
                operation_id=successor.operation_id,
                disposition=disposition,
                observed_at=observed_at,
                predecessor=predecessor,
                current=successor,
            )
            self._storage.replace_unlocked(
                predecessor.scope_ref,
                successor.operation_id,
                successor,
                observed_at=observed_at,
            )
            return result

    def _release(self, predecessor: OperationOwnerLease, observed_at: datetime) -> OperationLeaseResult:
        self._storage.ensure_root()
        with exclusive_file_lock(self._storage.lock_target):
            current = self._storage.current_unlocked(predecessor.scope_ref)
            if current is None or current != predecessor:
                return OperationLeaseResult(
                    scope_ref=predecessor.scope_ref,
                    operation_id=predecessor.operation_id,
                    disposition=OperationLeaseDisposition.OWNER_LOST,
                    observed_at=observed_at,
                    predecessor=predecessor,
                    current=current,
                )
            result = OperationLeaseResult(
                scope_ref=predecessor.scope_ref,
                operation_id=predecessor.operation_id,
                disposition=OperationLeaseDisposition.RELEASED,
                observed_at=observed_at,
                predecessor=predecessor,
            )
            self._storage.replace_unlocked(
                predecessor.scope_ref,
                predecessor.operation_id,
                None,
                observed_at=observed_at,
            )
            return result


__all__ = ["OperationLeaseFilesystemRepository", "OperationLeaseStorage"]
