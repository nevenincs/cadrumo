"""The registered `live.sync.status` read: what it loads, what it refuses, what it hides."""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError

from ....core.auth_provider import AuthProviderKind
from ....core.errors.hierarchy import CadrumoError, InternalInvariantError
from ....core.identity_check_verdict import IdentityCheckVerdict
from ....core.operations import OperationEffect
from ....core.period import Period, StandardPeriodCode
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.authority_store import SQLiteAuthorityReader, unretained_authority_loads
from ....domain.calculations.registry.bindings_previous_filing import previous_filing_observation_requirements
from ....domain.calculations.registry.capture_scope import borrador_import_profile
from ....domain.calculations.registry.errors import RegistrySnapshotError, RegistryValidationError
from ....domain.calculations.registry.form_codes import form_for_role
from ....domain.calculations.registry.snapshot_globals import SupportedFilingYearsCatalogue
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.deadlines.models import TaxpayerProfile
from ....domain.deadlines.profiles import taxpayer_profile_from_mapping
from ....domain.modelos.filing_record import ModeloRecord
from ....domain.modelos.work_unit import WorkUnit
from ...live.borrador_100 import Borrador100Snapshot, Borrador100SnapshotReading, Borrador100SnapshotService
from ...live.expedientes import PersistedExpedientesSnapshot
from ...live.expedientes_ports import ExpedientesDeclaration
from ...live.filed_capture_queries import filed_capture_modelos, plan_filed_capture_queries
from ...live.filed_register_ledger import FiledRegisterStoredAnswer
from ...live.filed_register_sweep import FiledRegisterAnswerKind, filed_register_answer
from ...live.notification_ports import NotificationType, RemoteNotification
from ...live.notifications import PersistedNotificationsSnapshot
from ...live.verify import VerifyObservation, VerifySurface
from ...operations.access_facts import operation_access_facts
from ...overview.evidence import AeatCalendarEvidenceSources, CalendarEvidenceReadOutcome
from ...overview.home import HomeAvailability, HomeZoneState
from ...overview.tests.calendar_test_support import BUCKET_ID, modelo_record
from ...persistence_errors import PersistenceDegradationError
from ...user_profile.access_errors import ProfileAccessRefusedError
from ...user_profile.censal_observation import CensalObservation
from ...user_profile.censal_readback import CENSAL_CAPTURE_HISTORY
from ...workbench_generation_calendar import unbound_calendar_aeat_evidence
from ..status_operation import (
    LIVE_SYNC_STATUS_DEFINITION_ID,
    AeatSyncStatusPorts,
    build_aeat_sync_status_definition,
    build_aeat_sync_status_registration,
    load_aeat_sync_status,
)
from ..workspace import (
    AeatSyncAreaState,
    AeatSyncFiledMatch,
    AeatSyncFiledRemoteRead,
    AeatSyncIdentityCheck,
    AeatSyncIdentityCheckUnavailability,
    AeatSyncSelectionScopeV1,
    AeatSyncStatusArea,
)
from ..workspace_reader import AeatSyncAreaAttempt, AeatSyncStatusSources, read_aeat_sync_status

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_BUCKET = "5aa00000-0000-4000-8000-0000000000aa"
_OTHER_BUCKET = "6bb00000-0000-4000-8000-0000000000bb"
_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 10, 29, 12, 0, tzinfo=UTC)
_NIF = "B00015016"


def _taxpayer(*, operation: PinnedAuthorityOperation, **facts: str) -> TaxpayerProfile:
    """The profile as the deadline engine reads it; with no IVA facts it files no Modelo 303."""
    return taxpayer_profile_from_mapping({"identity.tax_id": _NIF, **facts}, tax_id_default=_NIF, authority=operation)


def _notification(
    *,
    leida: bool | None,
    certificado_id: str = "2699101808461",
    tipo: NotificationType = NotificationType.NOTIFICACION,
) -> RemoteNotification:
    return RemoteNotification(
        certificado_id=certificado_id,
        tipo=tipo,
        concepto="Synthetic notification",
        titular_nif=_NIF,
        titular_nombre="Synthetic taxpayer",
        destinatario_nif=_NIF,
        destinatario_nombre="Synthetic taxpayer",
        fecha_emision=date(_YEAR, 10, 1),
        leida=leida,
        source_url="https://sede.example/notification/1",
    )


def _snapshot(
    rows: tuple[RemoteNotification, ...], *, captured_at: datetime, bucket_id: str = _BUCKET
) -> PersistedNotificationsSnapshot:
    return PersistedNotificationsSnapshot(
        snapshot_id="a" * 64,
        bucket_id=bucket_id,
        captured_at=captured_at,
        persisted_at=captured_at,
        source_url="https://sede.example/notifications",
        rows=rows,
    )


def _verification(
    *,
    checked_at: datetime,
    bucket_id: str = _BUCKET,
    verdict: IdentityCheckVerdict = IdentityCheckVerdict.VALID,
) -> VerifyObservation:
    return VerifyObservation(
        observation_id=f"{int(checked_at.timestamp()):064x}",
        bucket_id=bucket_id,
        surface=VerifySurface.NIF_IVA,
        nif=_NIF,
        verdict=verdict,
        expected=None,
        matched_expectation=None,
        checked_at=checked_at,
        raw_evidence_locator="synthetic-private-evidence-locator",
        persisted_at=checked_at,
    )


class _BorradorRepository:
    """In-memory borrador snapshot store, so the lifecycle runs without secure storage."""

    def __init__(self) -> None:
        self.bucket_id = _BUCKET
        self._snapshots: dict[str, Borrador100Snapshot] = {}
        self.outdated = 0

    def exists(self, snapshot_id: str) -> bool:
        return snapshot_id in self._snapshots

    def load(self, snapshot_id: str) -> Borrador100Snapshot:
        return self._snapshots[snapshot_id]

    def resolve(self, snapshot_id: str) -> Borrador100Snapshot:
        return self._snapshots[snapshot_id]

    def list_snapshots(self) -> tuple[Borrador100Snapshot, ...]:
        return tuple(sorted(self._snapshots.values(), key=lambda item: (item.captured_at, item.snapshot_id)))

    def list_snapshots_with_outdated_count(self) -> tuple[tuple[Borrador100Snapshot, ...], int]:
        return self.list_snapshots(), self.outdated

    def save(self, snapshot: Borrador100Snapshot) -> None:
        self._snapshots[snapshot.snapshot_id] = snapshot


def _borrador(operation: PinnedAuthorityOperation, *captured: datetime) -> Borrador100SnapshotReading:
    service = Borrador100SnapshotService(bucket_id=_BUCKET, repository=_BorradorRepository())
    period = Period.from_year_and_code(_YEAR, "0A")
    for index, captured_at in enumerate(captured):
        service.capture(
            filing_year=period.filing_year,
            period=period,
            captured_at=captured_at,
            source_url=f"file-import:sha256:{index:064x}",
            binding_values={"renta-retencion-soportada-trabajo": Decimal(index)},
            operation=operation,
        )
    return service.read_snapshots(operation=operation)


def _register_answer(modelo: str, ejercicio: int, *listed: tuple[str, str]) -> FiledRegisterStoredAnswer:
    """The register's answer for one form and year, listing each ``(period, status)``."""
    return FiledRegisterStoredAnswer(
        answer=filed_register_answer(
            modelo,
            ejercicio,
            FiledRegisterAnswerKind.ROWS,
            rows=tuple(
                ExpedientesDeclaration(
                    modelo=modelo,
                    ejercicio=ejercicio,
                    period=Period.from_year_and_code(ejercicio, period),
                    expediente_id=f"{index:020d}",
                    estado=estado,
                    presented_at=_NOW - timedelta(days=30),
                )
                for index, (period, estado) in enumerate(listed)
            ),
        ),
        asked_at=_NOW - timedelta(hours=2),
        sign_in_method="clave_movil",
    )


def _no_wallet_capture() -> datetime | None:
    return None


def _ports(
    *,
    operation: PinnedAuthorityOperation,
    profile_tax_id: Callable[[], str | None] = lambda: _NIF,
    calendar_aeat_reader: Callable[[], CalendarEvidenceReadOutcome[AeatCalendarEvidenceSources]] = (
        unbound_calendar_aeat_evidence
    ),
    filed_attempt: Callable[[], AeatSyncAreaAttempt | None] = lambda: None,
    drafts: Callable[[], tuple[WorkUnit, ...]] = lambda: (),
    latest_notifications: Callable[[], PersistedNotificationsSnapshot | None] = lambda: None,
    iva_wallet_captured_at: Callable[[], datetime | None] = _no_wallet_capture,
    borrador_snapshots: Callable[[], Borrador100SnapshotReading | None] = lambda: None,
    verify_observations: Callable[[str], tuple[VerifyObservation, ...]] = lambda _nif: (),
    filings: Callable[[], tuple[ModeloRecord, ...]] = lambda: (),
    latest_expedientes: Callable[[], PersistedExpedientesSnapshot | None] = lambda: None,
    held_notification_documents: Callable[[], frozenset[str]] = frozenset,
    filed_register_answers: Callable[[], tuple[FiledRegisterStoredAnswer, ...]] = tuple,
    auth_provider: Callable[[], AuthProviderKind | None] = lambda: AuthProviderKind.CLAVE_MOVIL,
    taxpayer_profile: Callable[[date], TaxpayerProfile] | None = None,
    latest_census: Callable[[], CensalObservation | None] = lambda: None,
) -> AeatSyncStatusPorts:
    """Real stored values behind each port; a store a scenario does not seed answers empty."""
    return AeatSyncStatusPorts(
        profile_tax_id=profile_tax_id,
        filings=filings,
        drafts=drafts,
        census_observation=latest_census,
        calendar_aeat_reader=calendar_aeat_reader,
        filed_attempt=filed_attempt,
        latest_notifications=latest_notifications,
        iva_wallet_captured_at=iva_wallet_captured_at,
        borrador_snapshots=borrador_snapshots,
        verify_observations=verify_observations,
        latest_expedientes=latest_expedientes,
        held_notification_documents=held_notification_documents,
        filed_register_answers=filed_register_answers,
        auth_provider=auth_provider,
        taxpayer_profile=(
            (lambda _today: _taxpayer(operation=operation)) if taxpayer_profile is None else taxpayer_profile
        ),
    )


def _load(ports: AeatSyncStatusPorts, operation: PinnedAuthorityOperation):
    return load_aeat_sync_status(ports, bucket_id=_BUCKET, observed_at=_NOW, operation=operation)


def _area(result, area: AeatSyncStatusArea):
    return next(item for item in result.status.areas if item.area is area)


def test_an_empty_profile_has_every_area_never_brought(authority_operation: PinnedAuthorityOperation) -> None:
    result = _load(_ports(operation=authority_operation), authority_operation)

    assert result.bucket_id == _BUCKET
    assert {item.state for item in result.status.areas} == {AeatSyncAreaState.NEVER_BROUGHT}


def test_unread_notifications_count_each_one_the_aeat_does_not_show_as_read(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """AEAT leaves the mark empty on a waiting notification, which is unread; on a communication it says nothing."""
    captured_at = _NOW - timedelta(days=2)
    rows = (
        _notification(leida=False),
        _notification(leida=False),
        _notification(leida=True),
        _notification(leida=None),
        _notification(leida=None, tipo=NotificationType.PENDIENTE),
        _notification(leida=None, tipo=NotificationType.COMUNICACION),
    )

    row = _area(
        _load(
            _ports(
                operation=authority_operation, latest_notifications=lambda: _snapshot(rows, captured_at=captured_at)
            ),
            authority_operation,
        ),
        AeatSyncStatusArea.NOTIFICATIONS,
    )

    assert row.state is AeatSyncAreaState.CURRENT
    assert row.last_brought_at == captured_at
    assert row.unread_notification_count == 4


def test_an_eight_day_old_notification_capture_is_possibly_stale(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    snapshot = _snapshot((), captured_at=_NOW - timedelta(days=8))

    row = _area(
        _load(_ports(operation=authority_operation, latest_notifications=lambda: snapshot), authority_operation),
        AeatSyncStatusArea.NOTIFICATIONS,
    )

    assert row.state is AeatSyncAreaState.POSSIBLY_STALE
    assert row.unread_notification_count == 0


def test_the_newest_borrador_import_and_identity_check_set_their_areas(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    older, newer = _NOW - timedelta(days=40), _NOW - timedelta(days=5)
    checks = (_verification(checked_at=older), _verification(checked_at=newer))

    result = _load(
        _ports(
            operation=authority_operation,
            borrador_snapshots=lambda: _borrador(authority_operation, older, newer),
            verify_observations=lambda nif: checks,
        ),
        authority_operation,
    )

    assert _area(result, AeatSyncStatusArea.BORRADOR_100).last_brought_at == newer
    assert _area(result, AeatSyncStatusArea.IDENTITY_CHECKS).last_brought_at == newer


def test_identity_checks_are_read_for_the_profile_own_tax_number_only(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    asked: list[str] = []

    def observations(nif: str) -> tuple[VerifyObservation, ...]:
        asked.append(nif)
        return ()

    result = _load(_ports(operation=authority_operation, verify_observations=observations), authority_operation)

    assert asked == [_NIF]
    assert _NIF not in result.model_dump_json()


def test_a_profile_without_a_tax_number_cannot_scope_filed_or_identity_evidence(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    def never_asked_for_identity(_nif: str) -> tuple[VerifyObservation, ...]:
        raise AssertionError("no tax number, so identity checks may not be asked for")

    def never_asked_for_register() -> CalendarEvidenceReadOutcome[AeatCalendarEvidenceSources]:
        raise AssertionError("no tax number, so the register capture may not be joined")

    result = _load(
        _ports(
            operation=authority_operation,
            profile_tax_id=lambda: None,
            verify_observations=never_asked_for_identity,
            calendar_aeat_reader=never_asked_for_register,
        ),
        authority_operation,
    )

    for area in (AeatSyncStatusArea.FILED_DECLARATIONS, AeatSyncStatusArea.IDENTITY_CHECKS):
        row = _area(result, area)
        assert (row.state, row.refusal) == (AeatSyncAreaState.UNAVAILABLE, "aeat_sync.status.profile_tax_id_missing")
    assert _area(result, AeatSyncStatusArea.NOTIFICATIONS).state is AeatSyncAreaState.NEVER_BROUGHT


def test_one_unreadable_store_makes_only_its_own_area_unavailable(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    def broken() -> PersistedNotificationsSnapshot | None:
        raise OSError("synthetic storage failure")

    brought_at = _NOW - timedelta(days=3)

    result = _load(
        _ports(operation=authority_operation, latest_notifications=broken, iva_wallet_captured_at=lambda: brought_at),
        authority_operation,
    )

    notifications = _area(result, AeatSyncStatusArea.NOTIFICATIONS)
    assert (notifications.state, notifications.refusal) == (
        AeatSyncAreaState.UNAVAILABLE,
        "aeat_sync.status.store_unreadable",
    )
    wallet = _area(result, AeatSyncStatusArea.IVA_WALLET)
    assert (wallet.state, wallet.last_brought_at) == (AeatSyncAreaState.CURRENT, brought_at)


def test_an_identity_check_that_got_no_answer_does_not_date_the_area(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    answered, outage = _NOW - timedelta(days=60), _NOW - timedelta(days=1)
    checks = (
        _verification(checked_at=answered),
        _verification(checked_at=outage, verdict=IdentityCheckVerdict.UNKNOWN),
    )

    row = _area(
        _load(_ports(operation=authority_operation, verify_observations=lambda _nif: checks), authority_operation),
        AeatSyncStatusArea.IDENTITY_CHECKS,
    )

    assert (row.state, row.last_brought_at) == (AeatSyncAreaState.CURRENT, answered)


def test_identity_checks_that_only_got_no_answer_leave_the_area_never_brought(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    checks = (_verification(checked_at=_NOW - timedelta(days=1), verdict=IdentityCheckVerdict.UNKNOWN),)

    row = _area(
        _load(_ports(operation=authority_operation, verify_observations=lambda _nif: checks), authority_operation),
        AeatSyncStatusArea.IDENTITY_CHECKS,
    )

    assert (row.state, row.last_brought_at) == (AeatSyncAreaState.NEVER_BROUGHT, None)


def test_a_persistence_degradation_from_one_store_makes_only_its_area_unavailable(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    def refused() -> PersistedNotificationsSnapshot | None:
        raise PersistenceDegradationError("synthetic")

    brought_at = _NOW - timedelta(days=3)

    result = _load(
        _ports(operation=authority_operation, latest_notifications=refused, iva_wallet_captured_at=lambda: brought_at),
        authority_operation,
    )

    notifications = _area(result, AeatSyncStatusArea.NOTIFICATIONS)
    assert (notifications.state, notifications.refusal) == (
        AeatSyncAreaState.UNAVAILABLE,
        "aeat_sync.status.store_unreadable",
    )
    wallet = _area(result, AeatSyncStatusArea.IVA_WALLET)
    assert (wallet.state, wallet.last_brought_at) == (AeatSyncAreaState.CURRENT, brought_at)


def test_a_census_history_that_cannot_be_read_is_named_apart_from_any_other_unreadable_store(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The person recovers this one by reading the census again, so its area says which refusal it is."""

    def refused() -> CensalObservation | None:
        raise PersistenceDegradationError(CENSAL_CAPTURE_HISTORY)

    result = _load(_ports(operation=authority_operation, latest_census=refused), authority_operation)

    census = _area(result, AeatSyncStatusArea.CENSUS)
    assert (census.state, census.refusal) == (
        AeatSyncAreaState.UNAVAILABLE,
        "aeat_sync.status.census_history_unreadable",
    )


@pytest.mark.parametrize(
    "error",
    [
        RefusalError(RefusalCode.UNAVAILABLE),
        AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE),
        InternalInvariantError("synthetic invariant violation"),
    ],
    ids=["transport-refusal", "automation-custody", "internal-invariant"],
)
def test_a_refusal_or_other_registered_error_from_a_store_propagates_instead_of_reading_as_unavailable(
    error: CadrumoError, authority_operation: PinnedAuthorityOperation
) -> None:
    def failing() -> PersistedNotificationsSnapshot | None:
        raise error

    with pytest.raises(type(error)) as raised:
        _load(_ports(operation=authority_operation, latest_notifications=failing), authority_operation)

    assert raised.value is error


def test_a_failed_filed_sweep_is_carried_as_the_last_attempt(authority_operation: PinnedAuthorityOperation) -> None:
    attempt = AeatSyncAreaAttempt(attempted_at=_NOW - timedelta(hours=1), succeeded=False)

    row = _area(
        _load(_ports(operation=authority_operation, filed_attempt=lambda: attempt), authority_operation),
        AeatSyncStatusArea.FILED_DECLARATIONS,
    )

    assert (row.state, row.last_attempt_at, row.last_attempt_succeeded) == (
        AeatSyncAreaState.NEVER_BROUGHT,
        attempt.attempted_at,
        False,
    )


def test_year_choices_span_the_registry_declared_support_floor_to_horizon(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    declared = tomllib.loads(
        (Path(__file__).parents[3] / "_data/registry/aeat/legal/supported-filing-years.toml").read_text("utf-8")
    )["supported_filing_years"]
    assert "hard_ceiling" not in declared

    status = _load(_ports(operation=authority_operation), authority_operation).status

    assert status.filed_declaration_years == status.iva_wallet_years
    assert status.filed_declaration_years[0] == SupportedFilingYearsCatalogue.model_validate(declared).floor
    assert status.filed_declaration_years[-1] >= declared["horizon"]
    assert list(status.filed_declaration_years) == list(
        range(status.filed_declaration_years[0], status.filed_declaration_years[-1] + 1)
    )


def test_a_year_the_stored_register_reading_knows_is_offered_although_no_edition_is_authored_for_it(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The years a run may take come from what is held and known, so a year below the first authored one is shown."""
    oldest_known = authority_operation.supported_filing_years().floor - 2
    ports = _ports(
        operation=authority_operation, filed_register_answers=lambda: (_register_answer("100", oldest_known),)
    )

    status = _load(ports, authority_operation).status

    assert list(status.filed_declaration_years) == list(range(oldest_known, _NOW.year + 1))
    # Nothing that old is known of the periodic IVA return, so the wallet's years begin where a run begins.
    assert status.iva_wallet_years[0] == authority_operation.supported_filing_years().floor
    # A year read from another year's edition offers the modelos that edition's capture queries.
    assert status.selection_scope.filed_declaration_modelos
    assert (
        status.selection_scope.filed_declaration_modelos
        == (
            _load(_ports(operation=authority_operation), authority_operation).status.selection_scope
        ).filed_declaration_modelos
    )


def test_the_wallet_years_come_from_what_is_known_of_the_periodic_iva_return_and_reach_the_present(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    oldest_known = authority_operation.supported_filing_years().floor - 2
    iva_periodic = form_for_role("iva.periodic", authority=authority_operation)
    ports = _ports(
        operation=authority_operation, filed_register_answers=lambda: (_register_answer(iva_periodic, oldest_known),)
    )

    status = _load(ports, authority_operation).status

    assert list(status.iva_wallet_years) == list(range(oldest_known, _NOW.year + 1))


def test_borrador_import_years_are_the_supported_years_the_import_resolver_reads(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    status = _load(_ports(operation=authority_operation), authority_operation).status
    supported = sorted(authority_operation.supported_filing_years().years)

    def resolves(year: int) -> bool:
        try:
            return (
                borrador_import_profile(authority_operation, filing_year=year, period=StandardPeriodCode.ANNUAL.value)
                is not None
            )
        except (RegistrySnapshotError, RegistryValidationError):
            return False

    assert status.borrador_import_years
    assert list(status.borrador_import_years) == [year for year in supported if resolves(year)]


def test_the_borrador_page_is_the_official_renta_draft_address_the_constants_declare() -> None:
    constants = tomllib.loads((Path(__file__).parents[3] / "core/external_constants.toml").read_text("utf-8"))
    expected = (
        constants["aeat"]["domains"]["www2"] + constants["aeat"]["portal_paths"]["paths"]["portal_renta_web_borrador"]
    )
    status = read_aeat_sync_status(
        observed_at=_NOW,
        sources=AeatSyncStatusSources(),
        filed_declaration_years=(),
        iva_wallet_years=(),
        borrador_import_years=(),
        selection_scope=AeatSyncSelectionScopeV1(areas=(), filed_declaration_modelos=()),
    )

    assert status.borrador_page_url == expected


def test_a_person_may_choose_every_area_a_run_reads_from_aeat_and_not_the_borrador_import(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    scope = _load(_ports(operation=authority_operation), authority_operation).status.selection_scope

    assert AeatSyncStatusArea.BORRADOR_100 not in scope.areas
    assert scope.areas == tuple(area for area in AeatSyncStatusArea if area is not AeatSyncStatusArea.BORRADOR_100)


def test_the_selectable_modelos_are_exactly_those_the_filed_capture_queries_in_a_served_year(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    status = _load(_ports(operation=authority_operation), authority_operation).status
    years = status.filed_declaration_years
    # The capture's own planner over every registry modelo and served year is
    # the oracle: a modelo is offered exactly where it would be queried.
    queried, refused = plan_filed_capture_queries(
        authority_operation.modelo_ids(), year_from=years[0], year_to=years[-1], operation=authority_operation
    )
    offered = status.selection_scope.filed_declaration_modelos

    assert offered
    assert set(offered) == {modelo for modelo, _year in queried}
    assert {failure.modelo for failure in refused} - set(offered)
    assert list(offered) == [modelo for modelo in authority_operation.modelo_ids() if modelo in set(offered)]


def test_a_capture_that_belongs_to_another_profile_is_refused_not_reported(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    foreign = _snapshot((), captured_at=_NOW, bucket_id=_OTHER_BUCKET)

    with pytest.raises(ProfileAccessRefusedError) as refused:
        _load(_ports(operation=authority_operation, latest_notifications=lambda: foreign), authority_operation)

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH


def test_the_registered_contract_is_a_local_read_with_no_effect_and_no_network() -> None:
    def unused(_bucket_id: str, _operation: PinnedAuthorityOperation) -> AeatSyncStatusPorts:
        raise AssertionError("registration must not compose any store")

    definition = build_aeat_sync_status_definition(unused)
    contract = build_aeat_sync_status_registration(definition).contract

    assert contract.definition_id == LIVE_SYNC_STATUS_DEFINITION_ID == "live.sync.status"
    assert contract.permitted_effects == {OperationEffect.NONE}
    assert contract.request_schema.schema_id == "live.sync.status.request"
    assert contract.result_schema is not None
    assert contract.result_schema.schema_id == "live.sync.status.result"
    facts = operation_access_facts(LIVE_SYNC_STATUS_DEFINITION_ID)
    assert (facts.changes_records, facts.reaches_network) == (False, False)


def _register_read_without_rows() -> CalendarEvidenceReadOutcome[AeatCalendarEvidenceSources]:
    return CalendarEvidenceReadOutcome(
        state=HomeZoneState(availability=HomeAvailability.AVAILABLE, observed_at=_NOW - timedelta(days=1)),
        value=AeatCalendarEvidenceSources(),
    )


def test_a_filed_row_offers_its_sources_only_where_the_pinned_revision_reads_earlier_filings(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    # Modelo 130 carries earlier quarters' payments forward; Modelo 111 takes nothing
    # from an earlier filing. The real pinned authority answers both.
    filed_year = modelo_record().filing_year
    carried = modelo_record(modelo="130", period=Period.from_year_and_code(filed_year, "2T"))
    standalone = modelo_record(modelo="111", period=Period.from_year_and_code(filed_year, "1T"))

    result = load_aeat_sync_status(
        _ports(
            operation=authority_operation,
            filings=lambda: (carried, standalone),
            calendar_aeat_reader=_register_read_without_rows,
        ),
        bucket_id=BUCKET_ID,
        observed_at=_NOW,
        operation=authority_operation,
    )

    rows = _area(result, AeatSyncStatusArea.FILED_DECLARATIONS).filed_rows
    assert rows is not None
    reads = {(row.modelo, row.read_period): row.remote_reads for row in rows}
    # Neither row was shown by the register, so neither offers a receipt.
    assert reads == {
        ("111", "1T"): (AeatSyncFiledRemoteRead.RECAPTURE,),
        ("130", "2T"): (AeatSyncFiledRemoteRead.RECAPTURE, AeatSyncFiledRemoteRead.SOURCES),
    }


def test_a_return_the_register_lists_is_a_row_although_no_figures_of_it_are_held(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A return held as documents only has no stored figures, and AEAT still shows it as filed."""
    marked = modelo_record(modelo="130", period=Period.from_year_and_code(_YEAR, "2T"), filing_year=_YEAR)

    result = load_aeat_sync_status(
        _ports(
            operation=authority_operation,
            filings=lambda: (marked,),
            calendar_aeat_reader=_register_read_without_rows,
            filed_register_answers=lambda: (
                _register_answer("130", _YEAR, ("2T", "ALTA")),
                _register_answer("349", _YEAR, ("1T", "ALTA"), ("2T", "BAJA")),
            ),
        ),
        bucket_id=BUCKET_ID,
        observed_at=_NOW,
        operation=authority_operation,
    )

    rows = _area(result, AeatSyncStatusArea.FILED_DECLARATIONS).filed_rows
    assert rows is not None
    assert {(row.modelo, row.read_period): (row.match, row.aeat_shown_at) for row in rows} == {
        ("130", "2T"): (AeatSyncFiledMatch.MATCHED, _NOW - timedelta(hours=2)),
        # The withdrawn 2T is not a filed return.
        ("349", "1T"): (AeatSyncFiledMatch.AEAT_ONLY, _NOW - timedelta(hours=2)),
    }
    assert all(AeatSyncFiledRemoteRead.RECEIPT in row.remote_reads for row in rows)


def _reads_earlier_filings(operation: PinnedAuthorityOperation, modelo: str, filing_year: int, period: str) -> bool:
    """The source capture's own test, asked of the authority directly for one declaration."""
    try:
        revision = operation.snapshot(modelo, filing_year=filing_year, period=period).revision
    except (RegistrySnapshotError, RegistryValidationError):
        return False
    return bool(previous_filing_observation_requirements(revision, filing_year=filing_year, period=period))


def test_every_served_year_offers_sources_exactly_where_the_source_capture_has_earlier_filings_to_read(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    coordinates = tuple(
        (modelo, year, code)
        for year in sorted(authority_operation.supported_filing_years().years)
        for modelo, codes in (("130", ("1T", "4T")), ("303", ("1T", "4T")), ("111", ("1T",)), ("100", ("0A",)))
        for code in codes
    )
    filings = tuple(
        modelo_record(modelo=modelo, filing_year=year, period=Period.from_year_and_code(year, code))
        for modelo, year, code in coordinates
    )

    for _read in range(2):
        rows = _area(
            load_aeat_sync_status(
                _ports(
                    operation=authority_operation,
                    filings=lambda: filings,
                    calendar_aeat_reader=_register_read_without_rows,
                ),
                bucket_id=BUCKET_ID,
                observed_at=_NOW,
                operation=authority_operation,
            ),
            AeatSyncStatusArea.FILED_DECLARATIONS,
        ).filed_rows
        assert rows is not None
        offered = {
            (row.modelo, row.filing_year, row.read_period)
            for row in rows
            if AeatSyncFiledRemoteRead.SOURCES in row.remote_reads
        }

        assert len(rows) == len(coordinates)
        assert offered == {key for key in coordinates if _reads_earlier_filings(authority_operation, *key)}
    assert offered


def test_each_served_year_alone_offers_exactly_the_modelos_the_capture_queries_for_it(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    modelos = authority_operation.modelo_ids()
    years = sorted(authority_operation.supported_filing_years().years)
    queried, _refused = plan_filed_capture_queries(
        modelos, year_from=years[0], year_to=years[-1], operation=authority_operation
    )

    with unretained_authority_loads(authority_operation.reader):
        offered = {year: filed_capture_modelos((year,), operation=authority_operation) for year in years}

    assert offered == {year: tuple(modelo for modelo in modelos if (modelo, year) in set(queried)) for year in years}


def test_a_status_read_leaves_the_shared_authority_budget_to_the_reads_that_retain_it(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    reader = authority_operation.reader
    assert isinstance(reader, SQLiteAuthorityReader)
    filed_year = modelo_record().filing_year
    filings = (modelo_record(modelo="130", period=Period.from_year_and_code(filed_year, "2T")),)
    before = reader.stats()

    load_aeat_sync_status(
        _ports(
            operation=authority_operation, filings=lambda: filings, calendar_aeat_reader=_register_read_without_rows
        ),
        bucket_id=BUCKET_ID,
        observed_at=_NOW,
        operation=authority_operation,
    )
    after = reader.stats()

    assert (after.entries, after.retained_weight) == (before.entries, before.retained_weight)


_QUARTERLY_IVA_FACTS: dict[str, str] = {
    "activities.description": "consultoría",
    "tax_residence.jurisdiction_scope": "common_regime",
    "iva.regime": "GENERAL",
    "iva.m303_regime_composition": "general",
    "iva.roi_enrolled": "false",
    "iva.redeme_enrolled": "false",
    "iva.cash_accounting_regime_enrolled": "false",
    "iva.voluntary_sii_enrolled": "false",
    "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
    "enrollment.large_company": "false",
}


def _wallet_target(
    authority_operation: PinnedAuthorityOperation, observed_at: datetime, **facts: str
) -> tuple[int, str] | None:
    profile = _taxpayer(operation=authority_operation, **facts)
    result = load_aeat_sync_status(
        _ports(operation=authority_operation, taxpayer_profile=lambda _today: profile),
        bucket_id=_BUCKET,
        observed_at=observed_at,
        operation=authority_operation,
    )
    target = result.status.iva_wallet_target
    return None if target is None else (target.filing_year, target.period)


def test_the_wallet_targets_the_next_modelo_303_the_profile_files(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    # Orden EHA/3786/2008 art. 7: a quarter is filed in the first twenty days
    # of the month after it, the fourth in the first thirty of January. Early
    # in November the third quarter's window has closed and the fourth is next.
    november = datetime(_YEAR, 11, 5, 9, 0, tzinfo=UTC)

    assert _wallet_target(authority_operation, november, **_QUARTERLY_IVA_FACTS) == (_YEAR, "4T")


def test_the_wallet_targets_the_previous_year_fourth_quarter_while_its_january_window_is_open(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    january = datetime(_YEAR, 1, 10, 9, 0, tzinfo=UTC)

    assert _wallet_target(authority_operation, january, **_QUARTERLY_IVA_FACTS) == (_YEAR - 1, "4T")


def test_a_monthly_filer_wallet_targets_the_next_month(authority_operation: PinnedAuthorityOperation) -> None:
    # A large company files Modelo 303 monthly (RIVA art. 71.3); early in
    # November, October is the month whose declaration is next.
    november = datetime(_YEAR, 11, 5, 9, 0, tzinfo=UTC)
    facts = {**_QUARTERLY_IVA_FACTS, "enrollment.large_company": "true"}

    assert _wallet_target(authority_operation, november, **facts) == (_YEAR, "10")


def test_a_profile_that_files_no_modelo_303_is_served_no_wallet_target(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    assert _wallet_target(authority_operation, _NOW) is None


def test_an_unreadable_profile_serves_no_wallet_target_and_names_the_wallet_unavailable(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    def broken(_today: date) -> TaxpayerProfile:
        raise OSError("synthetic storage failure")

    result = _load(_ports(operation=authority_operation, taxpayer_profile=broken), authority_operation)

    assert result.status.iva_wallet_target is None
    assert _area(result, AeatSyncStatusArea.IVA_WALLET).state is AeatSyncAreaState.UNAVAILABLE


@pytest.mark.parametrize(
    ("provider", "reason"),
    (
        (AuthProviderKind.CLAVE_MOVIL, AeatSyncIdentityCheckUnavailability.CERTIFICATE_SIGN_IN_REQUIRED),
        (AuthProviderKind.CLAVE_PERMANENTE, AeatSyncIdentityCheckUnavailability.CERTIFICATE_SIGN_IN_REQUIRED),
        (None, AeatSyncIdentityCheckUnavailability.CERTIFICATE_SIGN_IN_REQUIRED),
        (AuthProviderKind.CERTIFICATE, AeatSyncIdentityCheckUnavailability.NOT_SUPPORTED),
    ),
)
def test_the_nif_iva_check_is_served_unavailable_for_the_sign_in_method_and_tgvi_available(
    authority_operation: PinnedAuthorityOperation,
    provider: AuthProviderKind | None,
    reason: AeatSyncIdentityCheckUnavailability,
) -> None:
    checks = _load(
        _ports(operation=authority_operation, auth_provider=lambda: provider), authority_operation
    ).status.identity_checks

    assert [(item.check, item.unavailable) for item in checks] == [
        (AeatSyncIdentityCheck.NIF_IVA, reason),
        (AeatSyncIdentityCheck.TGVI, None),
    ]


def _documents_to_bring(
    authority_operation: PinnedAuthorityOperation,
    rows: tuple[RemoteNotification, ...],
    held: frozenset[str] = frozenset(),
) -> list[str]:
    snapshot = _snapshot(rows, captured_at=_NOW - timedelta(days=1))
    result = _load(
        _ports(
            operation=authority_operation,
            latest_notifications=lambda: snapshot,
            held_notification_documents=lambda: held,
        ),
        authority_operation,
    )
    return [item.certificado_id for item in result.status.notification_documents]


def test_only_read_notifications_whose_document_is_not_held_are_served_to_bring(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    rows = (
        _notification(leida=True, certificado_id="1000000000001"),
        _notification(leida=False, certificado_id="1000000000002"),
        _notification(leida=None, certificado_id="1000000000003"),
        _notification(leida=True, certificado_id="1000000000004"),
        _notification(leida=True, certificado_id="1000000000001"),
    )

    assert _documents_to_bring(authority_operation, rows) == ["1000000000001", "1000000000004"]
    assert _documents_to_bring(authority_operation, rows, frozenset({"1000000000004"})) == ["1000000000001"]


def test_documents_are_never_served_when_the_held_documents_cannot_be_read(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    def broken() -> frozenset[str]:
        raise OSError("synthetic storage failure")

    snapshot = _snapshot((_notification(leida=True),), captured_at=_NOW - timedelta(days=1))
    result = _load(
        _ports(
            operation=authority_operation, latest_notifications=lambda: snapshot, held_notification_documents=broken
        ),
        authority_operation,
    )

    assert result.status.notification_documents == ()
    assert _area(result, AeatSyncStatusArea.NOTIFICATIONS).state is AeatSyncAreaState.UNAVAILABLE


def _expedientes(captured_at: datetime, *, count: int, bucket_id: str = _BUCKET) -> PersistedExpedientesSnapshot:
    period = Period.from_year_and_code(_YEAR, "1T")
    declarations = tuple(
        ExpedientesDeclaration(
            modelo="303",
            ejercicio=_YEAR,
            period=period,
            expediente_id=f"{index:020d}",
            estado="Presentada",
            presented_at=captured_at,
        )
        for index in range(count)
    )
    return PersistedExpedientesSnapshot(
        snapshot_id="b" * 64,
        bucket_id=bucket_id,
        captured_at=captured_at,
        source_url="declarations:bulk",
        declarations=declarations,
        persisted_at=captured_at,
    )


def test_the_latest_expedientes_capture_dates_its_area_and_counts_its_declarations(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    captured_at = _NOW - timedelta(days=2)

    row = _area(
        _load(
            _ports(operation=authority_operation, latest_expedientes=lambda: _expedientes(captured_at, count=3)),
            authority_operation,
        ),
        AeatSyncStatusArea.EXPEDIENTES,
    )

    assert (row.state, row.last_brought_at, row.expediente_declaration_count, row.stale_after_days) == (
        AeatSyncAreaState.CURRENT,
        captured_at,
        3,
        90,
    )


def test_an_expedientes_capture_of_another_profile_is_refused(authority_operation: PinnedAuthorityOperation) -> None:
    foreign = _expedientes(_NOW, count=1, bucket_id=_OTHER_BUCKET)

    with pytest.raises(ProfileAccessRefusedError):
        _load(_ports(operation=authority_operation, latest_expedientes=lambda: foreign), authority_operation)
