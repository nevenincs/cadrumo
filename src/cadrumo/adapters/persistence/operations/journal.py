"""Atomic filesystem implementation of the credential-free operation journal."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, override

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from ....application.journal_repository import JournalBusyError, JournalRepositoryBase
from ....application.operations.event_replay import OperationEventCursor
from ....application.operations.models import (
    OperationDefinitionId,
    OperationId,
    OperationReference,
    OperationRevision,
)
from ....application.operations.persistence.idempotency import OperationIdempotencyClaim
from ....application.operations.persistence.journal import (
    OperationEventStream,
    OperationInventoryLimit,
    OperationJournal,
    OperationObservationCursorAheadError,
    OperationObservationMaterialization,
    OperationObservationReader,
    OperationObservationUnknownOperationError,
    OperationPersistedSnapshot,
    OperationProgressFoldInput,
    OperationRecoveryInventoryDisposition,
    OperationRecoveryInventoryEntry,
    OperationRecoveryInventoryPage,
    OperationUnreadCoordinates,
)
from ....application.operations.persistence.leases import OperationOwnerLease
from ....application.operations.persistence.replay import (
    OperationReplayLimit,
    OperationReplayPage,
    OperationReplayStatus,
)
from ....core.directory_scan import (
    scan_directory,
)
from ....core.errors.error_codes import RETIRED_ERROR_CODE_SUCCESSORS, current_error_code
from ....core.hex import is_hex64
from ....core.identity.digest import ContentDigest
from ....core.locks import exclusive_file_lock
from ....core.logging import get_logger
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.operations import OperationLifecycle
from ....core.storage_taxonomy import StorageCategory
from ....core.storage_taxonomy_locations import storage_location
from ..storage.errors import RepositoryError
from ..storage.master_key.login_handover_journal import handover_journal_path
from .financial_journal_purge import FinancialEditJournalPurgeRefusedError, purge_legacy_financial_edit_journal
from .journal_advance_log import FoldedJournalRecord, advance_line, advance_log_path, fold_advances
from .journal_claim_index import OperationClaimIndex
from .journal_name_index import OperationNameIndex
from .journal_validation import OperationJournalRecord, validate_advance, validate_lease
from .lease import OperationLeaseStorage

_log = get_logger(__name__)


_PARTIAL_RECORD_CONFIG: Final = ConfigDict(strict=True, frozen=True, extra="ignore")

_PROGRESS_MEMBERS: Final = ("revision", "updated_at", "phase_code", "event_cursor", "events")
"""The snapshot members an advance may change while leaving recovery's reading unchanged."""


def _unreadable_reason(error: RepositoryError) -> str:
    """Where and how a record failed validation, naming fields and error types but no value."""
    cause = error.__cause__
    if isinstance(cause, ValidationError):
        failures = (
            f"{'.'.join(str(part) for part in failure['loc'])}:{failure['type']}"
            for failure in cause.errors(include_url=False, include_input=False, include_context=False)
        )
        return ";".join(failures)[:512]
    return type(cause if cause is not None else error).__name__


def _is_progress_alone(current: OperationPersistedSnapshot, successor: OperationPersistedSnapshot) -> bool:
    """Whether an advance only reports progress of an operation already recorded as running.

    Recovery reads a running operation the same whatever phase or progress it
    last reported, so such an advance is appended without waiting for the
    device. Anything else an advance changes (the lifecycle, whether the
    executor was entered, the effect, a cancellation, an interaction) is what
    recovery decides by, and is flushed before its writer continues.
    """
    return (
        current.lifecycle is OperationLifecycle.RUNNING
        and current.model_copy(update={member: getattr(successor, member) for member in _PROGRESS_MEMBERS}) == successor
    )


def _parse_journal_record(raw: str) -> OperationJournalRecord:
    """Validate a stored record, reading a failure code the catalogue has since retired as its successor.

    A record keeps the code it was settled under for as long as it lives; the
    stored bytes are not rewritten. Only a record that fails validation and
    names a retired code is read again with each such code replaced.
    """
    try:
        return OperationJournalRecord.model_validate_json(raw)
    except ValidationError:
        if not any(retired in raw for retired in RETIRED_ERROR_CODE_SUCCESSORS):
            raise
    return OperationJournalRecord.model_validate_json(json.dumps(_with_current_failure_codes(json.loads(raw))))


def _with_current_failure_codes(value: object) -> object:
    if isinstance(value, dict):
        return {
            key: current_error_code(item)
            if key == "failure_error_code" and isinstance(item, str)
            else _with_current_failure_codes(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_with_current_failure_codes(item) for item in value]
    return value


def _foreign_reading(raw: str, cause: BaseException | None) -> tuple[OperationJournalRecord, str] | None:
    """Read a record a newer build wrote, ignoring the members this build does not know, and name them.

    Only a record whose every validation failure is an unknown member is read
    so; the rest of it is validated in full. ``None`` for any other failure.
    The reading drops what it ignores, so it is never written back.
    """
    if not isinstance(cause, ValidationError):
        return None
    failures = cause.errors(include_url=False, include_input=False, include_context=False)
    if not failures or any(failure["type"] != "extra_forbidden" for failure in failures):
        return None
    try:
        document: object = json.loads(raw)
    except ValueError:
        return None
    ignored = sorted({tuple(failure["loc"]) for failure in failures}, key=str)
    if not all(_drop_member(document, location) for location in ignored):
        return None
    try:
        record = _parse_journal_record(json.dumps(document))
    except (ValidationError, ValueError):
        return None
    return record, ";".join(".".join(str(part) for part in location) for location in ignored)[:512]


def _drop_member(document: object, location: tuple[int | str, ...]) -> bool:
    """Remove the member ``location`` names; a step that names no member is a union branch's label, passed over."""
    if not location:
        return False
    *steps, member = location
    current = document
    for step in steps:
        if isinstance(current, dict) and step in current:
            current = current[step]
            continue
        if isinstance(current, list) and isinstance(step, int) and 0 <= step < len(current):
            current = current[step]
            continue
        if not isinstance(step, str):
            return False
    if isinstance(current, dict) and isinstance(member, str) and member in current:
        del current[member]
        return True
    return False


class OperationReplayRequest(BaseModel):
    """Strict adapter-local replay inputs before filesystem access."""

    model_config = STRICT_FROZEN_CONFIG

    cursor: OperationEventCursor
    limit: OperationReplayLimit


class _RecordIdentity(BaseModel):
    """Which operation a record holds and what it was opened for."""

    model_config = _PARTIAL_RECORD_CONFIG

    operation_id: OperationId
    definition_id: OperationDefinitionId


class _RecordSnapshotIdentity(BaseModel):
    """The one snapshot member a record keeps unchanged from its creation."""

    model_config = _PARTIAL_RECORD_CONFIG

    identity: _RecordIdentity


class _RecordDefinition(BaseModel):
    """What a definition index reads of a record: its text is parsed whole, but only its identity is validated."""

    model_config = _PARTIAL_RECORD_CONFIG

    snapshot: _RecordSnapshotIdentity


class _RecordSubjectIdentity(BaseModel):
    """Which operation a record holds, and the definition and subject it was opened for."""

    model_config = _PARTIAL_RECORD_CONFIG

    operation_id: OperationId
    definition_id: OperationDefinitionId
    subject_ref: OperationReference


class _RecordSubjectSnapshot(BaseModel):
    model_config = _PARTIAL_RECORD_CONFIG

    identity: _RecordSubjectIdentity


class _RecordCoordinates(BaseModel):
    """What an unreadable record still names of itself: its identity, the one member it never changes."""

    model_config = _PARTIAL_RECORD_CONFIG

    snapshot: _RecordSubjectSnapshot


class _RecordClaim(BaseModel):
    """The retry key a record was created carrying, and the operation it was bound to."""

    model_config = _PARTIAL_RECORD_CONFIG

    operation_id: OperationId
    key_digest: ContentDigest


class _RecordClaimSnapshot(BaseModel):
    """A record's claim, required so that only a record stating ``null`` reads as carrying none."""

    model_config = _PARTIAL_RECORD_CONFIG

    idempotency_claim: _RecordClaim | None


class _RecordClaimed(BaseModel):
    """What an unreadable record still states of its retry claim, which no advance changes."""

    model_config = _PARTIAL_RECORD_CONFIG

    snapshot: _RecordClaimSnapshot


_DEFINITION_ID: Final = TypeAdapter[OperationDefinitionId](OperationDefinitionId)


class _OperationInventoryRequest(BaseModel):
    """Validate bounded inventory coordinates before touching the filesystem."""

    model_config = STRICT_FROZEN_CONFIG

    after: OperationId | None
    limit: OperationInventoryLimit


_UNSETTLED_INDEX_DIRNAME: Final = "unsettled-operations"


_DEFINITION_INDEX_PREFIX: Final = "definition-"
# The suffix keeps an identifier ending in ".json" from reading as a journal record.
_DEFINITION_INDEX_SUFFIX: Final = ".index"


def _definition_index_dirname(definition_id: OperationDefinitionId) -> str:
    return f"{_DEFINITION_INDEX_PREFIX}{definition_id}{_DEFINITION_INDEX_SUFFIX}"


# Records are captured a bounded batch at a time, so an inventory never holds
# every record's text at once.
_INVENTORY_CAPTURE_BATCH: Final = 128


def replay_page_from_record(
    record: OperationJournalRecord,
    request: OperationReplayRequest,
) -> OperationReplayPage:
    """Build one bounded replay page from the exact record already read."""
    events = tuple(event for event in record.history if event.sequence > request.cursor)[: request.limit]
    if not events:
        return OperationReplayPage(
            status=OperationReplayStatus.CAUGHT_UP,
            requested_cursor=request.cursor,
            events=(),
            next_cursor=request.cursor,
        )
    return OperationReplayPage(
        status=OperationReplayStatus.PAGE,
        requested_cursor=request.cursor,
        events=events,
        next_cursor=events[-1].sequence,
    )


def observation_materialization_from_record(
    record: OperationJournalRecord,
    request: OperationReplayRequest,
) -> OperationObservationMaterialization:
    """Derive every observation fact from one immutable journal record."""
    anchor_cursor = record.snapshot.event_cursor
    if request.cursor > anchor_cursor:
        raise OperationObservationCursorAheadError(
            requested_cursor=request.cursor,
            anchor_cursor=anchor_cursor,
        )
    return OperationObservationMaterialization(
        snapshot=record.snapshot,
        anchor_cursor=anchor_cursor,
        replay=replay_page_from_record(record, request),
        progress_fold=OperationProgressFoldInput(events=record.history),
    )


class SnapshotJournalRepository(JournalRepositoryBase[OperationJournalRecord]):
    """Synchronous atomic substrate specialized to persisted operation snapshots."""

    def __init__(self, *, storage_root: Path) -> None:
        super().__init__(
            journal_dirname=storage_location(StorageCategory.OPERATION_JOURNAL).subpath,
            storage_root=storage_root,
            parse_operation=_parse_journal_record,
            error_type=RepositoryError,
            not_found_type=RepositoryError,
            corrupt_type=RepositoryError,
            subject="operation journal",
            id_subject="operation",
        )
        self._lease_storage = OperationLeaseStorage(storage_root=storage_root)
        self._profile_handover_path = handover_journal_path(storage_root)
        # Late-bound, as every other journal write is, so the index uses the journal's current writer.
        self._claim_index = OperationClaimIndex(
            journal_root=self.root, write_payload=lambda path, payload: self._write_payload(path, payload)
        )
        self._unsettled_index = self._name_index(_UNSETTLED_INDEX_DIRNAME)

    def _name_index(self, dirname: str) -> OperationNameIndex:
        return OperationNameIndex(
            root=self.root / dirname, write_payload=lambda path, payload: self._write_payload(path, payload)
        )

    def _definition_index(self, definition_id: OperationDefinitionId) -> OperationNameIndex:
        return self._name_index(_definition_index_dirname(definition_id))

    @override
    def load(self, operation_id: str) -> OperationJournalRecord:
        """Capture one generation, purge legacy operands exclusively, then validate."""
        record = self.read_existing(operation_id)
        if record is None:
            raise RepositoryError(operation_id)
        return record

    def read_existing(self, operation_id: str) -> OperationJournalRecord | None:
        """Report absence only at capture; later filesystem changes cannot hide corruption."""
        if not self._validate_existing_root():
            return None
        with exclusive_file_lock(self.lock_target):
            try:
                raw = self._read_payload(operation_id)
            except RepositoryError:
                if self.is_absent(operation_id):
                    return None
                raise
        replacement = purge_legacy_financial_edit_journal(raw, operation_id=operation_id)
        if replacement is not None:
            with exclusive_file_lock(self.lock_target):
                if self._read_payload(operation_id) == raw:
                    self._write_purged_payload_unlocked(operation_id, replacement)
                    raw = replacement
                else:
                    # Another writer may already have purged and advanced this
                    # record. Resolve that generation once under exclusion,
                    # rather than overwriting it or retrying without a bound.
                    raw = self._read_purged_payload_unlocked(operation_id)
        # Validation depends only on the captured text. A slow decoder must not
        # exclude writers, and corruption cannot be reclassified by a later deletion.
        return self._decode_payload(operation_id, raw)

    @override
    def _read_payload(self, operation_id: str) -> str:
        """Read the record as it stands: its file with every appended advance applied."""
        return self._read_folded(operation_id).payload

    def _read_folded(self, operation_id: str) -> FoldedJournalRecord:
        # The log is read first: a record rewritten whole between the two reads
        # has absorbed every advance this read holds, and passes over them.
        log = self._read_appended(advance_log_path(self.path_for(operation_id)))
        record = self._read_record_file(operation_id)
        try:
            return fold_advances(record, log)
        except ValueError as exc:
            raise RepositoryError(f"invalid operation journal {operation_id}") from exc

    def _read_record_file(self, operation_id: str) -> str:
        """Read the record's own file, without the advances beside it, refusing one that is not text."""
        try:
            return super()._read_payload(operation_id)
        except UnicodeDecodeError as exc:
            raise RepositoryError(f"invalid operation journal {operation_id}") from exc

    def _write_whole_unlocked(self, operation_id: str, payload: str) -> None:
        """Publish ``payload`` as the whole record, then drop the advances it has absorbed.

        A process that dies between the two leaves a log whose every advance
        is at or below the record's revision, which reads as no log at all.
        """
        path = self.path_for(operation_id)
        self._write_payload(path, payload)
        advance_log_path(path).unlink(missing_ok=True)

    def _load_unlocked(self, operation_id: str) -> OperationJournalRecord:
        return self._decode_payload(operation_id, self._read_purged_payload_unlocked(operation_id))

    def _read_purged_payload_unlocked(self, operation_id: str) -> str:
        """Capture one complete generation; legacy repair remains a locked write."""
        return self._purged_payload_unlocked(operation_id, self._read_payload(operation_id))

    def _purged_payload_unlocked(self, operation_id: str, raw: str) -> str:
        """Purge one generation captured under the journal exclusion the caller still holds."""
        replacement = purge_legacy_financial_edit_journal(raw, operation_id=operation_id)
        if replacement is not None:
            self._write_purged_payload_unlocked(operation_id, replacement)
            raw = replacement
        return raw

    def _write_purged_payload_unlocked(self, operation_id: str, replacement: str) -> None:
        """Publish operand disposal only under journal exclusion, with a bounded refusal."""
        try:
            self._write_whole_unlocked(operation_id, replacement)
        except (OSError, RepositoryError, JournalBusyError):
            raise FinancialEditJournalPurgeRefusedError from None

    def resolve_idempotency(self, claim: OperationIdempotencyClaim) -> str | None:
        """Resolve a durable retry key, refusing one that a record this build cannot read may hold."""
        self._ensure_root()
        with exclusive_file_lock(self.lock_target):
            return self._resolve_idempotency_unlocked(claim)

    def read_observation(
        self,
        operation_id: str,
        request: OperationReplayRequest,
    ) -> OperationObservationMaterialization | None:
        """Capture one locked generation, then decode and materialize that exact text."""
        record = self.read_existing(operation_id)
        if record is None:
            return None
        return observation_materialization_from_record(record, request)

    def is_absent(self, operation_id: str) -> bool:
        """Tell a missing record from a present but unreadable one."""
        path = self.path_for(operation_id)
        return not os.path.lexists(self.root) or not os.path.lexists(path)

    def inventory_page(self, request: _OperationInventoryRequest) -> OperationRecoveryInventoryPage:
        """Classify one ID-ordered page under the same exclusion as journal writes."""
        if not self._validate_existing_root():
            return OperationRecoveryInventoryPage(entries=(), next_cursor=request.after, has_more=False)
        with exclusive_file_lock(self.lock_target):
            operation_ids = self._listed_operation_ids_unlocked()
            selected = tuple(
                operation_id for operation_id in operation_ids if request.after is None or operation_id > request.after
            )
            page_ids = selected[: request.limit]
            return OperationRecoveryInventoryPage(
                entries=self._recovery_inventory_entries(page_ids),
                next_cursor=page_ids[-1] if page_ids else request.after,
                has_more=len(selected) > request.limit,
            )

    def unsettled_inventory(self) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify every record that is not settled, in identifier order and one exclusion.

        Only the records the unsettled index names are read, so the cost follows
        the work under way and not the profile's history. Each is loaded and
        validated in full, so the outcome is the one a read of every record
        would reach for them: the index can only name extra records, which are
        found settled or absent and dropped from it, and never omits one (see
        :meth:`_unsettled_candidates_unlocked`). A settled record is not read
        here; whoever reads it later meets its own refusal.

        A record a newer build wrote, which fails validation only for members
        this build does not know, is classified from the rest of it and
        marked foreign, so recovery knows its lifecycle and what it holds.
        """
        if not self._validate_existing_root():
            return ()
        with exclusive_file_lock(self.lock_target):
            named = self._unsettled_candidates_unlocked()
            if named is None:
                return self._rebuild_unsettled_index_unlocked()
            return self._named_entries_unlocked(
                self._unsettled_index,
                named,
                belongs=lambda entry: entry.disposition is not OperationRecoveryInventoryDisposition.TERMINAL,
                tolerate_foreign=True,
            )

    def _named_entries_unlocked(
        self,
        index: OperationNameIndex,
        named: Sequence[OperationId],
        *,
        belongs: Callable[[OperationRecoveryInventoryEntry], bool],
        tolerate_foreign: bool = False,
    ) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify the named records that belong in ``index``, dropping every other name from it.

        Such a name is of a record that no longer belongs, or of one a create
        named and never wrote, or of one removed since.
        """
        present = tuple(operation_id for operation_id in named if os.path.lexists(self.path_for(operation_id)))
        entries = tuple(
            entry
            for entry in self._recovery_inventory_entries(present, tolerate_foreign=tolerate_foreign)
            if belongs(entry)
        )
        for operation_id in frozenset(named).difference(entry.operation_id for entry in entries):
            index.discard_unlocked(operation_id)
        return entries

    def definition_inventory(
        self, definition_ids: Collection[OperationDefinitionId]
    ) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify every record opened for one of ``definition_ids``, in identifier order.

        Each definition has its own name index. The first read of a definition
        builds it from the records; from then on :meth:`create` keeps it, and
        a read loads only the records it names. A record whose definition
        cannot be read may be one of them: it is returned refused beside those
        that can, and no index is witnessed until every record can be read.

        Building reads the records without the journal lock, which every
        submission waits on, and misses none. A record's definition never
        changes. The indexes are begun and the records listed in one lock
        hold, so a record is either listed then or created later; a later
        create finds its index begun and publishes the record's name before
        the record, and the build only adds names.
        """
        definitions = frozenset(definition_ids)
        if not definitions or not self._validate_existing_root():
            return ()
        indexes = {definition_id: self._definition_index(definition_id) for definition_id in sorted(definitions)}
        with exclusive_file_lock(self.lock_target):
            incomplete = {
                definition_id: index
                for definition_id, index in indexes.items()
                if self._vouched_names_unlocked(index) is None
            }
            if not incomplete:
                return self._defined_entries_unlocked(indexes)
            listed = self._listed_operation_ids_unlocked()
            for index in incomplete.values():
                index.begin_rebuild_unlocked()
        opened_for = self._read_definitions(listed)
        with exclusive_file_lock(self.lock_target):
            refused = self._settle_unread_definitions_unlocked(opened_for)
            if refused:
                known = tuple(operation_id for operation_id, opened in opened_for.items() if opened in definitions)
                return tuple(
                    sorted((*refused, *self._recovery_inventory_entries(known)), key=lambda entry: entry.operation_id)
                )
            for definition_id, index in incomplete.items():
                index.complete_rebuild_unlocked(
                    tuple(operation_id for operation_id, opened in opened_for.items() if opened == definition_id)
                )
            return self._defined_entries_unlocked(indexes)

    def _defined_entries_unlocked(
        self, indexes: Mapping[OperationDefinitionId, OperationNameIndex]
    ) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify the records the complete ``indexes`` name, each validated in full."""
        entries: list[OperationRecoveryInventoryEntry] = []
        for definition_id, index in indexes.items():

            def belongs(entry: OperationRecoveryInventoryEntry, opened_for: str = definition_id) -> bool:
                return entry.definition_id is None or entry.definition_id == opened_for

            entries.extend(self._named_entries_unlocked(index, index.names_unlocked(), belongs=belongs))
        return tuple(sorted(entries, key=lambda entry: entry.operation_id))

    def _read_definitions(
        self, operation_ids: Sequence[OperationId]
    ) -> dict[OperationId, OperationDefinitionId | None]:
        """Read what each record was opened for; ``None`` for one that could not be read just now."""

        def read(operation_id: OperationId) -> OperationDefinitionId | None:
            try:
                return self._read_definition(operation_id)
            except (RepositoryError, JournalBusyError):
                return None

        with ThreadPoolExecutor(
            max_workers=os.process_cpu_count() or 1, thread_name_prefix="operation-journal-definitions"
        ) as pool:
            return dict(zip(operation_ids, pool.map(read, operation_ids), strict=True))

    def _read_definition(self, operation_id: OperationId) -> OperationDefinitionId:
        """Read what one record was opened for from its file alone: no advance beside it can change that."""
        raw = self._read_record_file(operation_id)
        try:
            identity = _RecordDefinition.model_validate_json(raw).snapshot.identity
        except ValidationError as exc:
            raise RepositoryError(f"invalid operation journal {operation_id}") from exc
        if identity.operation_id != operation_id:
            raise RepositoryError(f"operation journal filename identity does not match payload: {operation_id}")
        return identity.definition_id

    def _settle_unread_definitions_unlocked(
        self, opened_for: dict[OperationId, OperationDefinitionId | None]
    ) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Read again, now that no writer can interfere, each record the unlocked pass could not; return the refused."""
        refused: list[OperationRecoveryInventoryEntry] = []
        for operation_id in [operation_id for operation_id, opened in opened_for.items() if opened is None]:
            if self.is_absent(operation_id):
                del opened_for[operation_id]
                continue
            try:
                opened_for[operation_id] = self._read_definition(operation_id)
            except RepositoryError as error:
                del opened_for[operation_id]
                refused.append(self._refused_entry(operation_id, error))
        return tuple(refused)

    def _unsettled_candidates_unlocked(self) -> tuple[OperationId, ...] | None:
        """Name every record that may be unsettled, a superset of those that are; ``None`` when no index vouches.

        Completeness rests on two writers, both under the journal lock: the
        rebuild classifies every record from a full scan and only then
        publishes the completeness witness, and :meth:`create` publishes a
        record's name before the record. A name is dropped only once its record
        is settled, and a settled record never changes again, so a name can go
        stale but no unsettled record can lack one. An absent or unreadable
        witness, or anything in the index that is not a name, sends the
        inventory back to the records through one rebuild.
        """
        return self._vouched_names_unlocked(self._unsettled_index)

    @staticmethod
    def _vouched_names_unlocked(index: OperationNameIndex) -> tuple[OperationId, ...] | None:
        """Return the index's names when its witness vouches for them and every file in it is one."""
        if not index.is_complete_unlocked():
            return None
        try:
            return index.names_unlocked()
        except RepositoryError:
            return None

    def _rebuild_unsettled_index_unlocked(self) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify every record from a full scan, then name the unsettled ones and witness completeness.

        The scan reads every record exactly as the unindexed inventory did, so
        a record that cannot be read is returned refused and the witness stays
        unpublished: until every record is readable, each inventory repeats
        this scan and refuses the same way.
        """
        entries = self._recovery_inventory_entries(self._listed_operation_ids_unlocked(), tolerate_foreign=True)
        unsettled = tuple(
            entry for entry in entries if entry.disposition is not OperationRecoveryInventoryDisposition.TERMINAL
        )
        if all(entry.disposition is OperationRecoveryInventoryDisposition.NONTERMINAL for entry in unsettled):
            self._unsettled_index.publish_rebuild_unlocked(tuple(entry.operation_id for entry in unsettled))
        return unsettled

    def operation_ids(self) -> tuple[OperationId, ...]:
        """Name every record present, in identifier order, reading none of them."""
        if not self._validate_existing_root():
            return ()
        with exclusive_file_lock(self.lock_target):
            return self._listed_operation_ids_unlocked()

    def _listed_operation_ids_unlocked(self) -> tuple[OperationId, ...]:
        """Name every record present, in identifier order, refusing a file that is not a journal row."""
        try:
            paths = scan_directory(self.root, pattern="*.json", require_root=True)
        except OSError as exc:
            raise RepositoryError("cannot scan operation journal inventory") from exc
        return tuple(sorted(self._inventory_operation_ids(paths)))

    def read_many(
        self, operation_ids: Sequence[OperationId]
    ) -> tuple[OperationJournalRecord | RepositoryError | None, ...]:
        """Read each named record as :meth:`read_existing` does, in one journal exclusion.

        A record is ``None`` when absent and the refusal itself when it is
        present and cannot be read, so one damaged record costs its caller
        nothing of the others.
        """
        if not operation_ids or not self._validate_existing_root():
            return (None,) * len(operation_ids)
        with exclusive_file_lock(self.lock_target):
            captured = self._capture_payloads(operation_ids)
            absent = [
                isinstance(payload, RepositoryError) and self.is_absent(operation_id)
                for operation_id, payload in zip(operation_ids, captured, strict=True)
            ]
        records: list[OperationJournalRecord | RepositoryError | None] = []
        for operation_id, payload, gone in zip(operation_ids, captured, absent, strict=True):
            if gone:
                records.append(None)
                continue
            try:
                if isinstance(payload, RepositoryError):
                    raise payload
                if purge_legacy_financial_edit_journal(payload, operation_id=operation_id) is not None:
                    # The purge is a write: it goes through the one path that takes the exclusion for it.
                    records.append(self.read_existing(operation_id))
                else:
                    records.append(self._decode_payload(operation_id, payload))
            except RepositoryError as error:
                records.append(error)
        return tuple(records)

    def _inventory_operation_ids(self, paths: Iterable[Path]) -> list[OperationId]:
        """Validate inventory names while excluding canonical lease and handover rows."""
        operation_ids: list[OperationId] = []
        for path in paths:
            # This shared storage category also contains the login owner's
            # exact handover witness. Its defining owner validates it; it
            # is not a canonical operation invocation or recovery target.
            if path == self._profile_handover_path:
                continue
            if path.name.endswith(".lease.json"):
                scope_ref = path.name.removesuffix(".lease.json")
                try:
                    expected_lease_name = self._lease_storage.path_for(scope_ref).name
                except RepositoryError as exc:
                    raise RepositoryError("invalid operation journal inventory filename") from exc
                if path.name != expected_lease_name:
                    raise RepositoryError("invalid operation journal inventory filename")
                continue
            try:
                expected_name = self.path_for(path.stem).name
            except RepositoryError as exc:
                raise RepositoryError("invalid operation journal inventory filename") from exc
            if path.name != expected_name:
                raise RepositoryError("invalid operation journal inventory filename")
            operation_ids.append(path.stem)
        return operation_ids

    def _recovery_inventory_entries(
        self, operation_ids: Sequence[OperationId], *, tolerate_foreign: bool = False
    ) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify records in order while the caller holds the journal exclusion.

        Each batch's texts are read concurrently, then purged and validated one
        at a time in identifier order, exactly as a sequential load would. No
        writer can change a record between its capture and its classification:
        every journal write takes the exclusion the caller holds.
        """
        entries: list[OperationRecoveryInventoryEntry] = []
        for start in range(0, len(operation_ids), _INVENTORY_CAPTURE_BATCH):
            batch = operation_ids[start : start + _INVENTORY_CAPTURE_BATCH]
            captured = self._capture_payloads(batch)
            entries.extend(
                self._recovery_inventory_entry(operation_id, payload, tolerate_foreign=tolerate_foreign)
                for operation_id, payload in zip(batch, captured, strict=True)
            )
        return tuple(entries)

    def _capture_payloads(self, operation_ids: Sequence[OperationId]) -> list[str | RepositoryError]:
        """Read each record's text, keeping a refused read as that record's outcome.

        Any other failure propagates, as it would from a sequential read.
        """

        def capture(operation_id: OperationId) -> str | RepositoryError:
            try:
                return self._read_payload(operation_id)
            except RepositoryError as error:
                return error

        if len(operation_ids) < 2:
            return [capture(operation_id) for operation_id in operation_ids]
        # A first read of a record is dominated by per-file open latency (cold
        # cache, on-access scanning), which overlaps across threads; validation
        # does not. The process's processor allowance bounds the overlap.
        with ThreadPoolExecutor(
            max_workers=min(os.process_cpu_count() or 1, len(operation_ids)),
            thread_name_prefix="operation-journal-inventory",
        ) as pool:
            return list(pool.map(capture, operation_ids))

    def _recovery_inventory_entry(
        self, operation_id: OperationId, captured: str | RepositoryError, *, tolerate_foreign: bool
    ) -> OperationRecoveryInventoryEntry:
        """Classify one present journal row from its captured text while refusing an inventory race."""
        foreign = False
        try:
            if isinstance(captured, RepositoryError):
                raise captured
            payload = self._purged_payload_unlocked(operation_id, captured)
            try:
                record = self._decode_payload(operation_id, payload)
            except RepositoryError as error:
                reading = _foreign_reading(payload, error.__cause__) if tolerate_foreign else None
                if reading is None or reading[0].operation_id != operation_id:
                    raise
                record, foreign = reading[0], True
                _log.warning(
                    "operation journal record read ignoring members this build does not know operation=%s members=%s",
                    operation_id,
                    reading[1],
                )
        except RepositoryError as error:
            if not self._validate_existing_root() or self.is_absent(operation_id):
                raise RepositoryError("operation journal inventory changed during read") from None
            return self._refused_entry(operation_id, error, self._unread_coordinates_unlocked(operation_id, captured))
        return OperationRecoveryInventoryEntry(
            operation_id=operation_id,
            disposition=(
                OperationRecoveryInventoryDisposition.TERMINAL
                if record.snapshot.lifecycle is OperationLifecycle.TERMINAL
                else OperationRecoveryInventoryDisposition.NONTERMINAL
            ),
            definition_id=record.snapshot.identity.definition_id,
            subject_ref=record.snapshot.identity.subject_ref,
            foreign=foreign,
        )

    def _unread_coordinates_unlocked(
        self, operation_id: OperationId, captured: str | RepositoryError
    ) -> OperationUnreadCoordinates | None:
        """What an unreadable record still names of itself, trusting nothing else in it.

        Its identity is the one member no advance changes. When the text does
        not yield it, a definition index that names the record still tells its
        definition, from directory names alone; then no subject is known.
        """
        if isinstance(captured, str):
            try:
                identity = _RecordCoordinates.model_validate_json(captured).snapshot.identity
            except ValidationError:
                pass
            else:
                if identity.operation_id != operation_id:
                    return None
                return OperationUnreadCoordinates(
                    definition_id=identity.definition_id, subject_ref=identity.subject_ref
                )
            try:
                opened = _RecordDefinition.model_validate_json(captured).snapshot.identity
            except ValidationError:
                pass
            else:
                if opened.operation_id != operation_id:
                    return None
                return OperationUnreadCoordinates(definition_id=opened.definition_id, subject_ref=None)
        definition_id = self._indexed_definition_unlocked(operation_id)
        return (
            None if definition_id is None else OperationUnreadCoordinates(definition_id=definition_id, subject_ref=None)
        )

    def _indexed_definition_unlocked(self, operation_id: OperationId) -> OperationDefinitionId | None:
        """The one definition whose name index names ``operation_id``, or ``None`` when not exactly one does."""
        try:
            indexes = scan_directory(self.root, pattern=f"{_DEFINITION_INDEX_PREFIX}*{_DEFINITION_INDEX_SUFFIX}")
            naming = tuple(index for index in indexes if os.path.lexists(index / f"{operation_id}.json"))
        except OSError:
            return None
        if len(naming) != 1:
            return None
        name = naming[0].name.removeprefix(_DEFINITION_INDEX_PREFIX).removesuffix(_DEFINITION_INDEX_SUFFIX)
        try:
            return _DEFINITION_ID.validate_python(name)
        except ValidationError:
            return None

    def _refused_entry(
        self, operation_id: OperationId, error: RepositoryError, coordinates: OperationUnreadCoordinates | None = None
    ) -> OperationRecoveryInventoryEntry:
        """Report one record that cannot be read, in the log and as its inventory entry."""
        self._log_unreadable(operation_id, error)
        return OperationRecoveryInventoryEntry(
            operation_id=operation_id,
            disposition=OperationRecoveryInventoryDisposition.REFUSED,
            definition_id=None,
            unread_coordinates=coordinates,
            last_written_at=self._last_written_at(operation_id),
        )

    @staticmethod
    def _log_unreadable(operation_id: OperationId, error: RepositoryError) -> None:
        _log.warning(
            "operation journal record unreadable operation=%s reason=%s", operation_id, _unreadable_reason(error)
        )

    def _last_written_at(self, operation_id: OperationId) -> datetime | None:
        """When the record or an advance beside it was last written, from the files alone; ``None`` when not told."""
        path = self.path_for(operation_id)
        written: list[float] = []
        for part in (path, advance_log_path(path)):
            try:
                written.append(part.stat(follow_symlinks=False).st_mtime)
            except FileNotFoundError:
                continue
            except OSError:
                return None
        return datetime.fromtimestamp(max(written), tz=UTC) if written else None

    @override
    def save(self, operation: OperationJournalRecord) -> None:
        """Refuse a whole-record write that would bypass create's claim index entry."""
        del operation
        raise RepositoryError("operation journal records are written only through create and commit")

    def _resolve_idempotency_unlocked(self, claim: OperationIdempotencyClaim) -> str | None:
        """Find one exact claim while the canonical journal lock is already held.

        Only the records the claim index names for this key digest are read.
        Each is loaded and validated in full: the index can name extra records,
        which validation discards, and names every record known to carry the
        key (see :meth:`_claim_index_candidates_unlocked`). A named record that
        cannot be read refuses the lookup, so a retry never runs again while
        such a record may hold its key; no other unreadable record does.
        """
        matched_operation_id: str | None = None
        for operation_id in self._claim_index_candidates_unlocked(claim.key_digest):
            if not os.path.lexists(self.path_for(operation_id)):
                # A create that published its entry but not its record, or a
                # record removed since: neither holds the claim.
                continue
            persisted_claim = self._load_unlocked(operation_id).snapshot.idempotency_claim
            if persisted_claim is None or persisted_claim.key_digest != claim.key_digest:
                continue
            if (
                persisted_claim.definition_id,
                persisted_claim.subject_ref,
                persisted_claim.key_digest,
                persisted_claim.request_reference,
            ) != (
                claim.definition_id,
                claim.subject_ref,
                claim.key_digest,
                claim.request_reference,
            ):
                raise RepositoryError("operation idempotency key is bound to a different request")
            if matched_operation_id is not None and matched_operation_id != persisted_claim.operation_id:
                raise RepositoryError("operation idempotency key is bound to multiple operations")
            matched_operation_id = persisted_claim.operation_id
        return matched_operation_id

    def _claim_index_candidates_unlocked(self, key_digest: str) -> tuple[OperationId, ...]:
        """Name every record known to carry ``key_digest``, and possibly some that no longer do.

        Completeness rests on two writers, both under the journal lock: the
        rebuild derives every entry from a full scan of the records and only
        then publishes the completeness witness, and :meth:`create` publishes a
        claim's entry before the record that carries it. A record's claim is
        never changed by a commit and only ever cleared by the legacy purge, so
        an entry can go stale but no readable claim-bearing record can lack
        one. An unreadable record lacks one only when neither its text nor an
        entry from before the rebuild told its key. An absent or unreadable
        witness, or a malformed entry, sends the lookup back to the records
        through one rebuild.
        """
        if not self._claim_index.is_complete_unlocked():
            self._rebuild_claim_index_unlocked()
        try:
            return self._claim_index.read_entry_unlocked(key_digest)
        except RepositoryError:
            self._rebuild_claim_index_unlocked()
            return self._claim_index.read_entry_unlocked(key_digest)

    def _rebuild_claim_index_unlocked(self) -> None:
        """Derive every entry from a full scan of the records, then witness completeness.

        A record that cannot be read never refuses the rebuild. It is logged
        and indexed under the claim its text still names. When its text does
        not tell, it stays under every key an existing entry names it for:
        those entries were written before the record. With neither, it is
        left out.
        """
        claimed: dict[str, set[OperationId]] = {}
        untold: set[OperationId] = set()
        for path in scan_directory(self.root, pattern="*.json"):
            operation_id = path.stem
            if not is_hex64(operation_id):
                continue
            persisted_claim: OperationIdempotencyClaim | _RecordClaim | None
            try:
                persisted_claim = self._load_unlocked(operation_id).snapshot.idempotency_claim
            except RepositoryError as error:
                self._log_unreadable(operation_id, error)
                try:
                    persisted_claim = self._unread_claim_unlocked(operation_id)
                except RepositoryError:
                    untold.add(operation_id)
                    continue
            if persisted_claim is not None:
                claimed.setdefault(persisted_claim.key_digest, set()).add(operation_id)
        if untold:
            for key_digest, operation_ids in self._claim_index.entries_naming_unlocked(untold).items():
                claimed.setdefault(key_digest, set()).update(operation_ids)
        self._claim_index.publish_rebuild_unlocked(claimed)

    def _unread_claim_unlocked(self, operation_id: OperationId) -> _RecordClaim | None:
        """The claim an unreadable record still names, ``None`` when it states it has none; refused when untold."""
        try:
            claim = _RecordClaimed.model_validate_json(self._read_record_file(operation_id)).snapshot.idempotency_claim
        except ValidationError as exc:
            raise RepositoryError(f"invalid operation journal {operation_id}") from exc
        if claim is not None and claim.operation_id != operation_id:
            raise RepositoryError(f"operation journal filename identity does not match payload: {operation_id}")
        return claim

    def create(self, snapshot: OperationPersistedSnapshot, *, lease: OperationOwnerLease) -> str:
        """Create the initial snapshot and its retry claim in one journal write."""
        validate_lease(snapshot, lease)
        self._ensure_root()
        path = self.path_for(snapshot.operation_id)
        with exclusive_file_lock(self.lock_target):
            self._lease_storage.require_live_exact_unlocked(
                scope_ref=lease.scope_ref,
                operation_id=snapshot.operation_id,
                lease=lease,
                observed_at=snapshot.updated_at,
            )
            if snapshot.idempotency_claim is not None:
                existing = self._resolve_idempotency_unlocked(snapshot.idempotency_claim)
                if existing is not None:
                    return existing
            if os.path.lexists(path):
                raise RepositoryError("initial operation journal create already exists")
            self._validate_create(snapshot, expected_revision=0)
            record = OperationJournalRecord(snapshot=snapshot, history=snapshot.events)
            if snapshot.idempotency_claim is not None:
                # Entry first: a crash between the two writes leaves an entry
                # naming an absent record, which lookups skip, never a
                # claim-bearing record the index cannot find.
                self._claim_index.add_entry_unlocked(snapshot.idempotency_claim.key_digest, snapshot.operation_id)
            # Name first, for the same reason: a crash between the two writes leaves a
            # name for an absent record, which the inventory drops, never an unsettled
            # record the inventory cannot find.
            self._unsettled_index.add_unlocked(snapshot.operation_id)
            definition_index = self._definition_index(snapshot.identity.definition_id)
            if definition_index.is_begun_unlocked():
                definition_index.add_unlocked(snapshot.operation_id)
            self._write(path, record)
        return snapshot.operation_id

    def commit(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        expected_revision: OperationRevision,
        lease: OperationOwnerLease,
    ) -> None:
        """Atomically advance an existing snapshot to one non-terminal successor."""
        if snapshot.lifecycle is OperationLifecycle.TERMINAL:
            raise RepositoryError("a terminal operation snapshot is committed only with its lease release")
        validate_lease(snapshot, lease)
        self._ensure_root()
        with exclusive_file_lock(self.lock_target):
            self._advance_unlocked(snapshot, expected_revision=expected_revision, lease=lease)

    def commit_settlement(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        expected_revision: OperationRevision,
        lease: OperationOwnerLease,
    ) -> None:
        """Write the terminal snapshot and clear its scope's lease inside one lock hold.

        Lease acquisition takes this same lock, so no submitter can observe the
        terminal record while the lease is still held. A process that dies
        between the two writes leaves a terminal record beside a lease its
        operation no longer uses; submission and reconciliation recover that.
        """
        if snapshot.lifecycle is not OperationLifecycle.TERMINAL:
            raise RepositoryError("operation settlement commit requires a terminal snapshot")
        validate_lease(snapshot, lease)
        self._ensure_root()
        with exclusive_file_lock(self.lock_target):
            self._advance_unlocked(snapshot, expected_revision=expected_revision, lease=lease)
            self._lease_storage.replace_unlocked(
                lease.scope_ref,
                snapshot.operation_id,
                None,
                observed_at=snapshot.updated_at,
            )

    def _advance_unlocked(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        expected_revision: OperationRevision,
        lease: OperationOwnerLease,
    ) -> None:
        """Validate the exact live lease and the transition, then write, while the lock is held."""
        self._lease_storage.require_live_exact_unlocked(
            scope_ref=lease.scope_ref,
            operation_id=snapshot.operation_id,
            lease=lease,
            observed_at=snapshot.updated_at,
        )
        path = self.path_for(snapshot.operation_id)
        if not os.path.lexists(path):
            raise RepositoryError("operation journal commit requires an existing snapshot created via create")
        folded = self._read_folded(snapshot.operation_id)
        if folded.unfinished_tail:
            # An append its writer never finished would sit before this one and read as damage.
            self._write_whole_unlocked(snapshot.operation_id, folded.payload)
        current = self._decode_payload(
            snapshot.operation_id, self._purged_payload_unlocked(snapshot.operation_id, folded.payload)
        )
        self._validate_advance(current.snapshot, snapshot, expected_revision)
        record = OperationJournalRecord(snapshot=snapshot, history=(*current.history, *snapshot.events))
        if snapshot.lifecycle is OperationLifecycle.TERMINAL:
            # A settled record is kept for as long as its profile is: one file, read with one open.
            self._write(path, record)
            advance_log_path(path).unlink(missing_ok=True)
            # Only now is the record settled on disk; a name left behind by a crash here is dropped when read.
            self._unsettled_index.discard_unlocked(snapshot.operation_id)
            return
        self._append_payload(
            advance_log_path(path),
            advance_line(snapshot.model_dump_json()),
            durable=not _is_progress_alone(current.snapshot, snapshot),
        )

    @staticmethod
    def _validate_create(snapshot: OperationPersistedSnapshot, expected_revision: OperationRevision) -> None:
        if expected_revision != 0 or snapshot.revision != 0:
            raise RepositoryError(
                "initial operation journal create requires expected revision and snapshot revision zero"
            )
        if not snapshot.events and snapshot.event_cursor != 0:
            raise RepositoryError("initial operation journal create requires empty history cursor zero")
        if snapshot.events and snapshot.events[0].sequence != 1:
            raise RepositoryError("initial operation journal create event history must begin at sequence one")

    @staticmethod
    def _validate_advance(
        current: OperationPersistedSnapshot,
        snapshot: OperationPersistedSnapshot,
        expected_revision: OperationRevision,
    ) -> None:
        validate_advance(current, snapshot, expected_revision)


class OperationJournalRepository(OperationJournal, OperationEventStream, OperationObservationReader):
    """Async operation-journal port over the atomic filesystem substrate.

    Every port call runs the synchronous substrate -- its lock wait and its
    file reads and writes -- on a worker thread, so a frontend's event loop
    stays responsive while a journal operation waits on contention or disk.
    The thread inherits the caller's context, so the settings and storage
    route in effect for the caller are the ones the substrate reads.
    """

    def __init__(self, *, storage_root: Path) -> None:
        """Bind the repository to the configured secure storage root."""
        self._repository = SnapshotJournalRepository(storage_root=storage_root)

    @override
    async def load(self, operation_id: str) -> OperationPersistedSnapshot:
        """Load the latest credential-free snapshot for one operation."""
        record = await asyncio.to_thread(self._repository.load, operation_id)
        return record.snapshot

    async def operation_ids(self) -> tuple[OperationId, ...]:
        """Name every record present without reading one."""
        return await asyncio.to_thread(self._repository.operation_ids)

    async def load_many(
        self, operation_ids: Sequence[OperationId]
    ) -> tuple[OperationPersistedSnapshot | RepositoryError | None, ...]:
        """Load each named record's latest snapshot: ``None`` when absent, its refusal when unreadable."""
        records = await asyncio.to_thread(self._repository.read_many, tuple(operation_ids))
        return tuple(record.snapshot if isinstance(record, OperationJournalRecord) else record for record in records)

    @override
    async def inventory_page(
        self, *, after: OperationId | None, limit: OperationInventoryLimit
    ) -> OperationRecoveryInventoryPage:
        """Read one bounded startup page without blocking the event loop."""
        request = _OperationInventoryRequest(after=after, limit=limit)
        return await asyncio.to_thread(self._repository.inventory_page, request)

    @override
    async def unsettled_inventory(self) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify the records that are not settled without blocking the event loop."""
        return await asyncio.to_thread(self._repository.unsettled_inventory)

    @override
    async def definition_inventory(
        self, *, definition_ids: frozenset[OperationDefinitionId]
    ) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify the records opened for the named definitions without blocking the event loop."""
        return await asyncio.to_thread(self._repository.definition_inventory, definition_ids)

    @override
    async def resolve_idempotency(self, claim: OperationIdempotencyClaim) -> str | None:
        return await asyncio.to_thread(self._repository.resolve_idempotency, claim)

    @override
    async def create(self, snapshot: OperationPersistedSnapshot, *, lease: OperationOwnerLease) -> str:
        """Create a complete initial journal before making an idempotency replay visible."""
        return await asyncio.to_thread(self._repository.create, snapshot, lease=lease)

    @override
    async def read_after(
        self,
        operation_id: str,
        cursor: OperationEventCursor,
        *,
        limit: OperationReplayLimit,
    ) -> OperationReplayPage:
        """Return one bounded, exclusive page from retained event history."""
        request = OperationReplayRequest(cursor=cursor, limit=limit)
        return await asyncio.to_thread(self._read_after_blocking, operation_id, request)

    def _read_after_blocking(self, operation_id: str, request: OperationReplayRequest) -> OperationReplayPage:
        record = self._repository.read_existing(operation_id)
        if record is None:
            return OperationReplayPage(
                status=OperationReplayStatus.UNKNOWN_OPERATION,
                requested_cursor=request.cursor,
                events=(),
                next_cursor=request.cursor,
            )
        return replay_page_from_record(record, request)

    @override
    async def read_observation(
        self,
        operation_id: str,
        after_cursor: OperationEventCursor,
        *,
        limit: OperationReplayLimit,
    ) -> OperationObservationMaterialization:
        """Return snapshot, replay, and progress facts anchored to one locked record.

        The caller is typically a poll worker on an interface event loop, so
        the lock wait and the read both run on a worker thread; cancelling the
        awaiting task returns control at once while the bounded read finishes.
        """
        materialization = await asyncio.to_thread(
            self._repository.read_observation,
            operation_id,
            OperationReplayRequest(cursor=after_cursor, limit=limit),
        )
        if materialization is None:
            raise OperationObservationUnknownOperationError(operation_id)
        return materialization

    @override
    async def commit(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        expected_revision: OperationRevision,
        lease: OperationOwnerLease,
    ) -> None:
        """Atomically advance an existing snapshot through the typed substrate."""
        await asyncio.to_thread(self._repository.commit, snapshot, expected_revision=expected_revision, lease=lease)

    @override
    async def commit_settlement(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        expected_revision: OperationRevision,
        lease: OperationOwnerLease,
    ) -> None:
        """Commit the terminal snapshot and release its lease under one journal-root lock."""
        await asyncio.to_thread(
            self._repository.commit_settlement,
            snapshot,
            expected_revision=expected_revision,
            lease=lease,
        )

    def is_absent(self, operation_id: str) -> bool:
        """Distinguish an absent record from a present but unreadable record."""
        return self._repository.is_absent(operation_id)


__all__ = [
    "OperationJournalRepository",
    "OperationReplayRequest",
    "observation_materialization_from_record",
    "replay_page_from_record",
]
