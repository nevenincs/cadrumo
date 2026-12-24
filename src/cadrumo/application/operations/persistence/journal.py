"""Application ports for durable operation state, events, leases, and operands."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field, model_validator

from ....core.errors.hierarchy import CadrumoError, pydantic_validation_boundary
from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex
from ....core.identity.digest import ContentDigest
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.operations import (
    OperationEffect,
    OperationLifecycle,
    OperationTerminalCondition,
)
from ....core.time.utc import validate_utc_aware
from ..capabilities import OperationRequestStoragePolicy
from ..event_replay import OperationEventCursor
from ..events import OperationEventCode
from ..financial_operand_contract import OperationTransientFinancialOperandRequirementV1
from ..interactions import OperationConsumedInteraction, OperationPendingInteraction
from ..models import (
    OperationDefinitionId,
    OperationId,
    OperationIdentity,
    OperationReference,
    OperationRevision,
    OperationTerminalReceipt,
)
from ..secret_submission import OperationSecretRequirement
from . import journal_snapshot_validation
from .events import (
    OperationEvent,
    OperationNoticeEvent,
    OperationPhaseEvent,
    OperationProgressEvent,
    OperationTerminalEvent,
)
from .idempotency import OperationIdempotencyClaim
from .leases import (
    OperationConflictScopeReference,
    OperationLeaseObservation,
    OperationLeaseResult,
    OperationOwnerLease,
)
from .replay import (
    RESYNCHRONIZING_REPLAY_STATUSES,
    OperationReplayLimit,
    OperationReplayPage,
    OperationReplayStatus,
)

_validate_checkpoint_state = journal_snapshot_validation.validate_checkpoint_state
_validate_deadline_and_cancellation_state = journal_snapshot_validation.validate_deadline_and_cancellation_state
_validate_request_storage = journal_snapshot_validation.validate_request_storage
_validate_secret_state = journal_snapshot_validation.validate_secret_state


class OperationPersistedSnapshot(BaseModel):
    """Credential-free state and event batch written for one journal transition.

    The runtime :class:`OperationSnapshot` retains its concrete registered request
    payload. This record instead retains only the content digest that addresses
    that confidential operand in secure storage.
    """

    model_config = STRICT_FROZEN_CONFIG

    schema_version: Literal[9] = 9
    identity: OperationIdentity
    definition_contract_digest: ContentDigest
    request_storage: OperationRequestStoragePolicy
    request_reference: ContentDigest
    #: A protected request retains typed receipt facts without its executor's public detail.
    omit_failure_detail: bool = Field(default=False, exclude_if=lambda omit: not omit)
    admission_provenance_reference: ContentDigest | None = None
    credential_free_request_json: str | None = None
    manual_edit_values_purged: Literal[True] | None = None
    secret_requirement: OperationSecretRequirement | None = None
    financial_requirement: OperationTransientFinancialOperandRequirementV1 | None = None
    executor_entered_at: datetime | None = None
    revision: OperationRevision
    lifecycle: OperationLifecycle
    terminal_condition: OperationTerminalCondition | None = None
    effect: OperationEffect = OperationEffect.NONE
    phase_code: OperationEventCode | None = None
    started_at: datetime
    updated_at: datetime
    execution_deadline: datetime | None
    cleanup_deadline: datetime | None
    cancellation_requested_at: datetime | None
    cancellation_acknowledged_at: datetime | None
    cancellation_deferred: bool
    event_cursor: OperationEventCursor = 0
    terminal_receipt: OperationTerminalReceipt | None = None
    events: tuple[OperationEvent, ...] = ()
    idempotency_claim: OperationIdempotencyClaim | None = None
    pending_interaction: OperationPendingInteraction | None = None
    consumed_interactions: tuple[OperationConsumedInteraction, ...] = ()

    @property
    def operation_id(self) -> OperationId:
        """Return the filename identity consumed by the journal substrate."""
        return self.identity.operation_id

    @property
    def interruption_effect(self) -> OperationEffect:
        """What an interruption can have done: nothing before the executor ran, otherwise unknown."""
        return OperationEffect.NONE if self.executor_entered_at is None else OperationEffect.UNKNOWN

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_persisted_snapshot(self) -> OperationPersistedSnapshot:
        validate_utc_aware(self.started_at)
        validate_utc_aware(self.updated_at)
        if self.updated_at < self.started_at:
            raise ValueError("persisted operation snapshot cannot update before it starts")
        _validate_deadline_and_cancellation_state(self)
        _validate_request_storage(self)
        if self.omit_failure_detail and (
            self.request_storage is not OperationRequestStoragePolicy.SECURE_REFERENCE
            or self.idempotency_claim is not None
            or (self.terminal_receipt is not None and self.terminal_receipt.error_detail_ref is not None)
        ):
            raise ValueError("protected operations require private storage and no recorded failure detail")
        _validate_secret_state(self)
        requirement = self.financial_requirement
        if requirement is not None:
            if requirement.identity != self.identity or requirement.invocation_revision > self.revision:
                raise ValueError("financial requirement must bind this invocation identity and an admitted revision")
            if self.secret_requirement is not None or self.manual_edit_values_purged is not None:
                raise ValueError("financial requirement cannot coexist with secret or purged legacy custody")
            if self.request_storage is not OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL:
                raise ValueError("typed financial custody requires an amount-free credential-free request")
        _validate_terminal_state(self)
        _validate_checkpoint_state(self)
        _validate_events(self)
        return self


class OperationProgressFoldCheckpoint(BaseModel):
    """Compaction-safe progress state through one authoritative event cursor."""

    model_config = STRICT_FROZEN_CONFIG

    identity: OperationIdentity
    through_cursor: OperationEventCursor
    phase_code: OperationEventCode | None = None
    progress_event: OperationProgressEvent | None = None
    approval_notice: OperationNoticeEvent | None = None

    @model_validator(mode="after")
    def _validate_checkpoint(self) -> OperationProgressFoldCheckpoint:
        for event in (self.progress_event, self.approval_notice):
            if event is None:
                continue
            if event.identity != self.identity:
                raise ValueError("progress checkpoint event does not match operation identity")
            if event.sequence > self.through_cursor:
                raise ValueError("progress checkpoint event cannot exceed its checkpoint cursor")
        if self.approval_notice is not None and self.approval_notice.expires_at is None:
            raise ValueError("progress checkpoint approval notice must say when its wait ends")
        return self


class OperationProgressFoldInput(BaseModel):
    """Exact checkpoint suffix needed to fold current progress through an anchor."""

    model_config = STRICT_FROZEN_CONFIG

    checkpoint: OperationProgressFoldCheckpoint | None = None
    events: tuple[OperationEvent, ...]


class OperationObservationMaterialization(BaseModel):
    """Snapshot, replay page, and progress input from one atomic journal read."""

    model_config = STRICT_FROZEN_CONFIG

    snapshot: OperationPersistedSnapshot
    anchor_cursor: OperationEventCursor
    replay: OperationReplayPage
    progress_fold: OperationProgressFoldInput

    @model_validator(mode="after")
    def _validate_materialization(self) -> OperationObservationMaterialization:
        if self.anchor_cursor != self.snapshot.event_cursor:
            raise ValueError("observation anchor must equal the current snapshot cursor")
        if self.replay.status is OperationReplayStatus.UNKNOWN_OPERATION:
            raise ValueError("an observation materialization cannot represent an unknown operation")
        if self.replay.requested_cursor > self.anchor_cursor:
            raise ValueError("observation replay cursor cannot exceed its anchor")
        if self.replay.next_cursor > self.anchor_cursor:
            raise ValueError("observation replay result cannot exceed its anchor")
        if self.replay.status is OperationReplayStatus.CAUGHT_UP and self.replay.next_cursor != self.anchor_cursor:
            raise ValueError("caught-up observation replay must reach its authoritative anchor")
        self._validate_event_set(self.replay.events, label="replay")
        self._validate_progress_fold()
        if self.replay.status in RESYNCHRONIZING_REPLAY_STATUSES:
            checkpoint = self.progress_fold.checkpoint
            if checkpoint is None or checkpoint.through_cursor != self.replay.restart_cursor:
                raise ValueError("resynchronizing observation replay requires its exact progress checkpoint")
        return self

    def _validate_event_set(self, events: tuple[OperationEvent, ...], *, label: str) -> None:
        if any(event.identity != self.snapshot.identity for event in events):
            raise ValueError(f"observation {label} event does not match operation identity")
        if any(event.revision > self.snapshot.revision for event in events):
            raise ValueError(f"observation {label} event revision cannot exceed its snapshot")
        if any(event.sequence > self.anchor_cursor for event in events):
            raise ValueError(f"observation {label} event cannot exceed its anchor")

    def _validate_progress_fold(self) -> None:
        fold = self.progress_fold
        checkpoint = fold.checkpoint
        start_cursor = checkpoint.through_cursor if checkpoint is not None else 0
        if checkpoint is not None:
            if checkpoint.identity != self.snapshot.identity:
                raise ValueError("progress checkpoint does not match operation identity")
            if checkpoint.through_cursor > self.anchor_cursor:
                raise ValueError("progress checkpoint cannot exceed the observation anchor")
            if any(
                event is not None and event.revision > self.snapshot.revision
                for event in (checkpoint.progress_event, checkpoint.approval_notice)
            ):
                raise ValueError("progress checkpoint revision cannot exceed its snapshot")
        self._validate_event_set(fold.events, label="progress-fold")
        sequences = tuple(event.sequence for event in fold.events)
        expected = tuple(range(start_cursor + 1, self.anchor_cursor + 1))
        if sequences != expected:
            raise ValueError("progress fold must cover every event after its checkpoint through the anchor")


class OperationObservationUnknownOperationError(CadrumoError):
    """The locked observation read found no journal for the requested operation."""

    def __init__(self, operation_id: OperationId) -> None:
        """Carry the requested operation identity for a missing observation."""
        self.operation_id = operation_id
        super().__init__("operation observation requires an existing operation")


class OperationObservationCursorAheadError(CadrumoError):
    """The caller cursor is beyond the authoritative anchor read under the journal lock."""

    def __init__(self, *, requested_cursor: OperationEventCursor, anchor_cursor: OperationEventCursor) -> None:
        """Carry the requested and authoritative cursors for a refused read."""
        self.requested_cursor = requested_cursor
        self.anchor_cursor = anchor_cursor
        super().__init__("operation observation cursor exceeds its authoritative anchor")


def _validate_terminal_state(snapshot: OperationPersistedSnapshot) -> None:
    """Validate lifecycle markers and the optional terminal receipt."""
    terminal = snapshot.lifecycle is OperationLifecycle.TERMINAL
    if terminal != (snapshot.terminal_condition is not None):
        raise ValueError("terminal lifecycle requires exactly one terminal condition")
    if terminal != (snapshot.terminal_receipt is not None):
        raise ValueError("terminal lifecycle requires exactly one terminal receipt")
    if snapshot.terminal_receipt is not None:
        _validate_terminal_receipt(snapshot)


def _validate_terminal_receipt(snapshot: OperationPersistedSnapshot) -> None:
    """Validate that a terminal receipt agrees with its enclosing snapshot."""
    receipt = snapshot.terminal_receipt
    if receipt is None:
        return
    if receipt.identity != snapshot.identity:
        raise ValueError("terminal receipt identity does not match persisted operation snapshot")
    if receipt.revision != snapshot.revision:
        raise ValueError("terminal receipt revision does not match persisted operation snapshot")
    if receipt.condition is not snapshot.terminal_condition:
        raise ValueError("terminal receipt condition does not match persisted operation snapshot")
    if receipt.effect is not snapshot.effect:
        raise ValueError("terminal receipt effect does not match persisted operation snapshot")
    if receipt.settled_at != snapshot.updated_at:
        raise ValueError("terminal receipt settlement time does not match persisted operation snapshot")


def _validate_events(snapshot: OperationPersistedSnapshot) -> None:
    """Validate event identity, ordering, derived fields, and terminal shape."""
    if not snapshot.events:
        _validate_empty_events(snapshot)
        return
    _validate_event_identity_and_revision(snapshot)
    _validate_event_sequences(snapshot)
    _validate_event_timeline(snapshot)
    _validate_phase_code(snapshot)
    _validate_terminal_events(snapshot)


def _validate_empty_events(snapshot: OperationPersistedSnapshot) -> None:
    """Validate the only legal event-free snapshot states.

    A revision can intentionally advance without publishing a new event. That
    transition retains the prior cursor and phase projection; requiring a
    phase-less state here would make cancellation and other event-free
    compare-and-swap transitions impossible after a phase has been published.
    """
    if snapshot.lifecycle is OperationLifecycle.TERMINAL:
        raise ValueError("terminal persisted operation snapshot requires one terminal event")


def _validate_event_identity_and_revision(snapshot: OperationPersistedSnapshot) -> None:
    """Ensure every event belongs to the same operation revision."""
    if any(event.identity != snapshot.identity for event in snapshot.events):
        raise ValueError("journal event identity does not match persisted operation snapshot")
    if any(event.revision != snapshot.revision for event in snapshot.events):
        raise ValueError("journal event revision does not match persisted operation snapshot")


def _validate_event_sequences(snapshot: OperationPersistedSnapshot) -> None:
    """Ensure event sequence numbers are contiguous and cursor-aligned."""
    sequences = tuple(event.sequence for event in snapshot.events)
    if any(current != previous + 1 for previous, current in pairwise(sequences)):
        raise ValueError("journal event sequences must be contiguous")
    if sequences[-1] != snapshot.event_cursor:
        raise ValueError("persisted event cursor must equal the final journal event sequence")


def _validate_event_timeline(snapshot: OperationPersistedSnapshot) -> None:
    """Ensure event timestamps are monotonic and close the snapshot timeline."""
    timestamps = tuple(event.timestamp for event in snapshot.events)
    if any(current < previous for previous, current in pairwise(timestamps)):
        raise ValueError("journal event timestamps must be nondecreasing")
    if snapshot.updated_at != timestamps[-1]:
        raise ValueError("persisted updated time must equal the final journal event timestamp")


def _validate_phase_code(snapshot: OperationPersistedSnapshot) -> None:
    """Ensure the snapshot phase mirrors the latest phase event."""
    phase_events = tuple(event for event in snapshot.events if isinstance(event, OperationPhaseEvent))
    if phase_events and snapshot.phase_code != phase_events[-1].phase_code:
        raise ValueError("persisted phase code must equal the latest journal phase event")


def _validate_terminal_events(snapshot: OperationPersistedSnapshot) -> None:
    """Ensure terminal events agree with the snapshot lifecycle and receipt."""
    terminal_events = tuple(event for event in snapshot.events if isinstance(event, OperationTerminalEvent))
    if snapshot.lifecycle is not OperationLifecycle.TERMINAL:
        if terminal_events:
            raise ValueError("non-terminal persisted operation snapshot forbids terminal events")
        return
    last_event = snapshot.events[-1]
    if len(terminal_events) != 1 or not isinstance(last_event, OperationTerminalEvent):
        raise ValueError("terminal persisted operation snapshot requires exactly one final terminal event")
    if last_event.receipt != snapshot.terminal_receipt:
        raise ValueError("terminal journal event receipt does not match persisted operation snapshot")


class OperationRecoveryInventoryDisposition(StrEnum):
    """Classification of one existing operation journal identifier."""

    NONTERMINAL = "nonterminal"
    TERMINAL = "terminal"
    REFUSED = "refused"


type OperationInventoryLimit = Annotated[int, Field(ge=1, le=128)]


class OperationUnreadCoordinates(BaseModel):
    """What a record that cannot be read still names of itself, without trusting the rest of it.

    ``subject_ref`` is absent when only the definition could be told, so no
    subject can be shown to differ from it.
    """

    model_config = STRICT_FROZEN_CONFIG

    definition_id: OperationDefinitionId
    subject_ref: OperationReference | None


class OperationRecoveryInventoryEntry(BaseModel):
    """Credential-free inventory classification of one journal filename."""

    model_config = STRICT_FROZEN_CONFIG

    operation_id: OperationId
    disposition: OperationRecoveryInventoryDisposition
    #: The definition the record was opened for, read with its classification; absent exactly when it is refused.
    definition_id: OperationDefinitionId | None
    #: The subject the record was opened for, read with its definition; absent when it is refused.
    subject_ref: OperationReference | None = None
    #: Read only by ignoring members this build does not know: this build never writes such a record back.
    foreign: bool = False
    #: For a refused record, what it still names of itself, when anything.
    unread_coordinates: OperationUnreadCoordinates | None = None
    #: For a refused record, when its file was last written: nothing it holds is newer. Absent when not known.
    last_written_at: datetime | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _definition_named_unless_refused(self) -> OperationRecoveryInventoryEntry:
        refused = self.disposition is OperationRecoveryInventoryDisposition.REFUSED
        if (self.definition_id is None) != refused:
            raise ValueError("an operation inventory entry names its definition exactly when its record was read")
        if refused and (self.subject_ref is not None or self.foreign):
            raise ValueError("a refused operation inventory entry names no read subject and is not a foreign reading")
        if self.unread_coordinates is not None and not refused:
            raise ValueError("only a refused operation inventory entry carries what its unread record names")
        if self.last_written_at is not None:
            if not refused:
                raise ValueError("only a refused operation inventory entry is dated by its file")
            validate_utc_aware(self.last_written_at)
        return self


class OperationRecoveryInventoryPage(BaseModel):
    """One bounded filename-order page; pages are not a cross-call snapshot."""

    model_config = STRICT_FROZEN_CONFIG

    entries: Annotated[tuple[OperationRecoveryInventoryEntry, ...], Field(max_length=128)]
    next_cursor: OperationId | None
    has_more: bool

    @model_validator(mode="after")
    def _validate_cursor(self) -> OperationRecoveryInventoryPage:
        ids = tuple(entry.operation_id for entry in self.entries)
        if ids != tuple(sorted(set(ids))):
            raise ValueError("operation inventory entries must be unique and ordered")
        if ids and self.next_cursor != ids[-1]:
            raise ValueError("operation inventory cursor must name the last scanned entry")
        if self.has_more and not ids:
            raise ValueError("operation inventory continuation requires a scanned entry")
        return self


@runtime_checkable
class OperationDefinitionInventoryReader(Protocol):
    """Classify the journal records opened for given definitions, reading no other record once they are indexed."""

    async def definition_inventory(
        self, *, definition_ids: frozenset[OperationDefinitionId]
    ) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify every record opened for one of ``definition_ids``, in identifier order.

        A record that might be one of them and cannot be read is returned refused.
        """
        ...


@runtime_checkable
class OperationUnsettledInventoryReader(Protocol):
    """Classify the journal records that are not settled, reading no settled record."""

    async def unsettled_inventory(self) -> tuple[OperationRecoveryInventoryEntry, ...]:
        """Classify every record that is not settled, in identifier order, under one journal exclusion.

        A record that is not settled and cannot be read is returned refused.
        """
        ...


@runtime_checkable
class OperationRecoveryInventoryReader(Protocol):
    """Read credential-free journal identities before authorized recovery."""

    async def inventory_page(
        self, *, after: OperationId | None, limit: OperationInventoryLimit
    ) -> OperationRecoveryInventoryPage:
        """Read at most ``limit`` existing records after an exclusive ID cursor."""
        ...


@runtime_checkable
class OperationJournal(
    OperationRecoveryInventoryReader, OperationDefinitionInventoryReader, OperationUnsettledInventoryReader, Protocol
):
    """Atomic snapshot-plus-event persistence with optimistic revision checks."""

    async def load(self, operation_id: OperationId) -> OperationPersistedSnapshot:
        """Load the latest persisted snapshot for one operation."""
        ...

    async def resolve_idempotency(self, claim: OperationIdempotencyClaim) -> OperationId | None:
        """Resolve a claim only when its matching operation journal exists."""
        ...

    async def create(self, snapshot: OperationPersistedSnapshot, *, lease: OperationOwnerLease) -> OperationId:
        """Atomically create one initial snapshot and its optional retry claim."""
        ...

    async def commit(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        expected_revision: OperationRevision,
        lease: OperationOwnerLease,
    ) -> None:
        """Atomically compare revision and append one non-terminal snapshot and its ordered events.

        A terminal snapshot is refused here: settlement goes through
        :meth:`commit_settlement`, which also gives up the conflict lease.
        """
        ...

    async def commit_settlement(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        expected_revision: OperationRevision,
        lease: OperationOwnerLease,
    ) -> None:
        """Commit one terminal snapshot and release its exact conflict lease as one transition.

        No observer may see the operation terminal while its lease still holds
        the definition subject, or an operator acting on that terminal state
        is refused by a lease the settled operation no longer needs. Lease
        acquisition and this commit share one exclusion, so the terminal
        record and the released lease become visible together.
        """
        ...


@runtime_checkable
class OperationEventStream(Protocol):
    """Replay ordered operation events from an exclusive cursor."""

    async def read_after(
        self,
        operation_id: OperationId,
        cursor: OperationEventCursor,
        *,
        limit: OperationReplayLimit,
    ) -> OperationReplayPage:
        """Replay the bounded event interval after one exclusive cursor."""
        ...


@runtime_checkable
class OperationObservationReader(Protocol):
    """Read one internally consistent operation observation from persistence.

    A missing operation raises :class:`OperationObservationUnknownOperationError`.
    A cursor beyond the read anchor raises :class:`OperationObservationCursorAheadError`.
    """

    async def read_observation(
        self,
        operation_id: OperationId,
        after_cursor: OperationEventCursor,
        *,
        limit: OperationReplayLimit,
    ) -> OperationObservationMaterialization:
        """Read one atomic snapshot and its bounded event page."""
        ...


@runtime_checkable
class OperationLeaseRepository(Protocol):
    """Observe and transition one durable owner lease against explicit evidence time."""

    async def inspect(
        self,
        scope_ref: OperationConflictScopeReference,
        operation_id: OperationId,
        *,
        observed_at: datetime,
    ) -> OperationLeaseObservation:
        """Observe the current lease state for one conflict scope."""
        ...

    async def acquire(self, candidate: OperationOwnerLease, *, observed_at: datetime) -> OperationLeaseResult:
        """Acquire a candidate owner lease against explicit evidence time."""
        ...

    async def compare_and_swap(
        self,
        predecessor: OperationOwnerLease,
        successor: OperationOwnerLease,
        *,
        observed_at: datetime,
    ) -> OperationLeaseResult:
        """Replace one exact live lease with its verified successor."""
        del successor
        raise NotImplementedError

    async def release(self, predecessor: OperationOwnerLease, *, observed_at: datetime) -> OperationLeaseResult:
        """Release one exact current lease against explicit evidence time."""
        ...


@runtime_checkable
class OperationEphemeralRouting(Protocol):
    """Where an operation declared ``EPHEMERAL`` keeps its lifecycle for the life of its process.

    The supervisor registers each ephemeral operation before it takes the
    operation's lease, so every later journal, lease and observation call for
    that operation stays in process memory. Its executor writes operands
    through the operation's own store, which forgets them with its record.
    """

    def register_ephemeral(self, operation_id: OperationId) -> None:
        """Route every later port call for ``operation_id`` to process memory."""
        ...

    def routes_ephemeral(self, operation_id: OperationId) -> bool:
        """Whether ``operation_id`` is held in process memory."""
        ...

    def abandon_ephemeral(self, operation_id: OperationId) -> None:
        """Forget a registered operation whose admission stopped before its record was created."""
        ...

    def forget_settled_ephemeral(self) -> None:
        """Forget every settled ephemeral operation, once no session remains to read one."""
        ...

    def operands_for(self, operation_id: OperationId) -> OperationSecureReferenceStore:
        """The operand store one ephemeral operation writes through."""
        ...


def serialize_operation_operand(operand: BaseModel) -> bytes:
    """Return the exact typed JSON bytes addressed by secure-reference digests."""
    return operand.model_dump_json(
        by_alias=True,
        exclude_defaults=False,
        exclude_none=False,
        exclude_unset=False,
    ).encode(UTF_8_ENCODING)


def operation_operand_reference(operand: BaseModel) -> ContentDigest:
    """Return the reference every operand store files ``operand`` under, without storing it."""
    return sha256_hex(serialize_operation_operand(operand))


@runtime_checkable
class OperationSecureReferenceStore(Protocol):
    """Store and resolve confidential operands outside credential-free journals."""

    async def put(self, operand: BaseModel, *, written_at: datetime) -> ContentDigest:
        """Store one confidential operand by the SHA-256 of its canonical serialized bytes."""
        ...

    async def resolve[OperandT: BaseModel](
        self,
        reference: ContentDigest,
        operand_type: type[OperandT],
    ) -> OperandT:
        """Resolve the operand at ``reference`` as an instance of exactly ``operand_type``.

        Stored content that does not validate as ``operand_type`` is refused;
        content written from a subclass is never returned as that subclass.
        """
        del operand_type
        raise NotImplementedError


__all__ = [
    "OperationEphemeralRouting",
    "OperationEventStream",
    "OperationInventoryLimit",
    "OperationJournal",
    "OperationLeaseRepository",
    "OperationObservationCursorAheadError",
    "OperationObservationMaterialization",
    "OperationObservationReader",
    "OperationObservationUnknownOperationError",
    "OperationPersistedSnapshot",
    "OperationProgressFoldCheckpoint",
    "OperationProgressFoldInput",
    "OperationRecoveryInventoryDisposition",
    "OperationRecoveryInventoryEntry",
    "OperationRecoveryInventoryPage",
    "OperationRecoveryInventoryReader",
    "OperationSecureReferenceStore",
    "OperationUnreadCoordinates",
    "serialize_operation_operand",
]
