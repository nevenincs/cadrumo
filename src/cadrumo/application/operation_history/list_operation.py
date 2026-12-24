"""Registered no-effect read of the signed-in profile's operation history.

`operations.history.list` lists the runs the operation journal holds for one
exact profile, newest first and a page at a time. A row is a public projection:
the run's identity, its lifecycle state and effect as the journal recorded them
(``UNKNOWN`` and ``SETTLING`` stay what they are), and the terminal receipt
summary once the run settled. No request payload, result, secret, diagnostic or
review material is read into a row.

The journal is shared by every profile of the installation. A run belongs to
this profile only when its encrypted admission record, held in this profile's
own custody, names this profile and the same invocation. The profile's run
index names its runs so a page reads only the records it lists; a profile
whose runs predate the index has the journal read into it once. A record that
cannot be read, or that names this profile without being provable, is counted
and reported with the page, so a damaged journal never reads as an empty
history.
A filter narrows the listed runs by the page that shows them, the outcome
they settled with, and when they started; the counts then say how many runs
match, and the pages the profile's runs show on are served whatever the filter
so a person can pick among them.
The read itself is ephemeral and never enters the journal, so listing the
history adds no run to it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import (
    OperationEffect,
    OperationLifecycle,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...core.time.clock import now
from ...core.time.utc import validate_utc_aware
from ..operations.access_resolution import (
    LIFECYCLE_PERIOD_INDEPENDENT_REGISTERED_RESULT_PROFILE_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_replayed_period_independent_access,
)
from ..operations.capabilities import EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES
from ..operations.definition_wording import served_operation_words
from ..operations.events import OperationEventCode
from ..operations.models import (
    CredentialFreeOperationRequest,
    OperationDefinitionId,
    OperationFailureErrorCode,
    OperationId,
    OperationReference,
    OperationRequest,
)
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.operation_pages import operation_destination
from ..operations.owner import OperationExecutorContext
from ..operations.persistence.journal import OperationPersistedSnapshot
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.provenance import OperationAdmissionProvenance
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.second_process_read import reads_in_serving_process
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .run_index import (
    UNREADABLE_OPERATION_IDS_MAX,
    OperationRunIndex,
    OperationRunIndexEntry,
    OperationRunSelection,
    OperationRunStanding,
)

OPERATIONS_HISTORY_LIST_DEFINITION_ID: Final = "operations.history.list"

OPERATIONS_HISTORY_PAGE_SIZE_DEFAULT: Final = 25
OPERATIONS_HISTORY_PAGE_SIZE_MAX: Final = 100


class OperationHistoryCursorV1(BaseModel):
    """The position after one listed run, in the newest-first order of ``started_at`` then identity."""

    model_config = STRICT_FROZEN_CONFIG

    started_at: datetime
    operation_id: OperationId

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _utc(self) -> Self:
        validate_utc_aware(self.started_at)
        return self


type OperationHistoryPage = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z0-9-]+(/[a-z0-9-]+)*$")]
"""A navigation register id, as :func:`operation_destination` names the page that shows a run."""


class OperationHistoryFilterV1(BaseModel):
    """Which runs a page lists: every bound is optional and the bounds combine.

    ``page`` keeps the runs shown on that page; ``outcome`` keeps the settled
    runs with that terminal condition, so a run still going never matches one;
    ``started_from`` (inclusive) and ``started_before`` (exclusive) bound when a
    run started.
    """

    model_config = STRICT_FROZEN_CONFIG

    page: OperationHistoryPage | None = None
    outcome: OperationTerminalCondition | None = None
    started_from: datetime | None = None
    started_before: datetime | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _bounds(self) -> Self:
        for bound in (self.started_from, self.started_before):
            if bound is not None:
                validate_utc_aware(bound)
        if (
            self.started_from is not None
            and self.started_before is not None
            and self.started_from >= self.started_before
        ):
            raise ValueError("a start range begins before it ends")
        return self

    def admits(self, row: OperationHistoryRowV1) -> bool:
        """Whether ``row`` is one of the runs this filter lists."""
        if self.page is not None and row.register_page != self.page:
            return False
        if self.outcome is not None and (row.receipt is None or row.receipt.condition is not self.outcome):
            return False
        if self.started_from is not None and row.started_at < self.started_from:
            return False
        return self.started_before is None or row.started_at < self.started_before


class OperationHistoryListRequest(CredentialFreeOperationRequest):
    """List one page of the profile's runs, newest first, after an optional cursor, as the filter narrows them."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    output_language: OutputLanguage
    limit: Annotated[int, Field(ge=1, le=OPERATIONS_HISTORY_PAGE_SIZE_MAX)] = OPERATIONS_HISTORY_PAGE_SIZE_DEFAULT
    after: OperationHistoryCursorV1 | None = None
    filter: OperationHistoryFilterV1 | None = None


class OperationHistoryReceiptV1(BaseModel):
    """The terminal receipt of a settled run, without its result or diagnostic references."""

    model_config = STRICT_FROZEN_CONFIG

    condition: OperationTerminalCondition
    effect: OperationEffect
    settled_at: datetime
    result_stored: bool
    refusal_ref: OperationReference | None
    failure_error_code: OperationFailureErrorCode | None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _utc(self) -> Self:
        validate_utc_aware(self.settled_at)
        return self


class OperationHistoryRowV1(BaseModel):
    """One run of the profile as the journal recorded it.

    ``name`` and ``description`` say the operation in the page's language; a
    run of an operation the catalogue no longer words has neither.
    ``definition_id`` is the run's protocol key, not words for a person.
    """

    model_config = STRICT_FROZEN_CONFIG

    operation_id: OperationId
    definition_id: OperationDefinitionId
    name: str | None
    description: str | None
    register_page: str | None
    started_at: datetime
    updated_at: datetime
    lifecycle: OperationLifecycle
    effect: OperationEffect
    phase_code: OperationEventCode | None
    cancellation_requested: bool
    receipt: OperationHistoryReceiptV1 | None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _consistent(self) -> Self:
        validate_utc_aware(self.started_at)
        validate_utc_aware(self.updated_at)
        if self.updated_at < self.started_at:
            raise ValueError("a run cannot update before it starts")
        if (self.lifecycle is OperationLifecycle.TERMINAL) != (self.receipt is not None):
            raise ValueError("exactly a terminal run carries a receipt")
        if self.receipt is not None and self.receipt.effect is not self.effect:
            raise ValueError("a run's effect is its receipt's effect")
        if (self.name is None) != (self.description is None):
            raise ValueError("a run is worded by both its name and its description, or by neither")
        return self

    @property
    def cursor(self) -> OperationHistoryCursorV1:
        """The position of this run in the listing order."""
        return OperationHistoryCursorV1(started_at=self.started_at, operation_id=self.operation_id)


class OperationHistoryResultV1(BaseModel):
    """One page of the profile's runs and what the scan could not account for.

    ``run_count`` counts the runs the filter admits; ``register_pages`` names,
    in order and once each, every page any of the profile's runs shows on,
    whatever the filter. ``unreadable_operation_ids`` names, in order and once
    each, the records ``unreadable_records`` counts, up to a bound the count
    does not have.
    """

    model_config = STRICT_FROZEN_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    output_language: OutputLanguage
    observed_at: datetime
    runs: tuple[OperationHistoryRowV1, ...]
    run_count: NonNegativeInt
    next_cursor: OperationHistoryCursorV1 | None
    unreadable_records: NonNegativeInt
    unreadable_operation_ids: Annotated[tuple[OperationId, ...], Field(max_length=UNREADABLE_OPERATION_IDS_MAX)] = ()
    unverifiable_records: NonNegativeInt
    register_pages: tuple[OperationHistoryPage, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _page(self) -> Self:
        validate_utc_aware(self.observed_at)
        if list(self.register_pages) != sorted(set(self.register_pages)):
            raise ValueError("the served pages are unique and in order")
        if list(self.unreadable_operation_ids) != sorted(set(self.unreadable_operation_ids)):
            raise ValueError("the unreadable records are named once each and in order")
        if len(self.unreadable_operation_ids) > self.unreadable_records:
            raise ValueError("a page cannot name more unreadable records than it counts")
        keys = [(row.started_at, row.operation_id) for row in self.runs]
        if keys != sorted(set(keys), reverse=True):
            raise ValueError("history rows are unique and listed newest first")
        if len(self.runs) > self.run_count:
            raise ValueError("a page cannot hold more runs than the profile has")
        if self.next_cursor is not None and (not self.runs or self.next_cursor != self.runs[-1].cursor):
            raise ValueError("the continuation cursor names the last listed run")
        return self


@dataclass(frozen=True, slots=True)
class OperationHistoryAdmissions:
    """What this profile's custody holds for a batch of admission references.

    A reference in ``held`` resolved to its record; one in ``unreadable`` is
    held and could not be read; one in neither is not held here.
    """

    held: Mapping[ContentDigest, OperationAdmissionProvenance]
    unreadable: frozenset[ContentDigest]


class OperationHistoryRecordGap(StrEnum):
    """Why a named journal record yielded no snapshot."""

    ABSENT = "absent"
    UNREADABLE = "unreadable"


@dataclass(frozen=True, slots=True)
class OperationHistoryPorts:
    """Readers over the shared journal, this profile's admission custody and its run index.

    ``journal_ids`` refuses as a degraded store does when the journal cannot
    be scanned. ``load_many`` answers each named record in
    order, a gap standing for one that is absent or cannot be read.
    ``admissions`` resolves a batch of admission references in this profile's
    custody.
    """

    bucket_id: str
    index: OperationRunIndex
    journal_ids: Callable[[], Awaitable[tuple[OperationId, ...]]]
    load_many: Callable[
        [Sequence[OperationId]], Awaitable[tuple[OperationPersistedSnapshot | OperationHistoryRecordGap, ...]]
    ]
    admissions: Callable[[Sequence[ContentDigest]], Awaitable[OperationHistoryAdmissions]]


type OperationHistoryPortsFactory = Callable[[str], OperationHistoryPorts]
"""Bind the readers to one exact profile bucket."""

_JOURNAL_INDEX_BATCH: Final = 256
"""How many journal records one step of the first indexing reads and attributes."""


def _names_another_profile(subject_ref: str, own_subject: str) -> bool:
    return subject_ref != own_subject and subject_ref.startswith(profile_operation_subject(""))


def _standing(
    snapshot: OperationPersistedSnapshot, admissions: OperationHistoryAdmissions, *, profile_id: UUID
) -> OperationRunStanding | None:
    """Decide whose run ``snapshot`` is from this profile's own admission record; ``None`` is another profile's.

    A record whose admission this custody does not hold belongs to another
    profile, unless its own subject names this profile: that record claims to
    be ours and cannot be proven, so it is reported, not dropped.
    """
    identity = snapshot.identity
    own_subject = profile_operation_subject(str(profile_id))
    reference = snapshot.admission_provenance_reference
    if reference is None:
        if _names_another_profile(identity.subject_ref, own_subject):
            return None
        return OperationRunStanding.UNVERIFIABLE
    if reference in admissions.unreadable:
        return OperationRunStanding.UNVERIFIABLE
    provenance = admissions.held.get(reference)
    if provenance is None:
        return OperationRunStanding.UNVERIFIABLE if identity.subject_ref == own_subject else None
    if provenance.identity != identity or provenance.profile_binding.profile_id != profile_id:
        return OperationRunStanding.UNVERIFIABLE
    return OperationRunStanding.OWN


async def _attributed(
    ports: OperationHistoryPorts, operation_ids: Sequence[OperationId], *, profile_id: UUID
) -> tuple[tuple[OperationPersistedSnapshot | OperationHistoryRecordGap, OperationRunStanding | None], ...]:
    """Read the named records and say whose each one is, in two batched reads."""
    snapshots = await ports.load_many(operation_ids)
    references = [
        snapshot.admission_provenance_reference
        for snapshot in snapshots
        if isinstance(snapshot, OperationPersistedSnapshot) and snapshot.admission_provenance_reference is not None
    ]
    admissions = (
        await ports.admissions(references)
        if references
        else OperationHistoryAdmissions(held={}, unreadable=frozenset())
    )
    return tuple(
        (
            snapshot,
            _standing(snapshot, admissions, profile_id=profile_id)
            if isinstance(snapshot, OperationPersistedSnapshot)
            else None,
        )
        for snapshot in snapshots
    )


async def _index_journal(ports: OperationHistoryPorts, *, profile_id: UUID) -> None:
    """Read every journal record once into the index, then witness that it accounts for them.

    Only a profile whose runs predate the index pays this, on its first
    history read; every later run is indexed as it is admitted and settled.
    """
    operation_ids = await ports.journal_ids()
    for start in range(0, len(operation_ids), _JOURNAL_INDEX_BATCH):
        batch = operation_ids[start : start + _JOURNAL_INDEX_BATCH]
        entries: list[OperationRunIndexEntry] = []
        for operation_id, (snapshot, standing) in zip(
            batch, await _attributed(ports, batch, profile_id=profile_id), strict=True
        ):
            if snapshot is OperationHistoryRecordGap.UNREADABLE:
                entries.append(
                    OperationRunIndexEntry(
                        operation_id=operation_id,
                        standing=OperationRunStanding.UNREADABLE,
                        started_at=None,
                        definition_id=None,
                        outcome=None,
                    )
                )
            elif isinstance(snapshot, OperationPersistedSnapshot) and standing is not None:
                entries.append(
                    OperationRunIndexEntry(
                        operation_id=operation_id,
                        standing=standing,
                        started_at=snapshot.started_at,
                        definition_id=snapshot.identity.definition_id,
                        outcome=snapshot.terminal_condition,
                    )
                )
        await ports.index.record(entries)
    await ports.index.mark_journal_indexed()


async def index_operation_history(ports: OperationHistoryPorts, *, profile_id: UUID) -> None:
    """Read the journal into the profile's run index unless the index already accounts for it.

    A host runs this when the profile is opened, so the first history read
    of a profile whose runs predate the index does not wait for it.
    """
    if ports.bucket_id != str(profile_id):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    if not (await ports.index.view()).journal_indexed:
        await _index_journal(ports, profile_id=profile_id)


async def _settle_indexed(ports: OperationHistoryPorts, unsettled: Sequence[OperationId]) -> None:
    """Record the outcome of each indexed run that settled where its settlement could not reach the index."""
    outcomes = {
        snapshot.operation_id: snapshot.terminal_condition
        for snapshot in await ports.load_many(unsettled)
        if isinstance(snapshot, OperationPersistedSnapshot) and snapshot.terminal_condition is not None
    }
    if outcomes:
        await ports.index.settle(outcomes)


def _selection(
    filter: OperationHistoryFilterV1 | None, definition_ids: Sequence[OperationDefinitionId]
) -> OperationRunSelection:
    if filter is None:
        return OperationRunSelection()
    return OperationRunSelection(
        definition_ids=None
        if filter.page is None
        else frozenset(
            definition_id for definition_id in definition_ids if operation_destination(definition_id) == filter.page
        ),
        outcome=filter.outcome,
        started_from=filter.started_from,
        started_before=filter.started_before,
    )


def _row(snapshot: OperationPersistedSnapshot, *, language: OutputLanguage) -> OperationHistoryRowV1:
    """Project one journal snapshot onto its public row, reading no request, result or diagnostic."""
    receipt = snapshot.terminal_receipt
    words = served_operation_words(snapshot.identity.definition_id, language=language)
    return OperationHistoryRowV1(
        operation_id=snapshot.operation_id,
        definition_id=snapshot.identity.definition_id,
        name=None if words is None else words[0],
        description=None if words is None else words[1],
        register_page=operation_destination(snapshot.identity.definition_id),
        started_at=snapshot.started_at,
        updated_at=snapshot.updated_at,
        lifecycle=snapshot.lifecycle,
        effect=snapshot.effect,
        phase_code=snapshot.phase_code,
        cancellation_requested=snapshot.cancellation_requested_at is not None,
        receipt=None
        if receipt is None
        else OperationHistoryReceiptV1(
            condition=receipt.condition,
            effect=receipt.effect,
            settled_at=receipt.settled_at,
            result_stored=receipt.result_ref is not None,
            refusal_ref=receipt.refusal_ref,
            failure_error_code=receipt.failure_error_code,
        ),
    )


async def read_operation_history(
    ports: OperationHistoryPorts,
    *,
    profile_id: UUID,
    language: OutputLanguage,
    limit: int,
    after: OperationHistoryCursorV1 | None,
    observed_at: datetime,
    filter: OperationHistoryFilterV1 | None = None,
) -> OperationHistoryResultV1:
    """Page the profile's runs from its run index and prove each listed run from the journal and its custody.

    Only the listed runs are read from the journal, so a page costs the same
    whatever the journal holds. A listed run whose record is gone is passed
    over; one whose record cannot be read, or that this custody no longer
    proves, is counted with the records the index already holds as such, and
    an unreadable one is named with them.
    Pages are not a snapshot of one instant, and the order never moves
    because it follows the immutable start time.
    """
    if ports.bucket_id != str(profile_id):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    view = await ports.index.view()
    if not view.journal_indexed:
        await _index_journal(ports, profile_id=profile_id)
        view = await ports.index.view()
    elif view.unsettled:
        await _settle_indexed(ports, view.unsettled)
    selection = _selection(filter, view.definition_ids)
    unreadable = view.unreadable
    unreadable_ids = set(view.unreadable_ids)
    unverifiable = view.unverifiable
    position = None if after is None else (after.started_at, after.operation_id)
    page: list[OperationHistoryRowV1] = []
    more = False
    while True:
        wanted = limit - len(page)
        candidates = await ports.index.page(selection, after=position, limit=wanted + 1)
        listed = candidates[:wanted]
        if not listed:
            break
        attributed = await _attributed(ports, [entry.operation_id for entry in listed], profile_id=profile_id)
        for entry, (snapshot, standing) in zip(listed, attributed, strict=True):
            if snapshot is OperationHistoryRecordGap.ABSENT:
                continue
            if not isinstance(snapshot, OperationPersistedSnapshot):
                unreadable += 1
                unreadable_ids.add(entry.operation_id)
            elif standing is not OperationRunStanding.OWN or snapshot.started_at != entry.started_at:
                unverifiable += 1
            else:
                row = _row(snapshot, language=language)
                if filter is None or filter.admits(row):
                    page.append(row)
        position = (listed[-1].started_at or observed_at, listed[-1].operation_id)
        more = len(candidates) > wanted
        if len(page) >= limit or not more:
            break
    return OperationHistoryResultV1(
        profile_id=profile_id,
        output_language=language,
        observed_at=observed_at,
        runs=tuple(page),
        run_count=max(await ports.index.count(selection), len(page)),
        next_cursor=page[-1].cursor if more and page else None,
        unreadable_records=unreadable,
        unreadable_operation_ids=tuple(sorted(unreadable_ids)[:UNREADABLE_OPERATION_IDS_MAX]),
        unverifiable_records=unverifiable,
        register_pages=tuple(
            sorted(
                {
                    destination
                    for destination in map(operation_destination, view.definition_ids)
                    if destination is not None
                }
            )
        ),
    )


# It indexes and settles the run index as it reads, beside the indexer of the process that journals.
@reads_in_serving_process
class OperationHistoryListExecutor:
    """Read the history inside the exact profile worker, journaling nothing."""

    def __init__(self, factory: OperationHistoryPortsFactory) -> None:
        """Retain only composition's profile-bound reader factory."""
        self._factory = factory

    async def execute(
        self, request: OperationRequest[OperationHistoryListRequest], context: OperationExecutorContext
    ) -> str:
        """Store the page as one no-effect result."""
        payload = request.payload
        if request.definition_id != OPERATIONS_HISTORY_LIST_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(OPERATIONS_HISTORY_LIST_DEFINITION_ID)
        ports = self._factory(str(payload.profile_id))

        async def capture() -> str:
            result = await read_operation_history(
                ports,
                profile_id=payload.profile_id,
                language=payload.output_language,
                limit=payload.limit,
                after=payload.after,
                observed_at=now(),
                filter=payload.filter,
            )
            reference = await context.operands.put(result, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            return reference

        return await await_cancellation_complete(capture(), task_name="operations-history-list")


def build_operation_history_list_definition(factory: OperationHistoryPortsFactory) -> OperationDefinition:
    """Declare the no-effect, exact-profile history read."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=OPERATIONS_HISTORY_LIST_DEFINITION_ID,
        request_type=OperationHistoryListRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=OperationHistoryResultV1,
        executor_type=OperationHistoryListExecutor,
        build=lambda: OperationHistoryListExecutor(factory),
        capabilities=EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES,
    )


def resolve_operation_history_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Admit the signed-in profile's own period-independent read of its history."""
    require_access_request_profile_payload(
        request,
        definition_id=OPERATIONS_HISTORY_LIST_DEFINITION_ID,
        payload_type=OperationHistoryListRequest,
        access_profile_id=context.profile_id,
    )
    return bind_replayed_period_independent_access(
        context,
        LIFECYCLE_PERIOD_INDEPENDENT_REGISTERED_RESULT_PROFILE_VALUES_ACCESS,
        definition_id=OPERATIONS_HISTORY_LIST_DEFINITION_ID,
    )


def build_operation_history_list_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the request and result schemas to the profile-bound read access."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=OperationHistoryResultV1,
        access_resolver=resolve_operation_history_access,
    )


__all__ = [
    "OPERATIONS_HISTORY_LIST_DEFINITION_ID",
    "OPERATIONS_HISTORY_PAGE_SIZE_DEFAULT",
    "OPERATIONS_HISTORY_PAGE_SIZE_MAX",
    "OperationHistoryAdmissions",
    "OperationHistoryCursorV1",
    "OperationHistoryFilterV1",
    "OperationHistoryListExecutor",
    "OperationHistoryListRequest",
    "OperationHistoryPorts",
    "OperationHistoryPortsFactory",
    "OperationHistoryReceiptV1",
    "OperationHistoryRecordGap",
    "OperationHistoryResultV1",
    "OperationHistoryRowV1",
    "build_operation_history_list_definition",
    "build_operation_history_list_registration",
    "index_operation_history",
    "read_operation_history",
    "resolve_operation_history_access",
]
