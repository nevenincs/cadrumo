"""Repository-owned, non-sensitive fixtures for the production workbench.

This module is deliberately a fixture boundary.  Every builder starts from
already-constructed application projections and hands a real production
screen to :class:`ScreenHostApp` (or to the real root application).  It does
not open a repository, contact AEAT, read a clock, or create a synthetic
screen subclass.  The central visual-surface registry can consume
``WORKBENCH_FIXTURES`` later without importing any fixture-private facts.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, Final, cast

from textual.app import App
from textual.screen import Screen

from ....application.aeat_sync.workspace import (
    AeatSyncAeatObservationState,
    AeatSyncCensusCategory,
    AeatSyncCensusStatus,
    AeatSyncDiscrepancyKind,
    AeatSyncDocumentCustodyState,
    AeatSyncJustificanteState,
    AeatSyncLocalFilingState,
    AeatSyncNotificationCategory,
    AeatSyncNotificationReadState,
    AeatSyncOverviewArea,
    AeatSyncReconciliationState,
    AeatSyncSourceState,
    AeatSyncWorkspaceAvailability,
    AeatSyncWorkspaceCensusRowV1,
    AeatSyncWorkspaceEvidenceComparisonRowV1,
    AeatSyncWorkspaceFactV1,
    AeatSyncWorkspaceFiledDeclarationRowV1,
    AeatSyncWorkspaceNotificationRowV1,
    AeatSyncWorkspaceOverviewRowV1,
    AeatSyncWorkspaceProjectionV1,
    AeatSyncWorkspaceReconciliationRowV1,
    AeatSyncWorkspaceSource,
    AeatSyncWorkspaceSourceObservationV1,
    AeatSyncWorkspaceZone,
    AeatSyncWorkspaceZoneObservationV1,
    aeat_sync_workspace_sources,
    project_aeat_sync_workspace,
)
from ....application.auth.tests.certificate_secret_fakes import InMemoryCertificateSecretBackendFactory
from ....application.ledger.workspace import (
    LedgerWorkspaceArea,
    LedgerWorkspaceAreaStateV1,
    LedgerWorkspaceProjectionV1,
)
from ....application.live.tests.unopened_live_ports import unopened_browser_session_factory, unopened_censal_fetch
from ....application.modelo.declarations_calendar import (
    DeclarationsCalendarProjectionV1,
    DeclarationsCalendarSource,
    DeclarationsCalendarSourceObservationV1,
    project_declarations_calendar,
)
from ....application.modelo.declarations_workspace import project_declarations_workspace
from ....application.modelo.declarations_workspace_contracts import (
    DeclarationsLifecycleKind,
    DeclarationsSanitizedLifecycleFactV1,
    DeclarationsWorkspaceAvailability,
    DeclarationsWorkspaceProjectionV1,
    DeclarationsWorkspaceZone,
    DeclarationsWorkspaceZoneObservationV1,
)
from ....application.operations.frontend_projection import (
    OperationNoPendingInteractionV1,
    OperationPublicProjectionV1,
)
from ....application.operations.frontend_requests import (
    OperationObservationSuccessV1,
    OperationPublicEventPageV1,
)
from ....application.operations.models import OperationId
from ....application.operations.persistence.replay import OperationReplayStatus
from ....application.operations.registry import OperationPublicContractSetV1
from ....application.operator_actions.catalogue import OPERATOR_ACTION_CATALOGUE, lookup_action
from ....application.operator_actions.models import ActionReference
from ....application.overview.calendar_models import (
    OverviewCalendar,
    OverviewCalendarEntry,
    OverviewCalendarFilingEvidence,
    OverviewCalendarRange,
    OverviewPeriodState,
)
from ....application.overview.evidence import CalendarEvidenceProjection
from ....application.overview.home import HomeAvailability, HomeZoneState
from ....application.search.workbench import WorkbenchDestinationAdmissionState
from ....application.tests.operator_scope_fakes import build_inward_operator_scope_ports_for_active_route
from ....application.user_profile.censal_operation import (
    build_censal_operation_definition,
    build_censal_operation_registration,
)
from ....core.casilla_id import validated_casilla_id
from ....core.operations import OperationEffect, OperationLifecycle
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.deadlines.festivos import DeadlineHolidayCoverage
from ....domain.deadlines.models import ObligationStatus
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.filing_record import (
    AeatConfirmationState,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    ModeloRecordCatalogue,
    derive_filing_record_id,
)
from ....domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue
from ....domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, derive_work_unit_id
from ..aeat_sync.census_screen import AeatSyncCensusScreen
from ..aeat_sync.controller import AeatSyncWorkspaceController
from ..aeat_sync.evidence_comparison_screen import AeatSyncEvidenceComparisonScreen
from ..aeat_sync.filed_declarations_screen import AeatSyncFiledDeclarationsScreen
from ..aeat_sync.models import AeatSyncOperationRequestV1
from ..aeat_sync.notifications_screen import AeatSyncNotificationsScreen
from ..aeat_sync.overview_screen import AeatSyncOverviewScreen
from ..aeat_sync.reconciliation_screen import AeatSyncReconciliationScreen
from ..aeat_sync.routes import resolve_aeat_sync_screen
from ..app import CadrumoTuiApp
from ..components.host import ScreenHostApp
from ..declarations.controller import DeclarationsWorkspaceController
from ..declarations.models import DeclarationsDestinationIdV1, DeclarationsWorkspaceWiringV1
from ..declarations.overview import DeclarationsModeloWorkspaceLauncherScreen
from ..declarations.routes import resolve_declarations_screen
from ..home import HomeScreen
from ..ledger.controller import LedgerWorkspaceController
from ..ledger.workspace_injection import LedgerWorkspaceInjection
from ..navigation import (
    TUI_DESTINATION_CATALOGUE,
    TuiDestinationAdmissionV1,
    TuiScreenContextV1,
    build_destination_catalogue,
)
from ..operations.controller_port import OperationControllerPort
from ..operations.modal import OperationModal

_BUCKET: Final[str] = "00000000-0000-4000-8000-000000000001"
_AT: Final[datetime] = datetime(2026, 9, 3, 10, tzinfo=UTC)
_CERTIFICATE_SECRET_BACKEND_FACTORY = InMemoryCertificateSecretBackendFactory()


_OPERATOR_SCOPE_PORTS = build_inward_operator_scope_ports_for_active_route()


class WorkbenchFixtureScenario(StrEnum):
    """Closed fixture states shared by the workbench candidates."""

    READY = "ready"
    EMPTY = "empty"
    STALE = "stale"
    UNAVAILABLE = "unavailable"
    BLOCKED = "blocked"
    REFUSAL = "refusal"
    FAILURE = "failure"


FixtureBuilder = Callable[[PinnedAuthorityOperation], App[Any]]


@dataclass(frozen=True, slots=True)
class WorkbenchFixtureSpec:
    """One production surface, state, interface list, and stable metadata."""

    surface_id: str
    scenario: WorkbenchFixtureScenario
    interfaces: tuple[str, ...]
    build: FixtureBuilder
    metadata: tuple[tuple[str, str], ...] = ()

    @property
    def fixture_id(self) -> str:
        """Return the deterministic identity consumed by the later registry."""
        return f"{self.surface_id}--{self.scenario.value}"


def _host(screen: Screen[Any]) -> App[Any]:
    """Wrap one real screen in the standard single-screen production host."""
    return ScreenHostApp(screen)


def _home(scenario: WorkbenchFixtureScenario) -> App[Any]:
    from .home_fixtures import HomeFixtureScenario, build_home_projection_fixture

    mapping = {
        WorkbenchFixtureScenario.READY: HomeFixtureScenario.READY,
        WorkbenchFixtureScenario.EMPTY: HomeFixtureScenario.EMPTY,
        WorkbenchFixtureScenario.STALE: HomeFixtureScenario.STALE,
        WorkbenchFixtureScenario.UNAVAILABLE: HomeFixtureScenario.UNAVAILABLE,
        WorkbenchFixtureScenario.BLOCKED: HomeFixtureScenario.BLOCKED,
        WorkbenchFixtureScenario.REFUSAL: HomeFixtureScenario.UNAVAILABLE,
        WorkbenchFixtureScenario.FAILURE: HomeFixtureScenario.UNAVAILABLE,
    }
    return _host(HomeScreen(build_home_projection_fixture(mapping[scenario])))


def _source_availability(scenario: WorkbenchFixtureScenario) -> AeatSyncWorkspaceAvailability:
    if scenario is WorkbenchFixtureScenario.STALE:
        return AeatSyncWorkspaceAvailability.STALE
    if scenario is WorkbenchFixtureScenario.UNAVAILABLE:
        return AeatSyncWorkspaceAvailability.UNAVAILABLE
    return AeatSyncWorkspaceAvailability.AVAILABLE


def _aeat_source(
    source: AeatSyncWorkspaceSource,
    availability: AeatSyncWorkspaceAvailability,
    *,
    count: int,
) -> AeatSyncWorkspaceSourceObservationV1:
    observable = availability in {
        AeatSyncWorkspaceAvailability.AVAILABLE,
        AeatSyncWorkspaceAvailability.STALE,
    }
    return AeatSyncWorkspaceSourceObservationV1(
        source=source,
        availability=availability,
        observed_at=_AT if observable else None,
        refusal=None if availability is AeatSyncWorkspaceAvailability.AVAILABLE else "fixture.aeat_sync.refused",
        item_count=count if observable else None,
    )


def _operation_contracts() -> OperationPublicContractSetV1:
    """Build the canonical censo contract with its existing action join.

    Only the public contract is read; the live authorities the definition binds
    are never invoked here. Binding inward ports that refuse to open keeps that
    honest: a fixture that ever reached AEAT or local storage would fail loudly
    rather than quietly acquire a browser session.
    """
    definition = build_censal_operation_definition(
        certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
        browser_session_factory=unopened_browser_session_factory,
        operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        censal_fetch_port=unopened_censal_fetch,
        provider_preflight=lambda _profile_id, _operation: None,
    ).model_copy(update={"action_reference": ActionReference(action_id="operator.profile.edit")})
    contract = build_censal_operation_registration(definition).contract
    return OperationPublicContractSetV1.build((contract,))


def _aeat_projection(scenario: WorkbenchFixtureScenario) -> AeatSyncWorkspaceProjectionV1:
    availability = _source_availability(scenario)
    populated = scenario not in {WorkbenchFixtureScenario.EMPTY, WorkbenchFixtureScenario.UNAVAILABLE}
    notification_read = scenario is not WorkbenchFixtureScenario.REFUSAL
    count = 1 if populated else 0
    observations = tuple(
        AeatSyncWorkspaceZoneObservationV1(
            zone=zone,
            sources=tuple(
                _aeat_source(source, availability, count=count) for source in aeat_sync_workspace_sources(zone)
            ),
        )
        for zone in AeatSyncWorkspaceZone
    )
    if not populated:
        return project_aeat_sync_workspace(
            bucket_id=_BUCKET,
            subject_key="fixture.subject",
            zone_observations=observations,
            action_catalogue=OPERATOR_ACTION_CATALOGUE,
            operation_contracts=_operation_contracts(),
        )

    period = Period.from_year_and_code(2026, "1T")
    action = ActionReference(action_id="operator.profile.edit")
    overview = AeatSyncWorkspaceOverviewRowV1(
        area=AeatSyncOverviewArea.CENSUS,
        local_state=AeatSyncSourceState.PRESENT,
        aeat_state=AeatSyncSourceState.PRESENT,
        local_observed_at=_AT,
        aeat_observed_at=_AT,
        discrepancy_kind=AeatSyncDiscrepancyKind.NONE,
        supported_actions=(action,),
        supported_operations=("user-profile.censo-review",),
    )
    census = AeatSyncWorkspaceCensusRowV1(
        path="Tax address",
        category=AeatSyncCensusCategory.ADDRESS,
        status=AeatSyncCensusStatus.CONFLICT,
        local_value="Calle Mayor 1, 28013 Madrid",
        aeat_value="Calle Mayor 3, 28013 Madrid",
    )
    filed = AeatSyncWorkspaceFiledDeclarationRowV1(
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=period,
        local_filing_state=AeatSyncLocalFilingState.FILED,
        local_filed_at=_AT,
        aeat_observation_state=AeatSyncAeatObservationState.ACCEPTED,
        aeat_observed_at=_AT,
        justificante_state=AeatSyncJustificanteState.VERIFIED,
        justificante_observed_at=_AT,
    )
    notification = AeatSyncWorkspaceNotificationRowV1(
        issued_on=date(2026, 9, 1),
        read_on=date(2026, 9, 2) if notification_read else None,
        read_state=AeatSyncNotificationReadState.READ if notification_read else AeatSyncNotificationReadState.UNREAD,
        category=AeatSyncNotificationCategory.FORMAL,
        document_custody_state=(
            AeatSyncDocumentCustodyState.HELD if notification_read else AeatSyncDocumentCustodyState.NOT_CAPTURED
        ),
        document_custody_observed_at=_AT if notification_read else None,
    )
    comparison = AeatSyncWorkspaceEvidenceComparisonRowV1(
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=period,
        local_state=AeatSyncSourceState.PRESENT,
        aeat_state=AeatSyncSourceState.ABSENT,
        local_observed_at=_AT,
        aeat_observed_at=_AT,
        discrepancy_kind=AeatSyncDiscrepancyKind.LOCAL_ONLY,
    )
    reconciliation = AeatSyncWorkspaceReconciliationRowV1(
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=period,
        local_state=AeatSyncSourceState.PRESENT,
        aeat_state=AeatSyncSourceState.ABSENT,
        local_observed_at=_AT,
        aeat_observed_at=_AT,
        discrepancy_kind=AeatSyncDiscrepancyKind.LOCAL_ONLY,
        reconciliation_state=AeatSyncReconciliationState.KEEP_LOCAL,
    )

    def fact(row: Any) -> AeatSyncWorkspaceFactV1[Any]:
        return AeatSyncWorkspaceFactV1(_BUCKET, "fixture.subject", row)

    return project_aeat_sync_workspace(
        bucket_id=_BUCKET,
        subject_key="fixture.subject",
        zone_observations=observations,
        action_catalogue=OPERATOR_ACTION_CATALOGUE,
        operation_contracts=_operation_contracts(),
        overview=(fact(overview),),
        census=(fact(census),),
        filed_declarations=(fact(filed),),
        notifications=(
            AeatSyncWorkspaceFactV1(
                _BUCKET,
                "fixture.subject",
                notification,
                private_identity="fixture.notification",
            ),
        ),
        evidence_comparison=(fact(comparison),),
        reconciliation=(fact(reconciliation),),
    )


async def _host_operation_handoff(request: AeatSyncOperationRequestV1) -> OperationControllerPort:
    """Stand in for the installed host's operation door; a fixture never runs the operation."""
    del request
    raise AssertionError("workbench fixture must not execute an operation")


def _aeat_app(surface_id: str, scenario: WorkbenchFixtureScenario) -> App[Any]:
    projection = _aeat_projection(scenario)
    controller = AeatSyncWorkspaceController(
        TuiScreenContextV1(destination="workbench.aeat_sync"),
        projection,
        operation_contracts=_operation_contracts(),
        operation_handoff=_host_operation_handoff,
    )
    zone = next(route[2] for route in _AEAT_ROUTES if route[0] == surface_id)
    if scenario is WorkbenchFixtureScenario.UNAVAILABLE:
        screen_type = next(route[1] for route in _AEAT_ROUTES if route[0] == surface_id)
        return _host(screen_type(controller))
    return _host(resolve_aeat_sync_screen(controller, controller.target(zone)))


_AEAT_ROUTES: Final[
    tuple[tuple[str, Callable[[AeatSyncWorkspaceController], Screen[Any]], AeatSyncWorkspaceZone], ...]
] = (
    ("aeat-sync-overview", AeatSyncOverviewScreen, AeatSyncWorkspaceZone.OVERVIEW),
    ("aeat-sync-census", AeatSyncCensusScreen, AeatSyncWorkspaceZone.CENSUS),
    ("aeat-sync-filed-declarations", AeatSyncFiledDeclarationsScreen, AeatSyncWorkspaceZone.FILED_DECLARATIONS),
    ("aeat-sync-notifications", AeatSyncNotificationsScreen, AeatSyncWorkspaceZone.NOTIFICATIONS),
    ("aeat-sync-evidence-comparison", AeatSyncEvidenceComparisonScreen, AeatSyncWorkspaceZone.EVIDENCE_COMPARISON),
    ("aeat-sync-reconciliation", AeatSyncReconciliationScreen, AeatSyncWorkspaceZone.RECONCILIATION),
)


def _declaration_observations(
    scenario: WorkbenchFixtureScenario,
) -> tuple[DeclarationsWorkspaceZoneObservationV1, ...]:
    availability = (
        DeclarationsWorkspaceAvailability.STALE
        if scenario is WorkbenchFixtureScenario.STALE
        else DeclarationsWorkspaceAvailability.UNAVAILABLE
        if scenario is WorkbenchFixtureScenario.UNAVAILABLE
        else DeclarationsWorkspaceAvailability.AVAILABLE
    )
    return tuple(
        DeclarationsWorkspaceZoneObservationV1(
            zone=zone,
            availability=availability,
            observed_at=_AT
            if availability
            in {
                DeclarationsWorkspaceAvailability.AVAILABLE,
                DeclarationsWorkspaceAvailability.STALE,
            }
            else None,
            reason_code=(
                None if availability is DeclarationsWorkspaceAvailability.AVAILABLE else "fixture.declarations.refused"
            ),
        )
        for zone in DeclarationsWorkspaceZone
    )


def _declaration_catalogues(
    scenario: WorkbenchFixtureScenario,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[
    WorkUnitCatalogue,
    CalculationRevisionCatalogue,
    ModeloRecordCatalogue,
    tuple[DeclarationsSanitizedLifecycleFactV1, ...],
]:
    if scenario in {WorkbenchFixtureScenario.EMPTY, WorkbenchFixtureScenario.UNAVAILABLE}:
        return WorkUnitCatalogue(), CalculationRevisionCatalogue(), ModeloRecordCatalogue(), ()
    period = Period.from_year_and_code(2026, "1T")
    casilla = validated_casilla_id("01")
    registry_snapshot_ref = operation.snapshot("130", filing_year=2026, period="1T").snapshot_ref
    work_unit_id = derive_work_unit_id(
        bucket_id=_BUCKET,
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=period,
        revision_id=registry_snapshot_ref.revision_id,
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={casilla: "1.00"},
        binding_overrides={},
        casilla_values={},
        filing_instance_evidence=None,
        source_provenance=(),
        m303_regimen_simplificado_annual_summary_handoff=None,
    )
    filing_id = derive_filing_record_id(
        work_unit_id=work_unit_id,
        calculation_revision_id=revision_id,
        filed_by="fixture",
    )
    unit = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=_BUCKET,
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=period,
        revision_id=registry_snapshot_ref.revision_id,
        name="Fixture declaration",
        created_at=_AT,
        updated_at=_AT,
        current_calculation_revision_id=revision_id,
        filed_calculation_revision_id=revision_id,
        current_filing_record_id=filing_id,
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=registry_snapshot_ref,
        state=CalculationRevisionState.PRESENTADO,
        input_values_by_casilla_id={casilla: "1.00"},
        casilla_values={},
        created_at=_AT,
        updated_at=_AT,
        verified_at=_AT,
        verified_by="fixture",
        filed_at=_AT,
        filed_by="fixture",
        filing_instance_evidence=None,
        source_provenance=(),
    )
    filing = ModeloRecord(
        filing_record_id=filing_id,
        work_unit_id=work_unit_id,
        calculation_revision_id=revision_id,
        bucket_id=_BUCKET,
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=period,
        filed_at=_AT,
        filed_by="fixture",
        origin=FilingOrigin.LOCAL,
        confirmation=AeatConfirmationState.PENDIENTE,
        declaration_kind=FilingDeclarationKind.ORIGINAL,
    )
    lifecycle = DeclarationsSanitizedLifecycleFactV1(
        fact_id="fixture.filed",
        work_unit_id=work_unit_id,
        occurred_at=_AT,
        kind=DeclarationsLifecycleKind.FILED,
    )
    return (
        build_work_unit_catalogue((unit,)),
        CalculationRevisionCatalogue(revisions={revision_id: revision}),
        ModeloRecordCatalogue(records={filing_id: filing}),
        (lifecycle,),
    )


def _declarations_projection(scenario: WorkbenchFixtureScenario) -> DeclarationsWorkspaceProjectionV1:
    with bundled_indexed_authority().operation() as operation:
        work, revisions, filings, lifecycle = _declaration_catalogues(scenario, operation=operation)
        return project_declarations_workspace(
            operation=operation,
            bucket_id=_BUCKET,
            work_units=work,
            calculation_revisions=revisions,
            filing_records=filings,
            lifecycle_facts=lifecycle,
            zone_observations=_declaration_observations(scenario),
        )


def _calendar_projection(scenario: WorkbenchFixtureScenario) -> DeclarationsCalendarProjectionV1:
    unavailable = scenario is WorkbenchFixtureScenario.UNAVAILABLE
    stale = scenario is WorkbenchFixtureScenario.STALE
    availability = (
        HomeAvailability.STALE if stale else HomeAvailability.UNAVAILABLE if unavailable else HomeAvailability.AVAILABLE
    )
    state = HomeZoneState(
        availability=availability,
        observed_at=_AT if availability in {HomeAvailability.AVAILABLE, HomeAvailability.STALE} else None,
        reason_code=None if availability is HomeAvailability.AVAILABLE else "fixture.calendar.refused",
    )
    period = Period.from_year_and_code(2026, "1T")
    entries: tuple[OverviewCalendarEntry, ...] = ()
    if scenario not in {WorkbenchFixtureScenario.EMPTY, WorkbenchFixtureScenario.UNAVAILABLE}:
        entries = (
            OverviewCalendarEntry(
                modelo="130",
                filing_year=2026,
                period=period,
                opens_on=date(2026, 1, 1),
                closes_on=date(2026, 4, 30),
                adjusted_closes_on=date(2026, 4, 30),
                shift_reason="fixture",
                holiday_coverage=DeadlineHolidayCoverage.NATIONAL_ONLY,
                evaluated_on=date(2026, 2, 1),
                status=ObligationStatus.UPCOMING,
                user_state=OverviewPeriodState.DUE,
                filing_evidence=OverviewCalendarFilingEvidence(modelo="130", filing_year=2026, period=period),
            ),
        )
    calendar = OverviewCalendar(
        range=OverviewCalendarRange(from_date=date(2026, 1, 1), to_date=date(2026, 12, 31)),
        evaluated_on=date(2026, 2, 1),
        entries=entries,
        generated_at=_AT,
    )
    evidence = CalendarEvidenceProjection(local_state=state, aeat_state=state, evidence=())
    return project_declarations_calendar(
        calendar=calendar,
        evidence=evidence,
        as_of=date(2026, 2, 1),
        schedule_observation=DeclarationsCalendarSourceObservationV1(
            source=DeclarationsCalendarSource.SCHEDULE,
            availability=availability,
            observed_at=_AT if availability in {HomeAvailability.AVAILABLE, HomeAvailability.STALE} else None,
            reason_code=None if availability is HomeAvailability.AVAILABLE else "fixture.calendar.refused",
        ),
    )


def _declaration_controller(scenario: WorkbenchFixtureScenario) -> DeclarationsWorkspaceController:
    projection = _declarations_projection(scenario)

    def action(action_id: str) -> ActionReference:
        return ActionReference(action_id=lookup_action(action_id).action_id)

    return DeclarationsWorkspaceController(
        TuiScreenContextV1(destination="workbench.declarations"),
        projection,
        DeclarationsWorkspaceWiringV1(
            work_action=action("operator.modelo.work.list"),
            revisions_action=action("operator.modelo.work.revisions"),
            filing_action=action("operator.modelo.filing_record.list"),
            calendar_projection=_calendar_projection(scenario),
        ),
    )


def _declaration_app(surface_id: str, scenario: WorkbenchFixtureScenario) -> App[Any]:
    controller = _declaration_controller(scenario)
    if surface_id == "declarations-calendar":
        target = controller.target("declarations.calendar")
        return _host(resolve_declarations_screen(controller, target))
    if surface_id == "declarations-modelo-launcher":
        return _host(DeclarationsModeloWorkspaceLauncherScreen(controller))
    if surface_id == "declarations-unavailable":
        return _host(resolve_declarations_screen(controller, controller.target("declarations.revisions")))
    destination = cast(
        DeclarationsDestinationIdV1,
        {
            "declarations-overview": "declarations.overview",
            "declarations-revisions": "declarations.revisions",
            "declarations-filing-history": "declarations.filing_history",
        }[surface_id],
    )
    return _host(resolve_declarations_screen(controller, controller.target(destination)))


@dataclass(frozen=True, slots=True)
class _FixtureOperationController:
    """A static operation view for layout checks of the current modal."""

    result: OperationObservationSuccessV1
    actor_ref: str = "fixture:operator"

    @property
    def operation_id(self) -> OperationId:
        return self.result.projection.operation_id

    async def observe(self, _after_cursor: int, *, page_limit: int = 256) -> OperationObservationSuccessV1:
        del page_limit
        return self.result


def _operation_modal_app() -> App[Any]:
    contracts = _operation_contracts()
    contract = contracts.definitions[0]
    operation_id = cast(OperationId, "a" * 64)
    projection = OperationPublicProjectionV1(
        operation_id=operation_id,
        definition_id=contract.definition_id,
        subject_ref="fixture.subject",
        revision=0,
        anchor_cursor=0,
        definition_contract=contract,
        contract_set_digest=contracts.contract_set_digest,
        lifecycle=OperationLifecycle.RUNNING,
        terminal_condition=None,
        effect=OperationEffect.NONE,
        phase_code=None,
        started_at=_AT,
        updated_at=_AT,
        progress=None,
        close_policy=contract.close_policy,
        cancellation=contract.cancellation,
        cancellable_now=False,
        cancellation_requested=False,
        cancellation_acknowledged=False,
        execution_deadline_at=None,
        cleanup_deadline_at=None,
        pending_interaction=OperationNoPendingInteractionV1(),
        result_ref=None,
        refusal_ref=None,
        # A RUNNING projection carries no settlement facts at all: the model
        # refuses a failure code outside a FAILED terminal condition, and the
        # field has no default because absence is a statement the caller makes
        # rather than one the model assumes.
        failure_error_code=None,
        diagnostic_ref=None,
    )
    page = OperationPublicEventPageV1(
        operation_id=operation_id,
        anchor_cursor=0,
        requested_cursor=0,
        status=OperationReplayStatus.CAUGHT_UP,
        events=(),
        next_cursor=0,
        restart_cursor=None,
    )
    observation = OperationObservationSuccessV1(projection=projection, event_page=page)
    controller = cast(OperationControllerPort, _FixtureOperationController(observation))
    return _host(OperationModal(controller))


def _root_admissions() -> dict[str, TuiDestinationAdmissionV1]:
    """Admit Home and refuse every other destination the shell declares.

    Derived from the closed catalogue rather than restated, so a destination
    added to the shell is admitted here by construction. Restating the list
    left the fixture short of `workbench.withholding` when that route landed,
    and the root fixture stopped building at all.
    """
    return {
        descriptor.destination: TuiDestinationAdmissionV1(
            destination=descriptor.destination,
            state=WorkbenchDestinationAdmissionState.AVAILABLE,
        )
        if descriptor.destination == "workbench.home"
        else TuiDestinationAdmissionV1(
            destination=descriptor.destination,
            state=WorkbenchDestinationAdmissionState.NEVER_CAPTURED,
            reason_code="fixture.root.unavailable",
        )
        for descriptor in TUI_DESTINATION_CATALOGUE
    }


def _root_app(scenario: WorkbenchFixtureScenario) -> App[Any]:
    home_projection = _home_projection(scenario)

    def home_factory(_context: TuiScreenContextV1) -> Screen[None]:
        return HomeScreen(home_projection)

    catalogue = build_destination_catalogue(admissions=_root_admissions(), factories={"workbench.home": home_factory})
    return CadrumoTuiApp(
        destination_catalogue=catalogue,
        refresh_home=lambda: home_projection,
    )


def _home_projection(scenario: WorkbenchFixtureScenario) -> Any:
    from .home_fixtures import HomeFixtureScenario, build_home_projection_fixture

    mapping = {
        WorkbenchFixtureScenario.READY: HomeFixtureScenario.READY,
        WorkbenchFixtureScenario.EMPTY: HomeFixtureScenario.EMPTY,
        WorkbenchFixtureScenario.STALE: HomeFixtureScenario.STALE,
        WorkbenchFixtureScenario.UNAVAILABLE: HomeFixtureScenario.UNAVAILABLE,
        WorkbenchFixtureScenario.BLOCKED: HomeFixtureScenario.BLOCKED,
        WorkbenchFixtureScenario.REFUSAL: HomeFixtureScenario.UNAVAILABLE,
        WorkbenchFixtureScenario.FAILURE: HomeFixtureScenario.UNAVAILABLE,
    }
    return build_home_projection_fixture(mapping[scenario])


def _spec(
    surface_id: str,
    scenario: WorkbenchFixtureScenario,
    interfaces: tuple[str, ...],
    build: FixtureBuilder,
) -> WorkbenchFixtureSpec:
    return WorkbenchFixtureSpec(
        surface_id=surface_id,
        scenario=scenario,
        interfaces=interfaces,
        build=build,
        metadata=(
            ("source", "application projection"),
            ("composition", "production screen"),
        ),
    )


_HOME_INTERFACE = ("cadrumo.entrypoints.tui.home.HomeScreen",)
_ROOT_INTERFACE = ("cadrumo.entrypoints.tui.app.CadrumoTuiApp",)
_DECLARATION_INTERFACES = {
    "declarations-overview": ("cadrumo.entrypoints.tui.declarations.overview.DeclarationsOverviewScreen",),
    "declarations-calendar": ("cadrumo.entrypoints.tui.declarations.calendar.DeclarationsCalendarScreen",),
    "declarations-revisions": ("cadrumo.entrypoints.tui.declarations.revisions.DeclarationsRevisionsScreen",),
    "declarations-filing-history": (
        "cadrumo.entrypoints.tui.declarations.filing_history.DeclarationsFilingHistoryScreen",
    ),
    "declarations-modelo-launcher": (
        "cadrumo.entrypoints.tui.declarations.overview.DeclarationsModeloWorkspaceLauncherScreen",
    ),
}
_AEAT_INTERFACE_BY_SURFACE = {
    surface: (screen.__module__ + "." + screen.__name__,) for surface, screen, _zone in _AEAT_ROUTES
}


_LEDGER_TX_A: Final[str] = "a" * 64
_LEDGER_TX_B: Final[str] = "b" * 64

_LEDGER_AREA_COUNTS: Final[dict[str, int]] = {
    "overview": 3,
    "entries": 2,
    "review": 2,
    "import": 0,
    "classification": 2,
    "evidence": 0,
    "reconciliation": 0,
}
"""Item counts per area for the populated reading, keyed by area value."""


def _ledger_area_state(
    area: LedgerWorkspaceArea,
    scenario: WorkbenchFixtureScenario,
) -> LedgerWorkspaceAreaStateV1:
    """Describe one Ledger area under the shared scenario vocabulary."""
    from ....application.ledger.workspace import (
        LedgerWorkspaceAvailability,
        LedgerWorkspaceSource,
        LedgerWorkspaceStatus,
    )

    populated = scenario in {WorkbenchFixtureScenario.READY, WorkbenchFixtureScenario.STALE}
    availability = {
        WorkbenchFixtureScenario.READY: LedgerWorkspaceAvailability.AVAILABLE,
        WorkbenchFixtureScenario.EMPTY: LedgerWorkspaceAvailability.AVAILABLE,
        WorkbenchFixtureScenario.STALE: LedgerWorkspaceAvailability.STALE,
        WorkbenchFixtureScenario.UNAVAILABLE: LedgerWorkspaceAvailability.UNAVAILABLE,
    }[scenario]
    reason = {
        WorkbenchFixtureScenario.STALE: "ledger.snapshot_stale",
        WorkbenchFixtureScenario.UNAVAILABLE: "ledger.source_unavailable",
    }.get(scenario)
    deferred = area.value in {"import", "evidence", "reconciliation"}
    return LedgerWorkspaceAreaStateV1(
        area=area,
        sources=(LedgerWorkspaceSource.LOCAL_LEDGER,),
        availability=availability,
        reason_code=reason,
        status=(
            LedgerWorkspaceStatus.UNMEASURED if deferred or not populated else LedgerWorkspaceStatus.NEEDS_ATTENTION
        ),
        item_count=_LEDGER_AREA_COUNTS[area.value] if populated else 0,
    )


def _ledger_projection(scenario: WorkbenchFixtureScenario) -> LedgerWorkspaceProjectionV1:
    """Build one immutable, non-sensitive Ledger workspace reading.

    The refs carry synthetic transaction identities and no monetary value,
    counterparty, or evidence payload: a review surface must be legible
    without ever holding a real operator's ledger.
    """
    from ....application.ledger.workspace import LedgerWorkspaceEntryRefV1

    populated = scenario in {WorkbenchFixtureScenario.READY, WorkbenchFixtureScenario.STALE}
    entries = (
        (
            LedgerWorkspaceEntryRefV1(
                transaction_id=_LEDGER_TX_A,
                review_status="pending",
                date="2026-03-14",
                amount="1250.00",
                currency="EUR",
                direction="outgoing",
                counterparty="Suministros Delta SL",
                description="Material de oficina y consumibles",
                business_classification="business",
            ),
            LedgerWorkspaceEntryRefV1(
                transaction_id=_LEDGER_TX_B,
                review_status="reviewed",
                date="2026-03-02",
                amount="480.50",
                currency="EUR",
                direction="incoming",
                counterparty="Cliente Omega SA",
                description="Servicios de consultoría marzo",
                business_classification="business",
            ),
        )
        if populated
        else ()
    )
    return LedgerWorkspaceProjectionV1(
        bucket_id=_BUCKET,
        areas=tuple(_ledger_area_state(area, scenario) for area in LedgerWorkspaceArea),
        entries=entries,
        review_transaction_ids=tuple(entry.transaction_id for entry in entries),
        invoice_reconciliations=(),
        link_inconsistencies=(),
        affected_declarations=(),
    )


def _ledger_controller(
    scenario: WorkbenchFixtureScenario, *, operation: PinnedAuthorityOperation
) -> LedgerWorkspaceController:
    from ....application.operator_actions.catalogue import lookup_action
    from ....application.operator_actions.models import ActionReference
    from ..ledger.controller import LedgerWorkspaceController
    from ..ledger.own_accounts import LedgerOwnAccountDoorV1
    from ..ledger.tests.own_account_fixtures import MemoryOwnAccountDoor
    from ..ledger.tests.review_door_fixtures import MemoryEvidenceReviewListDoor, synthetic_draft
    from ..ledger.tests.workspace_fixtures import ledger_review_door

    projection = _ledger_projection(scenario)
    drafts = (synthetic_draft(1),) if projection.entries else ()
    controller = LedgerWorkspaceController(
        TuiScreenContextV1(destination="workbench.ledger"),
        projection,
        LedgerWorkspaceInjection(
            review_action=ActionReference(action_id=lookup_action("operator.ledger.review").action_id),
            review_door=ledger_review_door(projection),
            classify_action=ActionReference(action_id=lookup_action("operator.ledger.classify").action_id),
            evidence_action=ActionReference(action_id=lookup_action("operator.ledger.evidence.review.list").action_id),
            evidence_items=(),
            evidence_review_door=MemoryEvidenceReviewListDoor(drafts),
            link_action=ActionReference(action_id=lookup_action("operator.ledger.link").action_id),
            own_account_door=cast(LedgerOwnAccountDoorV1, MemoryOwnAccountDoor(authority=operation)),
        ),
    )
    # The scenarios that used to be handed an injected classification target now
    # start already focused on that entry, which is the state an operator
    # reaches by selecting a row rather than one the launcher can supply.
    if scenario in {WorkbenchFixtureScenario.READY, WorkbenchFixtureScenario.STALE}:
        return controller.with_transaction_focus(_LEDGER_TX_A)
    return controller


def _ledger_scenarios(surface_id: str) -> tuple[WorkbenchFixtureScenario, ...]:
    """Which states this Ledger surface has a coherent reading in.

    Classification is entered from a selected row and the controller refuses a
    target the visible projection does not carry, so an empty ledger has no
    honest classification reading at all. Inventing one would mean fabricating
    a selection over rows that do not exist, which is exactly the stand-in a
    review fixture must not be.
    """
    if surface_id == "ledger-classification":
        return (WorkbenchFixtureScenario.READY, WorkbenchFixtureScenario.STALE)
    return (
        WorkbenchFixtureScenario.READY,
        WorkbenchFixtureScenario.EMPTY,
        WorkbenchFixtureScenario.STALE,
        WorkbenchFixtureScenario.UNAVAILABLE,
    )


def _ledger_app(
    surface_id: str, scenario: WorkbenchFixtureScenario, *, operation: PinnedAuthorityOperation
) -> App[Any]:
    """Open one Ledger area the way its own route resolves it.

    An UNAVAILABLE area resolves to the refusal screen rather than the area
    body, which is the product's real behaviour; the area screens are still
    reachable in that state by constructing them directly, so a reviewer can
    see both what the refusal says and what the body would have shown.
    """
    from ..ledger.routes import resolve_ledger_screen

    controller = _ledger_controller(scenario, operation=operation)
    if surface_id == "ledger-unavailable":
        refused = _ledger_controller(WorkbenchFixtureScenario.UNAVAILABLE, operation=operation)
        area = _LEDGER_ROUTES[0][2]
        return _host(resolve_ledger_screen(refused, refused.route_target(area)))
    screen_type = next(route[1] for route in _LEDGER_ROUTES if route[0] == surface_id)
    if scenario is WorkbenchFixtureScenario.UNAVAILABLE:
        return _host(screen_type(controller))
    area = next(route[2] for route in _LEDGER_ROUTES if route[0] == surface_id)
    return _host(resolve_ledger_screen(controller, controller.route_target(area)))


def _ledger_routes() -> tuple[tuple[str, Any, LedgerWorkspaceArea], ...]:
    from ..ledger.classification import LedgerClassificationScreen
    from ..ledger.entries import LedgerEntriesScreen
    from ..ledger.evidence import LedgerEvidenceScreen
    from ..ledger.import_flow import LedgerImportScreen
    from ..ledger.overview import LedgerOverviewScreen
    from ..ledger.reconciliation import LedgerReconciliationScreen
    from ..ledger.review import LedgerReviewScreen

    return (
        ("ledger-overview", LedgerOverviewScreen, LedgerWorkspaceArea.OVERVIEW),
        ("ledger-entries", LedgerEntriesScreen, LedgerWorkspaceArea.ENTRIES),
        ("ledger-review", LedgerReviewScreen, LedgerWorkspaceArea.REVIEW),
        ("ledger-import", LedgerImportScreen, LedgerWorkspaceArea.IMPORT),
        ("ledger-classification", LedgerClassificationScreen, LedgerWorkspaceArea.CLASSIFICATION),
        ("ledger-evidence", LedgerEvidenceScreen, LedgerWorkspaceArea.EVIDENCE),
        ("ledger-reconciliation", LedgerReconciliationScreen, LedgerWorkspaceArea.RECONCILIATION),
    )


_LEDGER_ROUTES: Final[tuple[tuple[str, Any, LedgerWorkspaceArea], ...]] = _ledger_routes()

_LEDGER_INTERFACE_BY_SURFACE: Final[dict[str, tuple[str, ...]]] = {
    "ledger-overview": ("cadrumo.entrypoints.tui.ledger.overview.LedgerOverviewScreen",),
    "ledger-entries": ("cadrumo.entrypoints.tui.ledger.entries.LedgerEntriesScreen",),
    "ledger-review": ("cadrumo.entrypoints.tui.ledger.review.LedgerReviewScreen",),
    "ledger-import": ("cadrumo.entrypoints.tui.ledger.import_flow.LedgerImportScreen",),
    "ledger-classification": ("cadrumo.entrypoints.tui.ledger.classification.LedgerClassificationScreen",),
    "ledger-evidence": ("cadrumo.entrypoints.tui.ledger.evidence.LedgerEvidenceScreen",),
    "ledger-reconciliation": ("cadrumo.entrypoints.tui.ledger.reconciliation.LedgerReconciliationScreen",),
    "ledger-unavailable": ("cadrumo.entrypoints.tui.ledger.routes.LedgerUnavailableScreen",),
}


def _build_specs() -> tuple[WorkbenchFixtureSpec, ...]:
    specs: list[WorkbenchFixtureSpec] = []
    for scenario in (
        WorkbenchFixtureScenario.READY,
        WorkbenchFixtureScenario.EMPTY,
        WorkbenchFixtureScenario.STALE,
        WorkbenchFixtureScenario.UNAVAILABLE,
        WorkbenchFixtureScenario.BLOCKED,
    ):
        specs.append(_spec("home", scenario, _HOME_INTERFACE, lambda _operation, scenario=scenario: _home(scenario)))
    specs.extend(
        _spec("workbench-root", scenario, _ROOT_INTERFACE, lambda _operation, scenario=scenario: _root_app(scenario))
        for scenario in (
            WorkbenchFixtureScenario.READY,
            WorkbenchFixtureScenario.EMPTY,
            WorkbenchFixtureScenario.UNAVAILABLE,
        )
    )
    for surface_id, interfaces in _DECLARATION_INTERFACES.items():
        scenarios = (
            (WorkbenchFixtureScenario.REFUSAL,)
            if surface_id == "declarations-modelo-launcher"
            else (
                WorkbenchFixtureScenario.READY,
                WorkbenchFixtureScenario.EMPTY,
                WorkbenchFixtureScenario.STALE,
                WorkbenchFixtureScenario.UNAVAILABLE,
            )
        )
        specs.extend(
            _spec(
                surface_id,
                scenario,
                interfaces,
                lambda _operation, surface_id=surface_id, scenario=scenario: _declaration_app(surface_id, scenario),
            )
            for scenario in scenarios
        )
    specs.append(
        _spec(
            "declarations-unavailable",
            WorkbenchFixtureScenario.UNAVAILABLE,
            ("cadrumo.entrypoints.tui.declarations.routes.DeclarationsUnavailableScreen",),
            lambda _operation: _declaration_app("declarations-unavailable", WorkbenchFixtureScenario.UNAVAILABLE),
        )
    )
    for surface_id, interfaces in _AEAT_INTERFACE_BY_SURFACE.items():
        scenarios = (
            WorkbenchFixtureScenario.READY,
            WorkbenchFixtureScenario.EMPTY,
            WorkbenchFixtureScenario.STALE,
            WorkbenchFixtureScenario.UNAVAILABLE,
        )
        if surface_id == "aeat-sync-overview":
            scenarios += (WorkbenchFixtureScenario.BLOCKED, WorkbenchFixtureScenario.FAILURE)
        if surface_id == "aeat-sync-notifications":
            scenarios += (WorkbenchFixtureScenario.REFUSAL,)
        specs.extend(
            _spec(
                surface_id,
                scenario,
                interfaces,
                lambda _operation, surface_id=surface_id, scenario=scenario: _aeat_app(surface_id, scenario),
            )
            for scenario in scenarios
        )
    specs.append(
        _spec(
            "operation-modal",
            WorkbenchFixtureScenario.READY,
            ("cadrumo.entrypoints.tui.operations.modal.OperationModal",),
            lambda _operation: _operation_modal_app(),
        )
    )
    specs.extend(
        _spec(
            surface_id,
            scenario,
            _LEDGER_INTERFACE_BY_SURFACE[surface_id],
            lambda operation, surface_id=surface_id, scenario=scenario: _ledger_app(
                surface_id, scenario, operation=operation
            ),
        )
        for surface_id, _screen, _area in _LEDGER_ROUTES
        for scenario in _ledger_scenarios(surface_id)
    )
    specs.append(
        _spec(
            "ledger-unavailable",
            WorkbenchFixtureScenario.UNAVAILABLE,
            _LEDGER_INTERFACE_BY_SURFACE["ledger-unavailable"],
            lambda operation: _ledger_app(
                "ledger-unavailable", WorkbenchFixtureScenario.UNAVAILABLE, operation=operation
            ),
        )
    )
    return tuple(sorted(specs, key=lambda spec: spec.fixture_id))


WORKBENCH_FIXTURES: Final[tuple[WorkbenchFixtureSpec, ...]] = _build_specs()


def resolve_workbench_fixture(fixture_id: str) -> WorkbenchFixtureSpec:
    """Resolve one exact fixture identity or fail with the accepted set."""
    matches = tuple(spec for spec in WORKBENCH_FIXTURES if spec.fixture_id == fixture_id)
    if len(matches) != 1:
        accepted = ", ".join(spec.fixture_id for spec in WORKBENCH_FIXTURES)
        raise KeyError(f"unknown workbench fixture {fixture_id!r}; accepted: {accepted}")
    return matches[0]


__all__ = [
    "WORKBENCH_FIXTURES",
    "WorkbenchFixtureScenario",
    "WorkbenchFixtureSpec",
    "resolve_workbench_fixture",
]
