"""Chronological bucket-event history assembly at two subject grains.

Surfaces a unified timeline of every event the operator's work emitted across
its lifecycle: creation, renames, calculations, verifications, filings,
supersessions, amendments, and discards.

Two subjects are assembled here, and they are genuinely different queries
rather than one query with a parameter. :func:`assemble_work_unit_history`
narrows to a single :class:`~WorkUnit` and walks the object-scoped streams that
belong to it. :func:`read_modelo_lifecycle_history_page` spans every work unit that filed
one modelo, selecting on the ``modelo`` subject key events carry in their own
payload, a page at a time newest recorded first. They share this module because
they share a substrate and a projection row; they are not layered on one
another, because neither narrows to the other.

The catalogue substrate is the bucket-scoped append-only event log exposed by
:class:`~cadrumo.domain.buckets.protocols.BucketEventHistoryRepositoryProtocol`. Events scoped to a work unit land under
four :class:`cadrumo.domain.buckets.event.BucketEventObjectType` values:
``WORK_UNIT``, ``CALCULATION_REVISION``, ``VERIFICATION_REPORT``, and
``FILING_RECORD``. The assembler walks each related object id and merges the
emitted :class:`cadrumo.domain.buckets.event.BucketEvent` streams in
chronological order.

The normalized records remain the source of relational truth:
:class:`~WorkUnit` selects the lifecycle root,
:class:`CalculationRevision` identifies calculation attempts under it,
:class:`~VerificationReport` identifies verification outcomes
for those revisions, and :class:`ModeloRecord` identifies local filing records.
The event history explains how those records changed; it does not replace their
catalogues.

The assembler is pure read: no mutation, no remote contact.

See Also:
    :func:`cadrumo.application.modelo.work_lifecycle.create_work_unit`:
        Emits work-unit create, rename, and discard events.
    :func:`cadrumo.application.modelo.calculate_input.calculate_modelo_work_revision`:
        Persists calculation revisions and ``MODELO_CALCULATION_CREATED`` events.
    :func:`cadrumo.application.modelo.verification_actions.verify_modelo_revision_with_preconditions`:
        Persists verification reports and verification pass/refusal events.
    :func:`cadrumo.application.modelo.filing_actions.file_modelo_revision`:
        Persists local filing records and filing/supersession events.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.buckets.event import (
    BucketEvent,
    BucketEventHistoryCatalogue,
    BucketEventObjectType,
    BucketEventType,
    bucket_event_order_key,
)
from ...domain.buckets.protocols import BucketEventSelection
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.filing_record import ModeloRecord
from ...domain.modelos.verification_report import VerificationReport
from ...domain.modelos.work_unit import WorkUnitCatalogue
from ..bucket_event_pages import bucket_event_filter_digest, bucket_event_page, keyed_bucket_event_reader
from ..calculations.verification_report_gate import require_verification_report_coordinates_current
from ..operations.page_contract import PageRequest
from .action_errors import WorkUnitNotFoundError
from .history_ports import ModeloHistoryPorts
from .work_selection import (
    ModeloWorkResolution,
    ModeloWorkSelectorRequest,
    ModeloWorkSelectorState,
    resolve_modelo_work_bucket,
    select_modelo_work_resolution,
)


class WorkUnitHistory(BaseModel):
    """Chronologically ordered event timeline for one :class:`~WorkUnit`."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    work_unit_id: WorkUnitId
    events: tuple[BucketEvent, ...] = Field(default_factory=tuple)


def _select_history_work_unit(
    request: ModeloWorkSelectorRequest,
    *,
    catalogue: WorkUnitCatalogue,
    bucket_id: str,
) -> ModeloWorkResolution:
    """Select a history root from the caller-captured catalogue."""
    return select_modelo_work_resolution(request, catalogue=catalogue, bucket_id=bucket_id)


def _work_unit_history_events(catalogue: BucketEventHistoryCatalogue, work_unit_id: str) -> list[BucketEvent]:
    """Start a history with the events emitted directly by its work unit."""
    return list(
        catalogue.for_object(
            object_type=BucketEventObjectType.WORK_UNIT,
            object_id=work_unit_id,
        ),
    )


def _calculation_history_events(
    catalogue: BucketEventHistoryCatalogue,
    revisions: Iterable[CalculationRevision],
    work_unit_id: str,
) -> tuple[list[BucketEvent], set[str]]:
    """Collect calculation events and the revision identities they establish."""
    collected: list[BucketEvent] = []
    revision_ids: set[str] = set()
    for revision in revisions:
        if revision.work_unit_id != work_unit_id:
            continue
        revision_ids.add(revision.calculation_revision_id)
        collected.extend(
            catalogue.for_object(
                object_type=BucketEventObjectType.CALCULATION_REVISION,
                object_id=revision.calculation_revision_id,
            ),
        )
    return collected, revision_ids


def _verification_history_events(
    catalogue: BucketEventHistoryCatalogue,
    reports: Iterable[VerificationReport],
    revision_ids: set[str],
) -> list[BucketEvent]:
    """Collect verification events belonging to the selected revisions."""
    collected: list[BucketEvent] = []
    for report in reports:
        if report.calculation_revision_id not in revision_ids:
            continue
        collected.extend(
            catalogue.for_object(
                object_type=BucketEventObjectType.VERIFICATION_REPORT,
                object_id=report.verification_report_id,
            ),
        )
    return collected


def _filing_history_events(
    catalogue: BucketEventHistoryCatalogue,
    filings: Iterable[ModeloRecord],
    work_unit_id: str,
) -> list[BucketEvent]:
    """Collect filing events belonging to the selected work unit."""
    collected: list[BucketEvent] = []
    for filing in filings:
        if filing.work_unit_id != work_unit_id:
            continue
        collected.extend(
            catalogue.for_object(
                object_type=BucketEventObjectType.FILING_RECORD,
                object_id=filing.filing_record_id,
            ),
        )
    return collected


def assemble_work_unit_history(
    work_unit_id: str,
    *,
    ports: ModeloHistoryPorts,
    operation: PinnedAuthorityOperation,
) -> WorkUnitHistory:
    """Return a :class:`WorkUnitHistory` covering every bucket event scoped to ``work_unit_id``.

    Events are merged from object-scoped
    :class:`cadrumo.domain.buckets.event.BucketEvent` streams and ordered by
    :func:`bucket_event_order_key`. The work unit itself is loaded to confirm it
    exists (raising :class:`WorkUnitNotFoundError` if not) and to discover every
    :class:`CalculationRevision`, :class:`~VerificationReport`,
    and :class:`ModeloRecord` id that belongs to its lifecycle.

    Rows are the validated :class:`cadrumo.domain.buckets.event.BucketEvent` values
    themselves, not a restatement of them: a read model repeating that field set
    can only lose constraints its source already enforces, and this one had
    already dropped ``bucket_id``, ``payload_version`` and the content-address
    derivation. ``aeat app modelo work history`` projects onto its own wire
    schema at the entrypoint, which is where the loosening belongs.

    The function never writes to repositories and never contacts AEAT; mutation
    and event emission stay with the lifecycle services that produce the
    underlying records.

    See Also:
        :meth:`cadrumo.domain.buckets.event.BucketEventHistoryCatalogue.for_object`:
            Supplies each object-scoped event stream merged here.
        :class:`WorkUnitHistory`:
            The immutable read model returned to callers.
    """
    wu_repo = ports.work_unit_repository
    cr_repo = ports.calculation_repository
    fr_repo = ports.filing_repository
    vr_repo = ports.verification_repository
    bv_repo = ports.bucket_event_repository

    try:
        request = ModeloWorkSelectorRequest(work_unit_id=work_unit_id)
    except ValidationError as exc:
        raise WorkUnitNotFoundError(
            translated_message="application.modelo.errors.work_unit_not_found",
            context={"work_unit_id": work_unit_id},
        ) from exc
    bucket_id = wu_repo.bucket_id or resolve_modelo_work_bucket(request)
    resolution = _select_history_work_unit(
        request,
        catalogue=wu_repo.load(),
        bucket_id=bucket_id,
    )
    if resolution.state is ModeloWorkSelectorState.ABSENT or resolution.work_unit is None:
        raise WorkUnitNotFoundError(
            translated_message="application.modelo.errors.work_unit_not_found",
            context={"work_unit_id": work_unit_id},
        )
    work_unit = resolution.work_unit

    catalogue = bv_repo.load()

    # Work-unit-scoped events (create / rename / discard) live under
    # object_type=WORK_UNIT keyed by work_unit_id.
    collected = _work_unit_history_events(catalogue, work_unit_id)

    revisions = cr_repo.load(operation=operation)
    calculation_events, revision_ids = _calculation_history_events(
        catalogue, revisions.for_work_unit(work_unit_id), work_unit_id
    )
    collected.extend(calculation_events)

    verifications = require_verification_report_coordinates_current(
        vr_repo.load(operation=operation), operation=operation
    )
    collected.extend(_verification_history_events(catalogue, verifications.values(), revision_ids))

    filings = fr_repo.load(operation=operation)
    collected.extend(_filing_history_events(catalogue, filings.values(), work_unit_id))

    # The merge order of the per-object streams above is not meaningful, so
    # same-instant events would otherwise inherit it. Ordering on the shared
    # key keeps this projection identical to every other bucket-event view.
    collected.sort(key=bucket_event_order_key)
    return WorkUnitHistory(
        bucket_id=work_unit.bucket_id,
        work_unit_id=work_unit_id,
        events=tuple(collected),
    )


_MODELO_HISTORY_TAXONOMY_PREFIX = "MODELO_"
"""Enum-member prefix naming the declared modelo bucket-event family.

Keyed on the member NAME rather than the value string on purpose. Three
:class:`BucketEventType` members carry values beginning ``modelo.036.`` while
belonging to the declared CENSO family, so a value-prefix derivation would
widen this history into censo territory -- a product decision, not a
projection detail.
"""


def admitted_modelo_history_event_types() -> frozenset[BucketEventType]:
    """Return every event type admissible into a per-modelo history, derived from the taxonomy.

    Derived at call time from :class:`cadrumo.domain.buckets.event.BucketEventType`
    rather than recorded as a literal set, because a literal one drifts
    silently. The adapter this policy was lifted from held a hand-written set
    admitting 11 of the 22 live members, and the drift was not theoretical:
    ``MODELO_LIVE_EVIDENCE_STAMPED`` and ``MODELO_WORK_UNIT_CREATED`` both
    carry the ``modelo``, ``filing_year`` and ``period`` payload keys this
    history filters on and were both dropped, so the operator was shown a work
    unit being discarded but never created, under a command documented as
    covering every lifecycle stage. Nothing failed, because a stale literal
    reports absence exactly as it reports emptiness.

    Admission by type is deliberately broad: it is
    :func:`read_modelo_lifecycle_history_page`'s SUBJECT filter that selects, and an event
    carrying no ``modelo`` payload key self-excludes there. That division is
    what makes a newly declared event type impossible to drop by omission.
    """
    return frozenset(
        event_type for event_type in BucketEventType if event_type.name.startswith(_MODELO_HISTORY_TAXONOMY_PREFIX)
    )


def _event_filing_year(payload: Mapping[str, str]) -> str:
    """Return the filing year a persisted event payload declares.

    ``year`` is read as a fallback for ``filing_year``. No live emitter writes
    it -- every module emitting a ``MODELO_*`` event writes ``filing_year`` --
    but the bucket-event log is append-only and persisted, and the modelo
    payload schema has already moved a version, so payloads written under the
    older shape may still be on disk. The version constant records no migration
    note either way, so the fallback is kept rather than dropped: losing a
    persisted history row would be invisible to the operator, and an absence
    that reports as an empty result is the failure this projection exists to
    avoid.
    """
    return (payload.get("filing_year") or payload.get("year") or "").strip()


class ModeloLifecycleHistory(BaseModel):
    """One page of the event timeline for one modelo across every work unit, newest recorded first.

    The sibling of :class:`WorkUnitHistory` at the other subject grain: that
    one narrows to a single :class:`~WorkUnit` lifecycle, this one spans every
    work unit that filed the same modelo, optionally narrowed to one filing
    year and period. ``next_cursor`` continues after ``events`` and is
    ``None`` after the last page.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: ModeloCode
    filing_year: int | None = None
    period: str | None = None
    events: tuple[BucketEvent, ...] = Field(default_factory=tuple)
    next_cursor: str | None = None


def read_modelo_lifecycle_history_page(
    modelo: str,
    *,
    filing_year: int | None = None,
    period: str | None = None,
    ports: ModeloHistoryPorts,
    page: PageRequest,
    operation: str,
    profile_id: UUID,
) -> ModeloLifecycleHistory:
    """Return one page of the bucket events recorded against ``modelo``, newest recorded first.

    Serves ``aeat app modelo history``. Admission is the taxonomy-derived set
    from :func:`admitted_modelo_history_event_types`; selection is the event
    payload's own ``modelo`` subject key, optionally narrowed by
    ``filing_year`` and ``period``. The store keeps a keyed route per event
    naming a modelo, so a page reads only the events of ``modelo`` whatever
    else the history records.

    ``modelo`` is validated into :class:`ModeloCode` before anything is loaded,
    so a malformed identifier is refused rather than answered with an empty
    timeline. An empty result then means the modelo has no history, which is a
    different fact from the identifier never having been able to have one.

    The page's cursor names ``operation``, ``profile_id`` and these filters, so
    it continues only the read it was served for.

    The function never writes to repositories and never contacts AEAT.

    Raises:
        PageCursorRefusedError: The cursor is malformed or altered, or it
            continues another operation, profile or filter.

    See Also:
        :func:`assemble_work_unit_history`:
            The same projection at the single-work-unit subject grain.
    """
    subject = ModeloCode(modelo)
    admitted = admitted_modelo_history_event_types()
    wanted_year = None if filing_year is None else str(filing_year)

    def keep(event: BucketEvent) -> bool:
        payload = event.payload
        return (
            event.event_type in admitted
            and payload.get("modelo", "") == subject
            and (wanted_year is None or _event_filing_year(payload) == wanted_year)
            and (period is None or payload.get("period", "") == period)
        )

    events, next_cursor = bucket_event_page(
        keyed_bucket_event_reader(ports.bucket_event_repository),
        selection=BucketEventSelection(modelos=frozenset({str(subject)})),
        keep=keep,
        request=page,
        operation=operation,
        profile_id=profile_id,
        filter_digest=bucket_event_filter_digest({"modelo": str(subject), "year": wanted_year, "period": period}),
    )
    return ModeloLifecycleHistory(
        modelo=subject,
        filing_year=filing_year,
        period=period,
        events=events,
        next_cursor=next_cursor,
    )


__all__ = [
    "ModeloLifecycleHistory",
    "WorkUnitHistory",
    "admitted_modelo_history_event_types",
    "assemble_work_unit_history",
    "read_modelo_lifecycle_history_page",
]
