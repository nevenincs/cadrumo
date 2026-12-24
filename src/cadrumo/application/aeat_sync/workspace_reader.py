"""Read the local-only AEAT Sync workspace an installed session starts from.

Core type: :class:`~cadrumo.domain.portals.codes.Portal`.

Every fact this workspace shows is either observed AT the AEAT or derived from
comparing local records against such an observation, and the decision that
governs this surface is explicit: initial load is local-only, and reaching the
AEAT is always an operator action with visible progress and result.

The projection restores the profile, local filing records, stored census
evidence and stored filed-declaration captures, the latter through the same
evidence join the overview calendar uses. Sources without a stored capture
remain NEVER_CAPTURED; a local
authority with no installed reader is UNAVAILABLE. A zero filing count is an
observed zero and stays distinguishable from both.

What the workspace does offer, even before a pull, are the pull actions
themselves, joined to the operation contracts the session actually composed —
which is what makes the destination worth reaching in a fresh session.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Container, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from ...core.errors.hierarchy import InternalInvariantError
from ...core.period import PeriodKind, registry_period_kind
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.work_unit import WorkUnitState
from ...domain.portals.codes import Portal
from ...domain.portals.registry import get_portal
from ..modelo.reconciliation_records import ModeloReconciliationRecord
from ..operations.models import OperationDefinitionId
from ..operator_actions.catalogue import OPERATOR_ACTION_CATALOGUE
from ..operator_actions.models import ActionReference
from ..overview.calendar_models import OverviewAeatSubmissionState
from ..overview.home import HomeAvailability
from ..user_profile.censal_observation import CensalObservation
from ..user_profile.censo_sync import CENSAL_ADOPTABLE_PATHS, censal_facts_from_read
from .reconciliation_reader import reconciliation_rows, reconciliation_source_state
from .workspace import (
    AEAT_SYNC_STALENESS_HORIZONS,
    AeatSyncAeatObservationState,
    AeatSyncAreaState,
    AeatSyncAreaStatusV1,
    AeatSyncCensusCategory,
    AeatSyncCensusStatus,
    AeatSyncDiscrepancyKind,
    AeatSyncFiledDifference,
    AeatSyncFiledLocalRecord,
    AeatSyncFiledMatch,
    AeatSyncFiledPeriodCountsV1,
    AeatSyncFiledRemoteRead,
    AeatSyncFiledRowV1,
    AeatSyncIdentityCheckV1,
    AeatSyncIvaWalletTargetV1,
    AeatSyncJustificanteState,
    AeatSyncLocalFilingState,
    AeatSyncNotificationDocumentV1,
    AeatSyncOverviewArea,
    AeatSyncRefusedSnapshotV1,
    AeatSyncSelectionScopeV1,
    AeatSyncSourceState,
    AeatSyncStatusArea,
    AeatSyncStatusV1,
    AeatSyncWorkspaceAvailability,
    AeatSyncWorkspaceCensusRowV1,
    AeatSyncWorkspaceFactV1,
    AeatSyncWorkspaceFiledDeclarationRowV1,
    AeatSyncWorkspaceOverviewRowV1,
    AeatSyncWorkspaceProjectionError,
    AeatSyncWorkspaceProjectionV1,
    AeatSyncWorkspaceSource,
    AeatSyncWorkspaceSourceObservationV1,
    AeatSyncWorkspaceZone,
    AeatSyncWorkspaceZoneObservationV1,
    aeat_sync_workspace_sources,
    project_aeat_sync_workspace,
    source_observation_is_observable,
)

if TYPE_CHECKING:
    from datetime import timedelta

    from ...core.filing_year import FilingYear
    from ...core.identifier_grammar import NamespacedId
    from ...core.period import Period
    from ...core.time.utc import UtcInstant
    from ...domain.modelos.filing_record import ModeloRecord
    from ...domain.modelos.work_unit import WorkUnit
    from ..operations.registry import OperationPublicContractSetV1, OperationPublicDefinitionContractV1
    from ..overview.calendar_models import OverviewCalendarFilingEvidence
    from ..overview.evidence import CalendarEvidenceProjection

_AEAT_SOURCES: Final[frozenset[AeatSyncWorkspaceSource]] = frozenset(
    {
        AeatSyncWorkspaceSource.AEAT_CENSUS,
        AeatSyncWorkspaceSource.AEAT_FILED_DECLARATIONS,
        AeatSyncWorkspaceSource.AEAT_NOTIFICATIONS,
    }
)

_NEVER_PULLED: Final[str] = "workbench.aeat_sync.never_pulled"
_CENSUS_HISTORY_UNREADABLE: Final[str] = "workbench.aeat_sync.census_history_unreadable"
"""A stored record that might hold the newest census capture cannot be read, so none is vouched for."""
_CAPTURE_REFUSED: Final[NamespacedId] = "aeat_sync.status.capture_refused"
"""Every stored capture of the area was refused, so none can date it."""
_SNAPSHOT_SCHEMA_OUTDATED: Final[NamespacedId] = "aeat_sync.status.snapshot_schema_outdated"
"""Every stored capture of the area was written under an older storage schema, so none can be read."""
_READER_NOT_COMPOSED: Final[str] = "workbench.aeat_sync.local_reader_not_composed"
"""A local authority exists, but this session did not compose its reader.

An unbound reader is distinct from a successfully read empty store.
"""

_OVERVIEW_ACTIONS: Final[dict[AeatSyncOverviewArea, tuple[str, ...]]] = {
    AeatSyncOverviewArea.CENSUS: ("operator.profile.edit",),
    AeatSyncOverviewArea.FILED_DECLARATIONS: ("operator.live.filed.pull_all", "operator.modelo.filing_record.list"),
    AeatSyncOverviewArea.NOTIFICATIONS: ("operator.live.notifications.list",),
    AeatSyncOverviewArea.EVIDENCE_COMPARISON: ("operator.overview.explain",),
    AeatSyncOverviewArea.RECONCILIATION: ("operator.overview.explain",),
}
"""The catalogue actions each overview area may offer before any pull."""

_OVERVIEW_OPERATIONS: Final[dict[AeatSyncOverviewArea, tuple[str, ...]]] = {
    AeatSyncOverviewArea.CENSUS: ("user-profile.censo-review",),
    AeatSyncOverviewArea.FILED_DECLARATIONS: ("live.filed-history.pull",),
    AeatSyncOverviewArea.NOTIFICATIONS: ("live.notifications.list",),
    AeatSyncOverviewArea.EVIDENCE_COMPARISON: ("live.filed-history.pull",),
    AeatSyncOverviewArea.RECONCILIATION: (),
}

_OPERATION_ACTION_IDS: Final[frozenset[str]] = frozenset(
    {
        "operator.live.filed.pull",
        "operator.live.filed.pull_all",
        "operator.live.notifications.list",
    }
)


_READABLE_AVAILABILITIES: Final[frozenset[AeatSyncWorkspaceAvailability]] = frozenset(
    {
        AeatSyncWorkspaceAvailability.AVAILABLE,
        AeatSyncWorkspaceAvailability.STALE,
        AeatSyncWorkspaceAvailability.NEVER_CAPTURED,
    }
)
"""The filed-capture availabilities that are not a failure to read the store."""

_LOCAL_REFUSALS: Final[dict[AeatSyncWorkspaceSource, str]] = {
    AeatSyncWorkspaceSource.LOCAL_NOTIFICATION_CUSTODY: _READER_NOT_COMPOSED,
}
"""Sources whose refusal is a composition gap rather than a missing authority."""

_AEAT_FIGURES_NOT_READ: Final[str] = "workbench.aeat_sync.aeat_figures_not_read"
"""Filed-declaration captures were read, but they hold no declaration figures.

Evidence comparison compares figures. A captured register row names a
submission, not its casilla values, so that zone's AEAT side stays unread:
reporting it observable would publish zero discrepancies for a comparison
nobody ran.
"""

_AEAT_OBSERVATION_STATES: Final[dict[OverviewAeatSubmissionState, AeatSyncAeatObservationState]] = {
    OverviewAeatSubmissionState.SUBMITTED_OBSERVED: AeatSyncAeatObservationState.SUBMITTED,
    OverviewAeatSubmissionState.ACCEPTED: AeatSyncAeatObservationState.ACCEPTED,
    # A verified receipt is carried on the justificante axis; the submission
    # axis claims no more than the register showed.
    OverviewAeatSubmissionState.JUSTIFICANTE_VERIFIED: AeatSyncAeatObservationState.SUBMITTED,
}

type _NaturalKey = tuple[str, int, str]


def _observed_filings(
    filed_evidence: CalendarEvidenceProjection | None,
) -> dict[_NaturalKey, OverviewCalendarFilingEvidence]:
    """Index the uncontested AEAT filings the shared calendar evidence join observed.

    Rows whose register evidence conflicts or raises a concern are not
    promoted: they cannot establish a submission, and this surface has no
    state that would show them as anything but observed.
    """
    if filed_evidence is None:
        return {}
    return {
        (row.modelo, row.filing_year, row.period.registry_token): row
        for row in filed_evidence.evidence
        if row.modelo is not None
        and row.filing_year is not None
        and row.period is not None
        and row.aeat_filed
        and row.aeat_submission_state in _AEAT_OBSERVATION_STATES
    }


def _filed_source_observation(
    filed_evidence: CalendarEvidenceProjection | None,
    *,
    observed_count: int,
) -> AeatSyncWorkspaceSourceObservationV1:
    """Carry the stored filed-declaration read's own availability and capture time.

    `None` means this session composed no read of the stored captures, which
    keeps the pre-pull answer. Otherwise the calendar read's availability is
    preserved: never captured, unavailable and stale stay distinct, and an
    available read with no observed filing is an observed zero.
    """
    state = None if filed_evidence is None else filed_evidence.aeat_state
    if state is None or state.availability is HomeAvailability.NEVER_CAPTURED:
        return AeatSyncWorkspaceSourceObservationV1(
            source=AeatSyncWorkspaceSource.AEAT_FILED_DECLARATIONS,
            availability=AeatSyncWorkspaceAvailability.NEVER_CAPTURED,
            refusal=_NEVER_PULLED,
        )
    availability = AeatSyncWorkspaceAvailability(state.availability.value)
    if not source_observation_is_observable(availability):
        return AeatSyncWorkspaceSourceObservationV1(
            source=AeatSyncWorkspaceSource.AEAT_FILED_DECLARATIONS,
            availability=availability,
            refusal=state.reason_code,
        )
    if state.observed_at is None:
        raise AeatSyncWorkspaceProjectionError("observed filed-declaration evidence lacks its capture time")
    return AeatSyncWorkspaceSourceObservationV1(
        source=AeatSyncWorkspaceSource.AEAT_FILED_DECLARATIONS,
        availability=availability,
        observed_at=state.observed_at,
        refusal=state.reason_code,
        item_count=observed_count,
    )


def _local_observation(
    source: AeatSyncWorkspaceSource,
    *,
    observed_at: UtcInstant,
    item_count: int | None,
    refusal: str = _READER_NOT_COMPOSED,
) -> AeatSyncWorkspaceSourceObservationV1:
    if item_count is None:
        return AeatSyncWorkspaceSourceObservationV1(
            source=source,
            availability=AeatSyncWorkspaceAvailability.UNAVAILABLE,
            refusal=refusal,
        )
    return AeatSyncWorkspaceSourceObservationV1(
        source=source,
        availability=AeatSyncWorkspaceAvailability.AVAILABLE,
        observed_at=observed_at,
        item_count=item_count,
    )


def _observation(
    source: AeatSyncWorkspaceSource,
    *,
    zone: AeatSyncWorkspaceZone,
    observed_at: UtcInstant,
    profile_count: int,
    filing_count: int,
    custody_count: int | None,
    census_observation: CensalObservation | None,
    census_unreadable: bool,
    filed_source: AeatSyncWorkspaceSourceObservationV1,
    reconciliation_count: int | None,
) -> AeatSyncWorkspaceSourceObservationV1:
    if source is AeatSyncWorkspaceSource.AEAT_FILED_DECLARATIONS:
        if zone is AeatSyncWorkspaceZone.EVIDENCE_COMPARISON and filed_source.observed_at is not None:
            return AeatSyncWorkspaceSourceObservationV1(
                source=source,
                availability=AeatSyncWorkspaceAvailability.UNAVAILABLE,
                refusal=_AEAT_FIGURES_NOT_READ,
            )
        return filed_source
    if source is AeatSyncWorkspaceSource.AEAT_CENSUS and census_unreadable:
        return AeatSyncWorkspaceSourceObservationV1(
            source=source,
            availability=AeatSyncWorkspaceAvailability.UNAVAILABLE,
            refusal=_CENSUS_HISTORY_UNREADABLE,
        )
    if source is AeatSyncWorkspaceSource.AEAT_CENSUS and census_observation is not None:
        return AeatSyncWorkspaceSourceObservationV1(
            source=source,
            availability=AeatSyncWorkspaceAvailability.AVAILABLE,
            observed_at=census_observation.captured_at,
            item_count=1,
        )
    if source in _AEAT_SOURCES:
        return AeatSyncWorkspaceSourceObservationV1(
            source=source,
            availability=AeatSyncWorkspaceAvailability.NEVER_CAPTURED,
            refusal=_NEVER_PULLED,
        )
    counts = {
        AeatSyncWorkspaceSource.LOCAL_PROFILE: profile_count,
        AeatSyncWorkspaceSource.LOCAL_FILINGS: filing_count,
        AeatSyncWorkspaceSource.LOCAL_NOTIFICATION_CUSTODY: custody_count,
        AeatSyncWorkspaceSource.LOCAL_RECONCILIATION: reconciliation_count,
    }
    return _local_observation(
        source,
        observed_at=observed_at,
        item_count=counts[source],
        refusal=_LOCAL_REFUSALS.get(source, _READER_NOT_COMPOSED),
    )


def _admitted_capabilities(
    area: AeatSyncOverviewArea,
    contracts: OperationPublicContractSetV1,
) -> tuple[tuple[ActionReference, ...], tuple[OperationDefinitionId, ...]]:
    """Offer only the actions whose operations this session actually composed."""
    admitted = {contract.definition_id: contract for contract in contracts.definitions}
    operations = _area_operations(area, admitted)
    joined_actions = _joined_action_references(operations, admitted)
    return _area_actions(area, joined_actions), operations


def _area_operations(
    area: AeatSyncOverviewArea,
    admitted: Mapping[OperationDefinitionId, OperationPublicDefinitionContractV1],
) -> tuple[OperationDefinitionId, ...]:
    """Keep admitted operation IDs in registry order for one overview area."""
    area_operation_ids = set(_OVERVIEW_OPERATIONS[area])
    return tuple(definition_id for definition_id in admitted if definition_id in area_operation_ids)


def _joined_action_references(
    operations: tuple[OperationDefinitionId, ...],
    admitted: Mapping[OperationDefinitionId, OperationPublicDefinitionContractV1],
) -> tuple[ActionReference, ...]:
    """Collect action references attached to the area's admitted operations."""
    return tuple(
        reference for definition_id in operations if (reference := admitted[definition_id].action_reference) is not None
    )


def _area_actions(
    area: AeatSyncOverviewArea,
    joined_actions: tuple[ActionReference, ...],
) -> tuple[ActionReference, ...]:
    """Project catalogue actions, gating pull actions on composed operations."""
    return tuple(
        ActionReference(action_id=OPERATOR_ACTION_CATALOGUE.lookup(action_id).action_id)
        for action_id in _OVERVIEW_ACTIONS[area]
        if _action_is_admitted(action_id, joined_actions)
    )


def _action_is_admitted(action_id: str, joined_actions: tuple[ActionReference, ...]) -> bool:
    """Return whether an operation-backed action has its exact operation."""
    return action_id not in _OPERATION_ACTION_IDS or any(joined.action_id == action_id for joined in joined_actions)


_LOCALLY_READ_AREAS: Final[frozenset[AeatSyncOverviewArea]] = frozenset(
    {
        AeatSyncOverviewArea.CENSUS,
        AeatSyncOverviewArea.FILED_DECLARATIONS,
        AeatSyncOverviewArea.EVIDENCE_COMPARISON,
    }
)
"""Areas whose local authority this session reads unconditionally.

Census reads the authenticated profile record; filed declarations and evidence
comparison both declare local.filings as their local source, and the door loads
that catalogue.

Notifications is NOT here because whether it was read is a fact about this
session rather than about the area: custody is read when the door composed a
reader and not read when it did not, and `_locally_read_areas` decides that per
call. Reconciliation is projected separately from its persisted comparison records.
"""


def _locally_read_areas(*, custody_count: int | None) -> frozenset[AeatSyncOverviewArea]:
    """Which areas this particular session actually read a local authority for.

    Notifications joins only when custody was read. `None` means the door
    composed no custody reader, and reporting the area as observed-and-empty
    would claim a look that never happened.
    """
    if custody_count is None:
        return _LOCALLY_READ_AREAS
    return _LOCALLY_READ_AREAS | {AeatSyncOverviewArea.NOTIFICATIONS}


def _local_area_is_populated(
    area: AeatSyncOverviewArea,
    *,
    filing_count: int,
    custody_count: int | None,
) -> bool:
    """Whether the local authority this area reads holds anything."""
    if area is AeatSyncOverviewArea.CENSUS:
        # The profile record exists by construction: the session authenticated
        # against it before any of this ran.
        return True
    if area is AeatSyncOverviewArea.NOTIFICATIONS:
        # Reached only when custody was read, so a zero here is a proven zero:
        # documents are in custody, or genuinely none are.
        return bool(custody_count)
    return filing_count > 0


def _aeat_side(
    area: AeatSyncOverviewArea,
    *,
    census_observation: CensalObservation | None,
    filed_source: AeatSyncWorkspaceSourceObservationV1,
) -> tuple[AeatSyncSourceState, UtcInstant | None]:
    """State what stored AEAT evidence establishes for one area, and when."""
    if area is AeatSyncOverviewArea.CENSUS and census_observation is not None:
        return AeatSyncSourceState.PRESENT, census_observation.captured_at
    if area is AeatSyncOverviewArea.FILED_DECLARATIONS and filed_source.observed_at is not None:
        present = bool(filed_source.item_count)
        return (AeatSyncSourceState.PRESENT if present else AeatSyncSourceState.ABSENT), filed_source.observed_at
    return AeatSyncSourceState.NOT_OBSERVED, None


def _area_discrepancy(local: AeatSyncSourceState, aeat: AeatSyncSourceState) -> AeatSyncDiscrepancyKind:
    """Name the area-level outcome the two observed sides support."""
    if AeatSyncSourceState.NOT_OBSERVED in {local, aeat}:
        return AeatSyncDiscrepancyKind.UNOBSERVED
    if AeatSyncSourceState.INCOMPLETE in {local, aeat}:
        return AeatSyncDiscrepancyKind.INCOMPLETE
    if local is aeat:
        return AeatSyncDiscrepancyKind.NONE
    if local is AeatSyncSourceState.ABSENT:
        return AeatSyncDiscrepancyKind.AEAT_ONLY
    if aeat is AeatSyncSourceState.ABSENT:
        return AeatSyncDiscrepancyKind.LOCAL_ONLY
    if AeatSyncSourceState.CONFLICT in {local, aeat}:
        return AeatSyncDiscrepancyKind.CONTRADICTORY_SOURCE
    return AeatSyncDiscrepancyKind.STATE_MISMATCH


def _overview_row(
    area: AeatSyncOverviewArea,
    *,
    observed_at: UtcInstant,
    filing_count: int,
    custody_count: int | None,
    contracts: OperationPublicContractSetV1,
    census_observation: CensalObservation | None = None,
    filed_source: AeatSyncWorkspaceSourceObservationV1,
    reconciliations: tuple[ModeloReconciliationRecord, ...] | None = None,
) -> AeatSyncWorkspaceOverviewRowV1:
    """State only what the local side genuinely observed for this area.

    Stored census evidence establishes remote presence at its capture time.
    The census detail rows separately compare individual profile fields.
    Stored filed-declaration captures establish the filed area's AEAT side;
    evidence comparison stays unobserved because captures hold no figures.

    The local side is a THREE-way answer, not two. An area whose local source
    this session read reports PRESENT when it holds records and ABSENT when it
    genuinely holds none -- an observed zero. NOT_OBSERVED is reserved for an
    area whose local authority was never read at all. Collapsing the observed
    zero into NOT_OBSERVED would report a source the session did read as one it
    did not, and would contradict this projection's own source observation,
    which already says available with a count of zero.
    """
    local_state = AeatSyncSourceState.NOT_OBSERVED
    local_observed_at = None
    if area in _locally_read_areas(custody_count=custody_count):
        local_state = (
            AeatSyncSourceState.PRESENT
            if _local_area_is_populated(area, filing_count=filing_count, custody_count=custody_count)
            else AeatSyncSourceState.ABSENT
        )
        local_observed_at = observed_at
    actions, operations = _admitted_capabilities(area, contracts)
    aeat_state, aeat_observed_at = _aeat_side(area, census_observation=census_observation, filed_source=filed_source)
    if area is AeatSyncOverviewArea.RECONCILIATION and reconciliations is not None:
        local_state = AeatSyncSourceState.PRESENT if reconciliations else AeatSyncSourceState.ABSENT
        local_observed_at = observed_at
        aeat_state, aeat_observed_at = _reconciliation_overview_state(
            reconciliations,
            aeat_state,
            aeat_observed_at,
        )
    return AeatSyncWorkspaceOverviewRowV1(
        area=area,
        local_state=local_state,
        aeat_state=aeat_state,
        aeat_observed_at=aeat_observed_at,
        local_observed_at=local_observed_at,
        discrepancy_kind=_area_discrepancy(local_state, aeat_state),
        supported_actions=actions,
        supported_operations=operations,
    )


def _reconciliation_overview_state(
    reconciliations: tuple[ModeloReconciliationRecord, ...],
    aeat_state: AeatSyncSourceState,
    aeat_observed_at: UtcInstant | None,
) -> tuple[AeatSyncSourceState, UtcInstant | None]:
    if reconciliations:
        rows = reconciliation_rows(
            bucket_id=reconciliations[0].bucket_id, subject_key="overview", records=reconciliations
        )
        aeat_state = reconciliation_source_state(
            has_diffs=any(fact.row.diffs for fact in rows),
            has_advisories=any(fact.row.advisory_count for fact in rows),
        )
        aeat_observed_at = max(record.reconciled_at for record in reconciliations)
    return aeat_state, aeat_observed_at


_CENSUS_FIELD_CATEGORIES: Final[dict[str, AeatSyncCensusCategory]] = {
    "contact.fiscal_address": AeatSyncCensusCategory.ADDRESS,
    "contact.postcode": AeatSyncCensusCategory.ADDRESS,
    "contact.fiscal_address_cadastral_reference": AeatSyncCensusCategory.ADDRESS,
    "contact.fiscal_address_province_code": AeatSyncCensusCategory.ADDRESS,
    "contact.fiscal_address_municipality_code": AeatSyncCensusCategory.ADDRESS,
    "contact.fiscal_address_municipality_name": AeatSyncCensusCategory.ADDRESS,
    "censo.aeat_delegacion_code": AeatSyncCensusCategory.OTHER,
    "censo.aeat_administracion_code": AeatSyncCensusCategory.OTHER,
    "censo.aeat_administracion_name": AeatSyncCensusCategory.OTHER,
    "censo.activity_start_date": AeatSyncCensusCategory.ACTIVITY,
    "censo.activity_end_date": AeatSyncCensusCategory.ACTIVITY,
}
"""Which censo field each comparable path belongs to.

Keyed by `CENSAL_ADOPTABLE_PATHS` rather than by a list written here, because
that tuple is the authority on which profile paths an AEAT censal read can
speak to at all. Inventing a wider set would produce rows that a real pull
could never fill, and the module-load check below fails the moment the two
drift apart -- a path added there and forgotten here is otherwise a row that
silently disappears from the operator's census.
"""

if set(_CENSUS_FIELD_CATEGORIES) != set(CENSAL_ADOPTABLE_PATHS):  # pragma: no cover - guarded at import
    raise InternalInvariantError("census categories and the censal adoptable paths disagree")


def _census_rows(
    *,
    bucket_id: str,
    subject_key: str,
    censo_values: Mapping[str, str],
    contracts: OperationPublicContractSetV1,
    observation: CensalObservation | None = None,
) -> tuple[AeatSyncWorkspaceFactV1[AeatSyncWorkspaceCensusRowV1], ...]:
    """Compare populated remote facts with the local profile's declared values.

    Missing remote facts remain unobserved: historical captures cannot prove
    an explicit blank. The complete captured evidence is projected separately.
    """
    actions, operations = _admitted_capabilities(AeatSyncOverviewArea.CENSUS, contracts)
    remote = {} if observation is None else {fact.path: str(fact.value) for fact in censal_facts_from_read(observation)}
    return tuple(
        AeatSyncWorkspaceFactV1(
            bucket_id=bucket_id,
            subject_key=subject_key,
            row=AeatSyncWorkspaceCensusRowV1(
                path=path,
                category=_CENSUS_FIELD_CATEGORIES[path],
                status=(
                    AeatSyncCensusStatus.NOT_COMPARED
                    if path not in remote
                    else AeatSyncCensusStatus.UNCHANGED
                    if censo_values.get(path, "").strip() == remote.get(path, "").strip()
                    else AeatSyncCensusStatus.UNSET
                    if not censo_values.get(path, "")
                    else AeatSyncCensusStatus.CONFLICT
                ),
                local_value=censo_values.get(path, ""),
                aeat_value=remote.get(path),
                supported_actions=actions,
                supported_operations=operations,
            ),
        )
        for path in CENSAL_ADOPTABLE_PATHS
    )


def _filed_declaration_rows(
    *,
    bucket_id: str,
    subject_key: str,
    filings: tuple[ModeloRecord, ...],
    contracts: OperationPublicContractSetV1,
    observed: Mapping[_NaturalKey, OverviewCalendarFilingEvidence],
    aeat_observed_at: UtcInstant | None,
) -> tuple[AeatSyncWorkspaceFactV1[AeatSyncWorkspaceFiledDeclarationRowV1], ...]:
    """Join what this profile filed locally with what stored AEAT captures observed.

    The local half is a fact the session already holds, and withholding it
    until a pull happens would understate what the operator has done. The AEAT
    half comes from the shared calendar evidence join over stored captures:
    an observed submission and a verified justificante stay separate axes, and
    a declaration AEAT shows with no local filing still earns a row. Without a
    capture both AEAT axes stay NOT OBSERVED.

    One row per address. A superseded record and its replacement describe the
    same declaration, so the row carries the LATEST filing for each address
    rather than one row per revision.
    """
    area_actions, operations = _admitted_capabilities(AeatSyncOverviewArea.FILED_DECLARATIONS, contracts)
    # The whole-history pull is the area's offer on its overview row; one declaration's row does not carry it.
    actions = tuple(action for action in area_actions if action.action_id != "operator.live.filed.pull_all")
    latest = _latest_filings(filings)
    rows: list[AeatSyncWorkspaceFactV1[AeatSyncWorkspaceFiledDeclarationRowV1]] = []
    for key in sorted(latest.keys() | observed.keys()):
        record, evidence = latest.get(key), observed.get(key)
        rows.append(
            _filed_declaration_fact(
                bucket_id,
                subject_key,
                key,
                record,
                evidence,
                aeat_observed_at,
                actions,
                operations,
            )
        )
    return tuple(rows)


def _latest_filings(filings: tuple[ModeloRecord, ...]) -> dict[_NaturalKey, ModeloRecord]:
    latest: dict[_NaturalKey, ModeloRecord] = {}
    for record in filings:
        key = (str(record.modelo), record.filing_year, record.period.registry_token)
        current = latest.get(key)
        if current is None or record.filed_at > current.filed_at:
            latest[key] = record
    return latest


def _filed_declaration_fact(
    bucket_id: str,
    subject_key: str,
    key: _NaturalKey,
    record: ModeloRecord | None,
    evidence: OverviewCalendarFilingEvidence | None,
    aeat_observed_at: UtcInstant | None,
    actions: tuple[ActionReference, ...],
    operations: tuple[OperationDefinitionId, ...],
) -> AeatSyncWorkspaceFactV1[AeatSyncWorkspaceFiledDeclarationRowV1]:
    aeat_at = None if evidence is None else aeat_observed_at
    verified = evidence is not None and evidence.justificante_verified
    return AeatSyncWorkspaceFactV1(
        bucket_id=bucket_id,
        subject_key=subject_key,
        row=AeatSyncWorkspaceFiledDeclarationRowV1(
            modelo=record.modelo if record is not None else ModeloCode(key[0]),
            filing_year=key[1],
            period=record.period if record is not None else _evidence_period(evidence),
            local_filing_state=(
                AeatSyncLocalFilingState.NOT_OBSERVED if record is None else AeatSyncLocalFilingState.FILED
            ),
            local_filed_at=None if record is None else record.filed_at,
            aeat_observation_state=(
                AeatSyncAeatObservationState.NOT_OBSERVED
                if evidence is None
                else _AEAT_OBSERVATION_STATES[evidence.aeat_submission_state]
            ),
            aeat_observed_at=aeat_at,
            justificante_state=(
                AeatSyncJustificanteState.VERIFIED if verified else AeatSyncJustificanteState.NOT_OBSERVED
            ),
            justificante_observed_at=aeat_at if verified else None,
            supported_actions=actions,
            supported_operations=operations,
        ),
    )


def _evidence_period(evidence: OverviewCalendarFilingEvidence | None) -> Period:
    """Return the period of an indexed AEAT observation, which always carries one."""
    if evidence is None or evidence.period is None:
        raise InternalInvariantError("an AEAT-only filed row requires its observed period")
    return evidence.period


def read_local_aeat_sync_workspace_projection(
    *,
    bucket_id: str,
    subject_key: str,
    observed_at: UtcInstant,
    filings: tuple[ModeloRecord, ...],
    operation_contracts: OperationPublicContractSetV1,
    custody_count: int | None = None,
    censo_values: Mapping[str, str] | None = None,
    census_observation: CensalObservation | None = None,
    census_unreadable: bool = False,
    filed_evidence: CalendarEvidenceProjection | None = None,
    reconciliations: tuple[ModeloReconciliationRecord, ...] | None = None,
) -> AeatSyncWorkspaceProjectionV1:
    """Project local state and stored AEAT census and filing captures for one authenticated profile.

    `filed_evidence` is the calendar evidence join over this profile's stored
    filed-declaration captures, already scoped to `subject_key`. `None` means
    this session composed no such read, and the AEAT filing side stays never
    captured; otherwise its availability and capture time are preserved.

    `census_unreadable` says the stored census history could not be read, which
    leaves the census source unavailable, never "never captured".

    `custody_count` is how many notification documents this profile already
    holds locally. `None` means this session did not read the store -- distinct
    from `0`, which means it read and found nothing, a proven zero the operator
    can act on.

    `censo_values` is the profile's own censo field values, keyed by schema
    path. `None` means this session did not read the profile record, and the
    census zone stays empty; an empty mapping means it read one that declares
    none of those fields, which still produces a full set of rows carrying
    observed blanks. The two are different answers and the census zone shows
    them differently.

    Core types:
    :class:`~cadrumo.domain.modelos.filing_record.ModeloRecord`.
    """
    # Refused before any fact is built: a row carrying a blank subject would
    # otherwise fail as a bare ValueError instead of the projection refusal.
    if not subject_key.strip():
        raise AeatSyncWorkspaceProjectionError("subject key cannot be blank")
    stored_comparisons = reconciliation_rows(
        bucket_id=bucket_id, subject_key=subject_key, records=reconciliations or ()
    )
    observed_filings = _observed_filings(filed_evidence)
    filed_source = _filed_source_observation(filed_evidence, observed_count=len(observed_filings))
    return project_aeat_sync_workspace(
        bucket_id=bucket_id,
        subject_key=subject_key,
        zone_observations=tuple(
            AeatSyncWorkspaceZoneObservationV1(
                zone=zone,
                sources=tuple(
                    _observation(
                        source,
                        zone=zone,
                        observed_at=observed_at,
                        profile_count=1,
                        filing_count=len(filings),
                        custody_count=custody_count,
                        census_observation=census_observation,
                        census_unreadable=census_unreadable,
                        filed_source=filed_source,
                        reconciliation_count=None if reconciliations is None else len(reconciliations),
                    )
                    for source in aeat_sync_workspace_sources(zone)
                ),
            )
            for zone in AeatSyncWorkspaceZone
        ),
        action_catalogue=OPERATOR_ACTION_CATALOGUE,
        operation_contracts=operation_contracts,
        overview=tuple(
            AeatSyncWorkspaceFactV1(
                bucket_id=bucket_id,
                subject_key=subject_key,
                row=_overview_row(
                    area,
                    observed_at=observed_at,
                    filing_count=len(filings),
                    custody_count=custody_count,
                    contracts=operation_contracts,
                    census_observation=census_observation,
                    filed_source=filed_source,
                    reconciliations=reconciliations,
                ),
            )
            for area in AeatSyncOverviewArea
        ),
        census=(
            ()
            if censo_values is None
            else _census_rows(
                bucket_id=bucket_id,
                subject_key=subject_key,
                censo_values=censo_values,
                contracts=operation_contracts,
                observation=census_observation,
            )
        ),
        census_observation=(
            None
            if census_observation is None
            else AeatSyncWorkspaceFactV1(
                bucket_id=bucket_id,
                subject_key=subject_key,
                row=census_observation,
            )
        ),
        reconciliation=stored_comparisons,
        filed_declarations=_filed_declaration_rows(
            bucket_id=bucket_id,
            subject_key=subject_key,
            filings=filings,
            contracts=operation_contracts,
            observed=observed_filings,
            aeat_observed_at=filed_source.observed_at,
        ),
    )


@dataclass(frozen=True, slots=True)
class AeatSyncAreaAttempt:
    """The last attempt a sync-run record holds for an area, successful or not."""

    attempted_at: UtcInstant
    succeeded: bool


@dataclass(frozen=True, slots=True)
class AeatSyncNotificationsCapture:
    """The newest stored notification snapshot, reduced to what the status shows.

    ``unread_count`` counts rows the AEAT marked unread. A row whose read state
    the capture did not establish is not counted as unread.
    """

    captured_at: UtcInstant
    unread_count: int


@dataclass(frozen=True, slots=True)
class AeatSyncExpedientesCapture:
    """The newest stored expedientes snapshot, reduced to what the status shows."""

    captured_at: UtcInstant
    declaration_count: int


@dataclass(frozen=True, slots=True)
class AeatSyncStatusSources:
    """Already-loaded stored captures the per-area status judges.

    `None` for a capture means its store was read and holds none; an area whose
    store could not be read at all is named in ``unreadable`` with its refusal,
    which keeps it distinct from an area that was never brought.
    """

    census_observation: CensalObservation | None = None
    filings: tuple[ModeloRecord, ...] = ()
    drafts: tuple[WorkUnit, ...] = ()
    filed_evidence: CalendarEvidenceProjection | None = None
    register_listed: Mapping[_NaturalKey, UtcInstant] = field(default_factory=lambda: MappingProxyType({}))
    """Each return the register listed as filed, with when it was asked."""
    filed_attempt: AeatSyncAreaAttempt | None = None
    notifications: AeatSyncNotificationsCapture | None = None
    iva_wallet_captured_at: UtcInstant | None = None
    borrador_imported_at: UtcInstant | None = None
    borrador_refused: tuple[AeatSyncRefusedSnapshotV1, ...] = ()
    borrador_outdated: int = 0
    identity_checked_at: UtcInstant | None = None
    expedientes: AeatSyncExpedientesCapture | None = None
    unreadable: Mapping[AeatSyncStatusArea, NamespacedId] = field(default_factory=lambda: MappingProxyType({}))
    declares_source_reads: Callable[[tuple[_NaturalKey, ...]], frozenset[_NaturalKey]] | None = None
    """The declarations whose pinned registry revision takes values from earlier filings.

    Called once with every declaration's modelo, filing year and registry
    period token, it answers the subset that declares such dependencies.
    ``None`` means the dependencies were not read, so no source read is offered.
    """


def _area_status(
    area: AeatSyncStatusArea,
    *,
    observed_at: UtcInstant,
    captured_at: UtcInstant | None,
    refusal: NamespacedId | None = None,
    attempt: AeatSyncAreaAttempt | None = None,
    unread_notification_count: int | None = None,
    expediente_declaration_count: int | None = None,
    filed_rows: tuple[AeatSyncFiledRowV1, ...] | None = None,
    refused_snapshots: tuple[AeatSyncRefusedSnapshotV1, ...] = (),
    outdated_stored_snapshots: int = 0,
) -> AeatSyncAreaStatusV1:
    """Judge one area against its backend-owned horizon.

    A capture is possibly stale only when it is strictly older than the horizon,
    so one made exactly a horizon ago is still current. An unreadable store wins
    over any capture time, because a time the store cannot confirm is not proof.
    """
    horizon = AEAT_SYNC_STALENESS_HORIZONS[area]
    last_attempt_at = None if attempt is None else attempt.attempted_at
    last_attempt_succeeded = None if attempt is None else attempt.succeeded
    if refusal is not None:
        return AeatSyncAreaStatusV1(
            area=area,
            state=AeatSyncAreaState.UNAVAILABLE,
            refusal=refusal,
            last_attempt_at=last_attempt_at,
            last_attempt_succeeded=last_attempt_succeeded,
        )
    if captured_at is None and refused_snapshots:
        return AeatSyncAreaStatusV1(
            area=area,
            state=AeatSyncAreaState.UNAVAILABLE,
            refusal=_CAPTURE_REFUSED,
            last_attempt_at=last_attempt_at,
            last_attempt_succeeded=last_attempt_succeeded,
            refused_snapshots=refused_snapshots,
            outdated_stored_snapshots=outdated_stored_snapshots,
        )
    if captured_at is None and outdated_stored_snapshots:
        return AeatSyncAreaStatusV1(
            area=area,
            state=AeatSyncAreaState.UNAVAILABLE,
            refusal=_SNAPSHOT_SCHEMA_OUTDATED,
            last_attempt_at=last_attempt_at,
            last_attempt_succeeded=last_attempt_succeeded,
            outdated_stored_snapshots=outdated_stored_snapshots,
        )
    if captured_at is None:
        return AeatSyncAreaStatusV1(
            area=area,
            state=AeatSyncAreaState.NEVER_BROUGHT,
            last_attempt_at=last_attempt_at,
            last_attempt_succeeded=last_attempt_succeeded,
        )
    return _captured_area_status(
        area,
        horizon=horizon,
        observed_at=observed_at,
        captured_at=captured_at,
        last_attempt_at=last_attempt_at,
        last_attempt_succeeded=last_attempt_succeeded,
        unread_notification_count=unread_notification_count,
        expediente_declaration_count=expediente_declaration_count,
        filed_rows=filed_rows,
        refused_snapshots=refused_snapshots,
        outdated_stored_snapshots=outdated_stored_snapshots,
    )


def _captured_area_status(
    area: AeatSyncStatusArea,
    *,
    horizon: timedelta | None,
    observed_at: UtcInstant,
    captured_at: UtcInstant,
    last_attempt_at: UtcInstant | None,
    last_attempt_succeeded: bool | None,
    unread_notification_count: int | None,
    expediente_declaration_count: int | None,
    filed_rows: tuple[AeatSyncFiledRowV1, ...] | None,
    refused_snapshots: tuple[AeatSyncRefusedSnapshotV1, ...],
    outdated_stored_snapshots: int,
) -> AeatSyncAreaStatusV1:
    """Judge an area that holds a capture: current unless strictly older than its horizon."""
    stale = horizon is not None and observed_at - captured_at > horizon
    return AeatSyncAreaStatusV1(
        area=area,
        state=AeatSyncAreaState.POSSIBLY_STALE if stale else AeatSyncAreaState.CURRENT,
        last_brought_at=captured_at,
        stale_after_days=None if horizon is None else horizon.days,
        last_attempt_at=last_attempt_at,
        last_attempt_succeeded=last_attempt_succeeded,
        unread_notification_count=unread_notification_count,
        expediente_declaration_count=expediente_declaration_count,
        filed_periods=None if filed_rows is None else _filed_period_counts(filed_rows),
        filed_rows=filed_rows,
        refused_snapshots=refused_snapshots,
        outdated_stored_snapshots=outdated_stored_snapshots,
    )


def _contested_filings(
    filed_evidence: CalendarEvidenceProjection | None,
) -> dict[_NaturalKey, OverviewCalendarFilingEvidence]:
    """Index the filings the register shows with evidence that conflicts or raises a concern."""
    if filed_evidence is None:
        return {}
    return {
        (row.modelo, row.filing_year, row.period.registry_token): row
        for row in filed_evidence.evidence
        if row.modelo is not None
        and row.filing_year is not None
        and row.period is not None
        and row.aeat_submission_state is not OverviewAeatSubmissionState.NOT_OBSERVED
        and not row.aeat_filed
    }


def _open_drafts(drafts: tuple[WorkUnit, ...]) -> dict[_NaturalKey, UtcInstant]:
    """Index when each declaration's open work units last changed."""
    latest: dict[_NaturalKey, UtcInstant] = {}
    for unit in drafts:
        if unit.state is not WorkUnitState.BORRADOR:
            continue
        key = (str(unit.modelo), unit.filing_year, unit.period.registry_token)
        current = latest.get(key)
        if current is None or unit.updated_at > current:
            latest[key] = unit.updated_at
    return latest


def _filed_match(
    key: _NaturalKey,
    *,
    record: ModeloRecord | None,
    listed: Container[_NaturalKey],
    contested: Container[_NaturalKey],
) -> AeatSyncFiledMatch:
    if key in contested:
        return AeatSyncFiledMatch.DIFFERING
    if key in listed:
        return AeatSyncFiledMatch.AEAT_ONLY if record is None else AeatSyncFiledMatch.MATCHED
    return AeatSyncFiledMatch.LOCAL_ONLY


def _remote_reads(
    *,
    shown: bool,
    receipt_confirmed: bool,
    declares_source_reads: bool,
) -> tuple[AeatSyncFiledRemoteRead, ...]:
    """Offer the per-declaration AEAT reads that can serve this declaration.

    The register can always be read again for the declaration. Its earlier
    sources are offered only where the pinned registry revision declares
    previous-filing dependencies. A receipt is offered only for a declaration
    the register showed whose justificante is not yet verified.
    """
    reads = [AeatSyncFiledRemoteRead.RECAPTURE]
    if declares_source_reads:
        reads.append(AeatSyncFiledRemoteRead.SOURCES)
    if shown and not receipt_confirmed:
        reads.append(AeatSyncFiledRemoteRead.RECEIPT)
    return tuple(reads)


def _filed_rows(
    sources: AeatSyncStatusSources,
    *,
    aeat_shown_at: UtcInstant,
) -> tuple[AeatSyncFiledRowV1, ...]:
    """Set every declaration either side knows against the other, one row each.

    The AEAT side is the shared calendar evidence join over stored register
    captures, and the register's own last listing for a return whose figures
    are not held; the local side is the latest filing record per declaration, or
    else an open draft. A draft alone is not a filed declaration and makes no
    row. Rows the register shows with conflicting or concerning evidence are
    differing, and what differs is their status.
    """
    local = _latest_filings(sources.filings)
    observed = _observed_filings(sources.filed_evidence)
    contested = _contested_filings(sources.filed_evidence)
    drafts = _open_drafts(sources.drafts)
    rows: list[AeatSyncFiledRowV1] = []
    listed = observed.keys() | sources.register_listed.keys()
    keys = tuple(sorted(local.keys() | listed | contested.keys()))
    declaring: frozenset[_NaturalKey] = (
        frozenset() if sources.declares_source_reads is None else sources.declares_source_reads(keys)
    )
    for key in keys:
        record = local.get(key)
        evidence = observed.get(key) or contested.get(key)
        match = _filed_match(key, record=record, listed=listed, contested=contested)
        draft_at = drafts.get(key)
        if record is not None:
            local_record, local_at = AeatSyncFiledLocalRecord.MARKED_FILED, record.filed_at
        elif draft_at is not None:
            local_record, local_at = AeatSyncFiledLocalRecord.DRAFT, draft_at
        else:
            local_record, local_at = AeatSyncFiledLocalRecord.NONE, None
        # A register that conflicts or raises a concern cannot stand behind a receipt.
        receipt_confirmed = (
            match is not AeatSyncFiledMatch.DIFFERING and evidence is not None and evidence.justificante_verified
        )
        rows.append(
            AeatSyncFiledRowV1(
                modelo=str(ModeloCode(key[0])),
                filing_year=key[1],
                period=None if registry_period_kind(key[2]) is PeriodKind.ANNUAL else key[2],
                match=match,
                local_record=local_record,
                local_record_at=local_at,
                aeat_shown_at=sources.register_listed.get(key) if evidence is None else aeat_shown_at,
                receipt_confirmed=receipt_confirmed,
                differences=(AeatSyncFiledDifference.STATUS,) if match is AeatSyncFiledMatch.DIFFERING else (),
                remote_reads=_remote_reads(
                    shown=evidence is not None or key in sources.register_listed,
                    receipt_confirmed=receipt_confirmed,
                    declares_source_reads=key in declaring,
                ),
                read_period=key[2],
            )
        )
    return tuple(rows)


def _filed_period_counts(rows: tuple[AeatSyncFiledRowV1, ...]) -> AeatSyncFiledPeriodCountsV1:
    """Count the rows in each match group."""
    groups = Counter(row.match for row in rows)
    return AeatSyncFiledPeriodCountsV1(
        matched=groups[AeatSyncFiledMatch.MATCHED],
        aeat_only=groups[AeatSyncFiledMatch.AEAT_ONLY],
        local_only=groups[AeatSyncFiledMatch.LOCAL_ONLY],
        differing=groups[AeatSyncFiledMatch.DIFFERING],
    )


def _filed_area_status(sources: AeatSyncStatusSources, *, observed_at: UtcInstant) -> AeatSyncAreaStatusV1:
    """Judge filed declarations from the stored register captures and their sync-run record."""
    area = AeatSyncStatusArea.FILED_DECLARATIONS
    source = _filed_source_observation(
        sources.filed_evidence, observed_count=len(_observed_filings(sources.filed_evidence))
    )
    unreadable = sources.unreadable.get(area)
    if unreadable is None and source.availability not in _READABLE_AVAILABILITIES:
        unreadable = source.refusal
    rows = None if source.observed_at is None else _filed_rows(sources, aeat_shown_at=source.observed_at)
    return _area_status(
        area,
        observed_at=observed_at,
        captured_at=source.observed_at,
        refusal=unreadable,
        attempt=sources.filed_attempt,
        filed_rows=rows,
    )


def borrador_page_url() -> str:
    """The official AEAT Renta page where the person gets their draft, from the portal registry.

    Cadrumo never opens it: a frontend hands it to the person's own browser.
    """
    return str(get_portal(Portal.PORTAL_RENTA_WEB_BORRADOR).url)


def read_aeat_sync_status(
    *,
    observed_at: UtcInstant,
    sources: AeatSyncStatusSources,
    filed_declaration_years: tuple[FilingYear, ...],
    iva_wallet_years: tuple[FilingYear, ...],
    borrador_import_years: tuple[FilingYear, ...],
    iva_wallet_target: AeatSyncIvaWalletTargetV1 | None = None,
    identity_checks: tuple[AeatSyncIdentityCheckV1, ...] = (),
    notification_documents: tuple[AeatSyncNotificationDocumentV1, ...] = (),
    selection_scope: AeatSyncSelectionScopeV1,
) -> AeatSyncStatusV1:
    """Judge every sync area from already-loaded stored captures, contacting nothing.

    The workbench projection above reads the same stored census and filed
    captures; this is the cheap per-area view over them plus the notification,
    IVA wallet, expedientes, Borrador 100 and identity-check captures the
    workbench does not carry. The run scope a frontend reads beside the areas
    (the wallet's target declaration, which identity checks can be asked for,
    the notification documents to bring, what a person may choose to bring
    and the years a Renta draft can be imported for) is passed through as
    given. The official Renta page the person downloads that draft from is
    the portal registry's own address.
    Staleness is judged here, once, so every frontend serves the same answer:
    an area is possibly stale once its last successful capture is strictly
    older than its horizon.
    """

    def judge(
        area: AeatSyncStatusArea,
        captured_at: UtcInstant | None,
        unread_notification_count: int | None = None,
    ) -> AeatSyncAreaStatusV1:
        return _area_status(
            area,
            observed_at=observed_at,
            captured_at=captured_at,
            refusal=sources.unreadable.get(area),
            unread_notification_count=unread_notification_count,
        )

    notifications = sources.notifications
    census = sources.census_observation
    expedientes = sources.expedientes
    return AeatSyncStatusV1(
        observed_at=observed_at,
        areas=(
            judge(AeatSyncStatusArea.CENSUS, None if census is None else census.captured_at),
            judge(AeatSyncStatusArea.IDENTITY_CHECKS, sources.identity_checked_at),
            judge(
                AeatSyncStatusArea.NOTIFICATIONS,
                None if notifications is None else notifications.captured_at,
                None if notifications is None else notifications.unread_count,
            ),
            judge(AeatSyncStatusArea.IVA_WALLET, sources.iva_wallet_captured_at),
            _filed_area_status(sources, observed_at=observed_at),
            _area_status(
                AeatSyncStatusArea.EXPEDIENTES,
                observed_at=observed_at,
                captured_at=None if expedientes is None else expedientes.captured_at,
                refusal=sources.unreadable.get(AeatSyncStatusArea.EXPEDIENTES),
                expediente_declaration_count=None if expedientes is None else expedientes.declaration_count,
            ),
            _area_status(
                AeatSyncStatusArea.BORRADOR_100,
                observed_at=observed_at,
                captured_at=sources.borrador_imported_at,
                refusal=sources.unreadable.get(AeatSyncStatusArea.BORRADOR_100),
                refused_snapshots=sources.borrador_refused,
                outdated_stored_snapshots=sources.borrador_outdated,
            ),
        ),
        filed_declaration_years=filed_declaration_years,
        iva_wallet_years=iva_wallet_years,
        borrador_import_years=borrador_import_years,
        borrador_page_url=borrador_page_url(),
        iva_wallet_target=iva_wallet_target,
        identity_checks=identity_checks,
        notification_documents=notification_documents,
        selection_scope=selection_scope,
    )


__all__ = [
    "AeatSyncAreaAttempt",
    "AeatSyncExpedientesCapture",
    "AeatSyncNotificationsCapture",
    "AeatSyncStatusSources",
    "borrador_page_url",
    "read_aeat_sync_status",
    "read_local_aeat_sync_workspace_projection",
]
