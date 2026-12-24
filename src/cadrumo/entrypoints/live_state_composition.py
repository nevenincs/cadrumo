"""Shared composition for live IVA state and filed-observation persistence.

This is the single outer binding used by CLI, TUI, and recorded operations.
It deliberately lives beside the entrypoint composition rather than inside the
CLI package: shared operation registration must not acquire a transitive
dependency on a frontend package.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, override
from uuid import UUID

from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalError

from ..adapters.outbound.aeat.browser.factory import default_browser_session_factory
from ..adapters.outbound.aeat.sede.declarations import (
    DeclaracionesRegisterSession,
    open_declarations_register,
    shared_playwright,
)
from ..adapters.outbound.aeat.sede.errors import SedeError, SedeNavigationError, SedeParseError
from ..adapters.outbound.aeat.sede.filed_data_capture_port import (
    SedeFiledDataCapturePort,
    SedeSignedInBrowser,
    capture_deferred_sede_observation,
)
from ..adapters.outbound.aeat.sede.filed_observation_persistence import (
    BucketEventRepositoryAdapter,
    CalculationObservationRepositoryAdapter,
    FiledDeclarationTransformationAdapter,
    FiledObservationParserAdapter,
    FiledObservationStoreAdapter,
    FilingReconciliationAdapter,
    FilingRepositoryAdapter,
    IvaHistoryRepositoryAdapter,
    IvaObservationPersistenceAdapter,
    JustificanteRepositoryAdapter,
)
from ..adapters.outbound.aeat.sede.iva_compensation_wallet import (
    PRE303_PRESENTATION_SERVICE_URL,
    fetch_iva_compensation_wallet,
)
from ..adapters.outbound.aeat.sede.notification_opening import UNREAD_MESSAGE_PAGE, open_unread_message_page
from ..adapters.outbound.aeat.sede.notifications import (
    NotificationDocument,
    assert_notification_content_readable,
    fetch_notification_document,
    fetch_notifications_query,
    open_notifications_browser,
)
from ..adapters.outbound.aeat.sede.observation_store import FiledDeclaracionObservationStore
from ..adapters.outbound.aeat.sede.schema import (
    FiledDeclaracionArtefact,
    IvaCompensationWalletObservation,
)
from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ..adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from ..adapters.persistence.profile.filed_register_ledger import FiledRegisterLedgerRepository
from ..adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from ..adapters.persistence.profile.iva_remote_state import IvaRemoteStateAcquisitionManifestRepository
from ..adapters.persistence.profile.justificante import JustificanteRepository
from ..adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ..adapters.persistence.profile.notification_documents import notification_document_repository
from ..adapters.persistence.profile.notification_openings import notification_opening_repository
from ..adapters.persistence.profile.snapshots import SecureSnapshotRepository
from ..adapters.persistence.storage.attachment import AttachmentStore
from ..adapters.persistence.storage.certificate_secret_backend import build_certificate_secret_backend
from ..adapters.persistence.storage.errors import StorageValidationError
from ..adapters.persistence.storage.master_key.active_session import active_bucket_session_serves
from ..adapters.persistence.storage.operator_scope import build_operator_scope_ports
from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ..adapters.persistence.storage.secure_object_namespaces import LIVE_NOTIFICATIONS_SNAPSHOT_NAMESPACE
from ..adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ..application.auth.certificate_secret_backend import CertificateSecretBackendFactory
from ..application.auth.operator_results import AuthLoginPreconditionError
from ..application.auth.operator_scope_ports import OperatorScopePorts
from ..application.auth.protocols import BrowserSessionFactoryPort
from ..application.auth.session_types import AeatSession
from ..application.auth.sessions import AuthenticatedAeatSessionResult
from ..application.auth.sync_readiness import build_auth_sync_readiness
from ..application.auth.sync_requirement_text import sync_requirement_reason
from ..application.calculations.iva_wallet_reconciliation import reconcile_modelo_303_iva_compensation
from ..application.calculations.observations_repository import iva_wallet_decision_key
from ..application.live.errors import LiveApplicationError, LiveApplicationInputError, raise_if_aeat_session_ended
from ..application.live.expedientes_ports import ExpedientesDeclaration
from ..application.live.filed_capture_accumulator import capture_report_path
from ..application.live.filed_data_ports import FiledDataCapturePort, FiledEffectGuard
from ..application.live.filed_observation_persistence import (
    latest_declarations_by_period,
    persistiva_compensation_history_observations_strict,
)
from ..application.live.filed_observation_ports import (
    FiledObservationPersistencePort,
    FiledObservationPersistencePorts,
    FiledObservationProtocol,
)
from ..application.live.iva_remote_state_ports import IvaRemoteStatePort
from ..application.live.notification_documents import NotificationDocumentRecord, NotificationDocumentService
from ..application.live.notification_openings import NotificationAccessPage, NotificationOpeningPorts
from ..application.live.notification_ports import (
    LiveSignedInBrowser,
    NotificationSnapshotQueryProtocol,
    NotificationsPorts,
    NotificationsSnapshot,
    RemoteNotification,
)
from ..application.live.notifications import (
    NotificationsSnapshotNotFoundError,
    PersistedNotificationsSnapshot,
    notifications_snapshot_object_key,
)
from ..application.live.remote_state_models import (
    IvaCompensationCarryForwardLotRow,
    IvaCompensationHistoryCaptureReport,
    IvaCompensationHistoryReport,
    IvaCompensationHistoryRow,
    IvaRemoteStateAcquisitionManifest,
    IvaWalletAuthorityDecisionRow,
    IvaWalletCaptureReport,
)
from ..application.live.remote_state_outcomes import evidence_ref
from ..application.live.session import SessionWriteReporter, active_verified_session, ensure_live_authenticated_session
from ..application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ..application.user_profile.access_errors import ProfileAccessRefusedError
from ..core.bucket_pointer import require_active_bucket_id
from ..core.config import Settings, load_settings
from ..core.errors.hierarchy import CadrumoError
from ..core.hashing import sha256_hex
from ..core.identity.tax_id import tax_id_identity_token
from ..core.modelo import Modelo
from ..core.period import Period
from ..core.storage_taxonomy import StorageCategory
from ..core.storage_taxonomy_locations import storage_path
from ..core.time.clock import today_madrid
from ..domain.calculations.registry.authority import PinnedAuthorityOperation
from ..domain.iva_compensation.carry_forward import (
    IvaCompensationCarryForwardLot,
    IvaCompensationPeriodState,
    build_iva_compensation_carry_forward_report,
)
from ..domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationReconciliationDecision,
)


def preflight_filed_history_provider(profile_id: UUID, operation: PinnedAuthorityOperation) -> None:
    """Check the configured provider credentials in the exact profile worker before remote work."""
    from .auth_read_composition import compose_auth_read_ports

    ports = compose_auth_read_ports(profile_id, operation=operation)
    report = build_auth_sync_readiness(
        certificate_secret_backend_factory=ports.certificate_secret_backend_factory,
        operator_probe_ports=ports.operator_probe_ports,
        operator_scope_ports=ports.operator_scope_ports,
        operation=operation,
    )
    if not report.ready:
        missing = tuple(item for item in report.requirements if not item.satisfied)
        raise AuthLoginPreconditionError(
            translated_message="application.auth.sync.errors.requirements_missing",
            context={
                "provider": report.provider,
                "route": report.route,
                "required_fields": ", ".join(item.field for item in missing),
                "reasons": "; ".join(sync_requirement_reason(item.reason) for item in missing),
            },
        )


class _SedeNotificationSnapshotQuery(NotificationSnapshotQueryProtocol):
    """Translate Sede notification records into the application snapshot DTO."""

    @override
    async def fetch(
        self, session: AeatSession, *, settings: Settings, browser: LiveSignedInBrowser | None = None
    ) -> NotificationsSnapshot:
        """Read the Sede query and translate adapter DTOs/errors at this boundary."""
        # Only a browser the Sede register opened carries a context this read can use.
        context = browser.context if isinstance(browser, SedeSignedInBrowser) else None
        try:
            captured = await fetch_notifications_query(session, settings=settings, context=context)
        except SedeError as exc:
            raise_if_aeat_session_ended(exc)
            if isinstance(exc, SedeParseError):
                failure_kind = "parse"
            elif isinstance(exc, SedeNavigationError):
                failure_kind = "navigation"
            else:
                failure_kind = "transport"
            raise LiveApplicationError(
                translated_message="errors.error.error_application_live",
                context={"surface": "notifications", "failure_kind": failure_kind},
            ) from exc
        return NotificationsSnapshot(
            rows=tuple(_notification_row(row) for row in captured.rows),
            listed_total=captured.listed_total,
            captured_at=captured.captured_at,
            source_url=str(captured.source_url),
        )

    @override
    @asynccontextmanager
    async def open_browser(self, session: AeatSession, *, settings: Settings) -> AsyncGenerator[LiveSignedInBrowser]:
        """Open one Sede browser the register read and its documents share."""
        async with open_notifications_browser(session, settings=settings) as context:
            yield SedeSignedInBrowser(session=session, settings=settings, context=context)


async def _fetch_notification_document(
    session: AeatSession, row: Any, *, settings: Settings, browser: LiveSignedInBrowser | None = None
) -> NotificationDocument:
    """Fetch one read message's document, in ``browser`` when the Sede opened it."""
    context = browser.context if isinstance(browser, SedeSignedInBrowser) else None
    return await fetch_notification_document(session, row, settings=settings, context=context)


def _notification_row(row: Any) -> RemoteNotification:
    """Translate one adapter-owned notification row to the application DTO."""
    return RemoteNotification(
        certificado_id=row.certificado_id,
        tipo=row.tipo,
        concepto=row.concepto,
        titular_nif=row.titular_nif,
        titular_nombre=row.titular_nombre,
        destinatario_nif=row.destinatario_nif,
        destinatario_nombre=row.destinatario_nombre,
        fecha_emision=row.fecha_emision,
        fecha_notificacion=row.fecha_notificacion,
        modo_notificacion=row.modo_notificacion,
        leida=row.leida,
        source_url=str(row.source_url),
    )


def _notifications_snapshot_repository(
    *,
    settings: Settings,
    bucket_id: str,
) -> SecureSnapshotRepository[PersistedNotificationsSnapshot]:
    """Bind encrypted snapshot persistence for one bucket at the outer edge."""
    return SecureSnapshotRepository(
        bucket_id=bucket_id,
        payload_model=PersistedNotificationsSnapshot,
        namespace_definition=LIVE_NOTIFICATIONS_SNAPSHOT_NAMESPACE,
        object_key=notifications_snapshot_object_key,
        not_found_factory=lambda snapshot_id: NotificationsSnapshotNotFoundError(
            translated_message="application.live.notifications.errors.snapshot_not_found",
            context={"snapshot_id": snapshot_id},
        ),
        ambiguous_prefix_factory=lambda snapshot_id, full_ids: NotificationsSnapshotNotFoundError(
            translated_message="application.live.notifications.errors.snapshot_prefix_ambiguous",
            context={"snapshot_id": snapshot_id, "match_count": len(full_ids)},
        ),
        domain_label="notifications",
        input_error_cls=LiveApplicationInputError,
        objects=secure_object_repository_for_bucket(bucket_id, settings),
    )


def compose_notifications_ports(*, settings: Settings) -> NotificationsPorts:
    """Compose the complete live-notifications capability bundle."""
    return NotificationsPorts(
        snapshot_query=_SedeNotificationSnapshotQuery(),
        snapshot_repository_factory=lambda bucket_id: _notifications_snapshot_repository(
            settings=settings,
            bucket_id=bucket_id,
        ),
        documents=compose_notification_document_service(settings=settings),
    )


class _SedeNotificationAccessPages:
    """Open an unread message's page at the Sede with nothing pressed."""

    @property
    def available(self) -> bool:
        """Whether the page of an unread message is known."""
        return UNREAD_MESSAGE_PAGE is not None

    def open_page(
        self, session: AeatSession, row: RemoteNotification, *, settings: Settings
    ) -> AbstractAsyncContextManager[NotificationAccessPage | None]:
        """Open the page in a browser of its own."""
        return open_unread_message_page(session, row.certificado_id, settings=settings)


def compose_notification_opening_ports(*, settings: Settings) -> NotificationOpeningPorts:
    """Compose the stored acceptances and the Sede page they are given for."""
    return NotificationOpeningPorts(
        repository_factory=lambda bucket_id: notification_opening_repository(bucket_id, settings),
        pages=_SedeNotificationAccessPages(),
    )


def compose_notification_document_service(*, settings: Settings) -> NotificationDocumentService:
    """Compose document custody once for local reads and guarded live pulls."""

    def repository_factory(bucket_id: str) -> SecureSnapshotRepository[NotificationDocumentRecord]:
        return notification_document_repository(bucket_id, settings)

    return NotificationDocumentService(
        settings=settings,
        attachment_store=AttachmentStore(),
        repository_factory=repository_factory,
        content_guard=assert_notification_content_readable,
        document_fetcher=_fetch_notification_document,
    )


@dataclass(frozen=True, slots=True)
class LiveStateComposition:
    """One immutable live-state dependency bundle for one bucket and root."""

    bucket_id: str
    output_root: Path
    objects: SecureObjectRepository
    ports: FiledObservationPersistencePorts
    filed_data_port: FiledDataCapturePort
    iva_remote_state_port: IvaRemoteStatePort
    notifications_ports: NotificationsPorts
    certificate_secret_backend_factory: CertificateSecretBackendFactory
    browser_session_factory: BrowserSessionFactoryPort
    operator_scope_ports: OperatorScopePorts


def compose_filed_observation_persistence_ports(
    *,
    bucket_id: str,
    output_root: Path,
    objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
) -> FiledObservationPersistencePorts:
    """Compose every filed-observation port against one secure backend.

    Core types:
    :class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
    """
    work_unit_repository = WorkUnitCatalogueRepository(bucket_id=bucket_id, objects=objects)
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile

    calculation_binding = bind_calculation_revision_persistence_from_profile(
        bucket_id=bucket_id,
        objects=objects,
        operation=operation,
    )
    calculation_revision_repository = calculation_binding.calculation_repository()
    filing_repository = ModeloRecordCatalogueRepository(bucket_id=bucket_id, objects=objects)
    bucket_event_repository = BucketEventHistoryRepository(objects=objects)
    work_lifecycle_ports = WorkLifecyclePorts(
        work_unit_repository=work_unit_repository,
        bucket_event_repository=bucket_event_repository,
    )
    justificante_repository = JustificanteRepository(objects=objects)
    calculation_repository = CalculationObservationRepository(bucket_id=bucket_id, objects=objects)
    iva_history_repository = IvaCompensationHistoryRepository(bucket_id=bucket_id, objects=objects)
    transformation = FiledDeclarationTransformationAdapter(operation=operation)
    return FiledObservationPersistencePorts(
        parser=FiledObservationParserAdapter(),
        transformation=transformation,
        observation_persistence=FiledObservationStoreAdapter(root=output_root, objects=objects),
        register_ledger=FiledRegisterLedgerRepository(objects=objects),
        calculation_repository=CalculationObservationRepositoryAdapter(repository=calculation_repository),
        iva_history_repository=IvaHistoryRepositoryAdapter(repository=iva_history_repository),
        iva_observation_persistence=IvaObservationPersistenceAdapter(),
        justificante_repository=JustificanteRepositoryAdapter(repository=justificante_repository),
        filing_repository=FilingRepositoryAdapter(repository=filing_repository),
        bucket_event_repository=BucketEventRepositoryAdapter(repository=bucket_event_repository),
        filing_reconciliation=FilingReconciliationAdapter(
            work_lifecycle_ports=work_lifecycle_ports,
            calculation_repository=calculation_revision_repository,
            filing_repository=filing_repository,
            justificante_repository=justificante_repository,
            observation_repository=calculation_repository,
        ),
    )


class FiledDataPortFactory(Protocol):
    """Build the register transport filed captures read, from one composition's AEAT access."""

    def __call__(
        self,
        *,
        certificate_secret_backend_factory: CertificateSecretBackendFactory,
        browser_session_factory: BrowserSessionFactoryPort,
        operator_scope_ports: OperatorScopePorts,
    ) -> FiledDataCapturePort:
        """Return the transport bound to this composition's AEAT access."""
        ...


def build_filed_data_capture_port(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    browser_session_factory: BrowserSessionFactoryPort,
    operator_scope_ports: OperatorScopePorts,
) -> FiledDataCapturePort:
    """Build the AEAT Sede transport that reads filed declarations."""
    return SedeFiledDataCapturePort(
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        browser_session_factory=browser_session_factory,
        operator_scope_ports=operator_scope_ports,
    )


@dataclass(frozen=True, slots=True)
class FiledRegisterSource:
    """The register single and bulk filed captures read, and the check run before reading it.

    The pair travels together: the provider credential check exists for the
    transport that authenticates against the AEAT Sede, so a register that needs
    no authentication carries a check of its own.
    """

    port_factory: FiledDataPortFactory
    provider_preflight: Callable[[UUID, PinnedAuthorityOperation], None]


AEAT_SEDE_FILED_REGISTER = FiledRegisterSource(
    port_factory=build_filed_data_capture_port,
    provider_preflight=preflight_filed_history_provider,
)
"""The AEAT Sede, read after the profile's provider credentials are checked."""


def compose_live_state(
    output_root: Path | None = None,
    *,
    bucket_id: str | None = None,
    objects: SecureObjectRepository | None = None,
    operation: PinnedAuthorityOperation,
    filed_data_port_factory: FiledDataPortFactory = build_filed_data_capture_port,
) -> LiveStateComposition:
    """Compose the shared live-state port and filed-observation ports once.

    ``filed_data_port_factory`` builds the register transport from this
    composition's AEAT access; the AEAT Sede transport unless a composition
    group binds the register its operation reads.

    Core types:
    :class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
    """
    settings = load_settings()
    resolved_bucket_id = (bucket_id or require_active_bucket_id()).strip()
    if not resolved_bucket_id:
        raise LiveApplicationError(translated_message="application.workflow.errors.no_active_profile_bucket")
    resolved_root = (
        Path(output_root)
        if output_root is not None
        else storage_path(StorageCategory.LIVE_STATE_IVA_WALLET, settings=settings)
    )
    secure_objects = objects or secure_object_repository_for_bucket(resolved_bucket_id)
    filed_ports = compose_filed_observation_persistence_ports(
        bucket_id=resolved_bucket_id,
        output_root=resolved_root,
        objects=secure_objects,
        operation=operation,
    )
    certificate_secret_backend_factory = build_certificate_secret_backend
    browser_session_factory = default_browser_session_factory
    operator_scope_ports = build_operator_scope_ports()
    filed_data_port = filed_data_port_factory(
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        browser_session_factory=browser_session_factory,
        operator_scope_ports=operator_scope_ports,
    )
    remote_port = AppIvaRemoteStatePort(
        objects=secure_objects,
        filed_observation_ports=filed_ports,
        authority_operation=operation,
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        browser_session_factory=browser_session_factory,
        operator_scope_ports=operator_scope_ports,
    )
    return LiveStateComposition(
        bucket_id=resolved_bucket_id,
        output_root=resolved_root,
        objects=secure_objects,
        ports=filed_ports,
        filed_data_port=filed_data_port,
        iva_remote_state_port=remote_port,
        notifications_ports=compose_notifications_ports(settings=settings),
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        browser_session_factory=browser_session_factory,
        operator_scope_ports=operator_scope_ports,
    )


class AppIvaRemoteStatePort:
    """Outer implementation of the live IVA application port."""

    def __init__(
        self,
        *,
        objects: SecureObjectRepository,
        filed_observation_ports: FiledObservationPersistencePorts,
        authority_operation: PinnedAuthorityOperation,
        certificate_secret_backend_factory: CertificateSecretBackendFactory,
        browser_session_factory: BrowserSessionFactoryPort,
        operator_scope_ports: OperatorScopePorts,
    ) -> None:
        """Bind the port to one secure backend and filed-observation bundle."""
        self._objects = objects
        self._filed_observation_ports = filed_observation_ports
        self._authority_operation = authority_operation
        self._certificate_secret_backend_factory = certificate_secret_backend_factory
        self._browser_session_factory = browser_session_factory
        self._operator_scope_ports = operator_scope_ports

    @property
    def wallet_target_url(self) -> str:
        """Return the read-only AEAT wallet endpoint."""
        return PRE303_PRESENTATION_SERVICE_URL

    @contextmanager
    def active_storage_span(self) -> Generator[None]:
        """Require the active bucket session for every storage operation."""
        bucket_id = require_active_bucket_id()
        if not active_bucket_session_serves(bucket_id):
            raise StorageValidationError(translated_message="errors.storage.runtime.not_ready")
        yield

    def persist_manifest(self, manifest: IvaRemoteStateAcquisitionManifest) -> None:
        """Persist one redacted remote-state acquisition manifest."""
        with self.active_storage_span():
            IvaRemoteStateAcquisitionManifestRepository(objects=self._objects).save(manifest)

    async def active_verified_session(
        self,
        *,
        operation: str,
        target_url: str | None,
        authority_operation: PinnedAuthorityOperation,
        effect_guard: FiledEffectGuard | None = None,
        on_session_write: SessionWriteReporter | None = None,
    ) -> tuple[AeatSession, Settings]:
        """Resolve the active authenticated AEAT session."""
        return await active_verified_session(
            certificate_secret_backend_factory=self._certificate_secret_backend_factory,
            browser_session_factory=self._browser_session_factory,
            operation=operation,
            target_url=target_url,
            operator_scope_ports=self._operator_scope_ports,
            authority_operation=authority_operation,
            effect_guard=effect_guard,
            on_session_write=on_session_write,
        )

    async def ensure_authenticated_session(
        self,
        settings: Settings,
        *,
        operation: str,
        target_url: str | None,
        authority_operation: PinnedAuthorityOperation,
        effect_guard: FiledEffectGuard | None = None,
        on_session_write: SessionWriteReporter | None = None,
    ) -> AuthenticatedAeatSessionResult:
        """Start the configured authentication flow."""
        operation_scope = nullcontext(authority_operation)
        with operation_scope as pinned_operation:
            return await ensure_live_authenticated_session(
                settings,
                certificate_secret_backend_factory=self._certificate_secret_backend_factory,
                browser_session_factory=self._browser_session_factory,
                operation=operation,
                target_url=target_url,
                operator_scope_ports=self._operator_scope_ports,
                profile_decode_context=pinned_operation.profile_decode_context(),
                authority_operation=pinned_operation,
                effect_guard=effect_guard,
                on_session_write=on_session_write,
            )

    def list_history(self, *, as_of_year: int | None) -> IvaCompensationHistoryReport:
        """List persisted IVA history and authority decisions."""
        states = IvaCompensationHistoryRepository(objects=self._objects).list_periods(
            operation=self._authority_operation
        )
        decisions = IvaWalletDecisionRepository(
            objects=self._objects, operation=self._authority_operation
        ).list_decisions()
        carry_forward = build_iva_compensation_carry_forward_report(
            states,
            as_of_year=as_of_year or today_madrid().year,
            operation=self._authority_operation,
        )
        return IvaCompensationHistoryReport(
            row_count=len(states),
            rows=tuple(_history_row(state) for state in states),
            as_of_year=carry_forward.as_of_year,
            carry_forward_lot_count=len(carry_forward.lots),
            carry_forward_lots=tuple(carry_forward_lot_row(lot) for lot in carry_forward.lots),
            unallocated_applied_amount=str(carry_forward.unallocated_applied_amount),
            authority_decision_count=len(decisions),
            authority_decisions=tuple(_decision_row(decision) for decision in decisions),
        )

    async def capture_history(
        self,
        session: AeatSession,
        *,
        settings: Settings,
        year_from: int,
        year_to: int,
        output_root: Path,
        progress_context: dict[str, object] | None,
        effect_guard: FiledEffectGuard | None = None,
        authority_operation: PinnedAuthorityOperation,
    ) -> IvaCompensationHistoryCaptureReport:
        """Capture and persist filed Modelo 303 history under optional write fences."""
        store = self._filed_observation_ports.observation_persistence
        paths: list[str] = []
        artefacts: list[str] = []
        observations: list[FiledObservationProtocol] = []
        failures: list[str] = []
        casilla_count = 0

        def persist_artefact(
            observation_key: tuple[str, int, Period, str],
            artefact: FiledDeclaracionArtefact,
            body: bytes,
        ) -> FiledDeclaracionArtefact:
            persisted = store.persist_artefact(observation_key, artefact, body)
            if not isinstance(persisted, FiledDeclaracionArtefact):
                raise LiveApplicationError(
                    translated_message="application.live.filed_observations.errors.registry_enrollment_failed",
                    context={"operation": "persist_artefact", "cause_type": type(persisted).__name__},
                )
            return persisted

        operation_scope = nullcontext(authority_operation)
        with operation_scope as operation:
            async with (
                shared_playwright(session) as playwright,
                open_declarations_register(
                    session,
                    settings=settings,
                    playwright=playwright,
                    operation=operation,
                ) as register,
            ):
                for year in range(year_to, year_from - 1, -1):
                    if progress_context is not None:
                        progress_context.update(
                            {"stage": "walk_declarations_register", "modelo": Modelo("303").value, "ejercicio": year}
                        )
                    declarations = await register.walk(modelo=Modelo("303").value, ejercicio=year)
                    for candidate in latest_declarations_by_period(declarations, authority=operation):
                        if not isinstance(candidate, ExpedientesDeclaration):
                            raise LiveApplicationError(
                                translated_message="application.live.filed_observations.errors.registry_enrollment_failed",
                                context={
                                    "operation": "filed_declaration_type",
                                    "cause_type": type(candidate).__name__,
                                },
                            )
                        declaration = candidate
                        _stage_iva_history_declaration_progress(progress_context, declaration)
                        capture_timeout = settings.cadrumo_live_iva_declaration_capture_timeout_ms / 1000
                        captured = await _capture_one_iva_history_declaration(
                            register,
                            declaration,
                            store,
                            persist_artefact,
                            capture_timeout,
                            effect_guard,
                            failures,
                            operation,
                        )
                        if captured is None:
                            continue
                        observation, manifest_path = captured
                        paths.append(capture_report_path(manifest_path, output_root=output_root))
                        artefacts.extend(
                            artefact.storage_ref
                            for artefact in observation.artefacts
                            if artefact.storage_ref is not None
                        )
                        casilla_count += len(observation.casillas)
                        observations.append(observation)
            if effect_guard is None:
                keys = persistiva_compensation_history_observations_strict(
                    tuple(observations), ports=self._filed_observation_ports, operation=authority_operation
                )
                reloaded = self.list_history(as_of_year=None)
            else:
                async with effect_guard():
                    keys = persistiva_compensation_history_observations_strict(
                        tuple(observations), ports=self._filed_observation_ports, operation=authority_operation
                    )
                    reloaded = self.list_history(as_of_year=None)
        return IvaCompensationHistoryCaptureReport(
            output_root=str(output_root),
            year_from=year_from,
            year_to=year_to,
            captured_count=len(paths),
            observation_paths=tuple(paths),
            artefact_refs=tuple(artefacts),
            casilla_count=casilla_count,
            calculation_observation_count=len(keys),
            calculation_observation_keys=tuple(keys),
            reloaded_history_count=reloaded.row_count,
            reloaded_rows=reloaded.rows,
            failed_declaration_count=len(failures),
            failed_declarations=tuple(failures),
        )

    async def capture_wallet(
        self,
        session: AeatSession,
        *,
        settings: Settings,
        target_year: int,
        target_period: Period,
        taxpayer_nif: str | None,
        output_root: Path | None,
        progress_context: dict[str, object] | None,
        effect_guard: FiledEffectGuard | None = None,
        authority_operation: PinnedAuthorityOperation,
    ) -> IvaWalletCaptureReport:
        """Capture, persist, and reconcile one IVA wallet observation."""
        if progress_context is not None:
            progress_context.update(
                {
                    "stage": "fetch_iva_compensation_wallet",
                    "target_year": target_year,
                    "target_period": target_period.registry_token,
                }
            )
        observation = await fetch_iva_compensation_wallet(
            session,
            target_year=target_year,
            target_period=target_period,
            taxpayer_nif=taxpayer_nif,
            settings=settings,
        )
        root = output_root or storage_path(StorageCategory.LIVE_STATE_IVA_WALLET, settings=settings)
        if effect_guard is not None:
            async with effect_guard():
                return persist_and_reconcile_iva_compensation_wallet(
                    observation,
                    output_root=root,
                    objects=self._objects,
                    authority_operation=authority_operation,
                )
        return persist_and_reconcile_iva_compensation_wallet(
            observation,
            output_root=root,
            objects=self._objects,
            authority_operation=authority_operation,
        )


def persist_and_reconcile_iva_compensation_wallet(
    observation: IvaCompensationWalletObservation,
    *,
    output_root: Path,
    objects: SecureObjectRepository | None = None,
    repository: CalculationObservationRepository | None = None,
    decision_repository: IvaWalletDecisionRepository | None = None,
    decided_at: datetime | None = None,
    authority_operation: PinnedAuthorityOperation,
) -> IvaWalletCaptureReport:
    """Persist, reload, reconcile, and project one wallet observation.

    Core types:
    :class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
    """
    if repository is None and objects is None:
        raise LiveApplicationError(
            translated_message="application.live.iva_wallet.errors.observation_reload_diverged",
            context={"reason": "secure_backend_required"},
        )
    resolved_repository = repository or CalculationObservationRepository(objects=objects)
    history_repository = IvaCompensationHistoryRepository(
        objects=resolved_repository.secure_object_repository,
    )
    store = FiledDeclaracionObservationStore(
        output_root,
        objects=resolved_repository.secure_object_repository,
    )
    path = store.persist_iva_wallet_observation(observation)
    reloaded = store.load_iva_wallet_observation(path)
    if reloaded != observation:
        raise LiveApplicationError(
            translated_message="application.live.iva_wallet.errors.observation_reload_diverged",
            context={
                "target_year": observation.target_year,
                "target_period": observation.target_period.registry_token,
            },
        )
    from ..application.calculations.binding_prefill import extract_modelo_303_local_iva_compensation_recurrence

    operation_scope = nullcontext(authority_operation)
    with operation_scope as operation:
        resolved_decision_repository = decision_repository or IvaWalletDecisionRepository(
            objects=resolved_repository.secure_object_repository,
            operation=operation,
        )
        snapshot = operation.snapshot(
            Modelo("303").value,
            filing_year=reloaded.target_year,
            period=reloaded.target_period.registry_token,
        )
        recurrence, prefill = extract_modelo_303_local_iva_compensation_recurrence(
            snapshot,
            repository=resolved_repository,
            iva_history_repository=history_repository,
            captured_at=decided_at,
            operation=operation,
        )
        reconciliation = reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=reloaded.taxpayer_nif,
            wallet=reloaded,
            repository=resolved_repository,
            decision_repository=resolved_decision_repository,
            decided_at=decided_at,
            local_recurrence=recurrence,
            prefill_report=prefill,
            operation=operation,
        )
        decision = reconciliation.decision
        loaded = resolved_decision_repository.load_decision(decision.taxpayer_nif, decision.target_period)
    if loaded != decision:
        raise LiveApplicationError(
            translated_message="application.live.iva_wallet.errors.decision_reload_diverged",
            context={"target_period": decision.target_period.registry_token},
        )
    return IvaWalletCaptureReport(
        taxpayer_ref=taxpayer_ref(reloaded.taxpayer_nif),
        target_year=reloaded.target_year,
        target_period=reloaded.target_period,
        observation_path=str(path),
        decision_key=iva_wallet_decision_key(decision.taxpayer_nif, decision.target_period),
        row_count=len(reloaded.rows),
        total_pending=str(reloaded.total_pending),
        selected_authority=decision.selected_authority,
        selected_amount=str(decision.selected_amount) if decision.selected_amount is not None else None,
        local_recurrence_amount=str(decision.local_recurrence_amount)
        if decision.local_recurrence_amount is not None
        else None,
        divergence=decision.divergence,
        blocked=decision.blocked,
        captured_at=reloaded.captured_at,
    )


def taxpayer_ref(value: str | None) -> str:
    """Return a redacted taxpayer identity reference."""
    token = tax_id_identity_token(value) if value is not None else ""
    return "absent" if not token else f"sha256:{sha256_hex(token.encode('utf-8'))[:12]}"


def _history_row(state: IvaCompensationPeriodState) -> IvaCompensationHistoryRow:
    return IvaCompensationHistoryRow(
        year=state.filing_year,
        period=state.period,
        provenance=state.provenance,
        register_status=state.status,
        presented_at=state.presented_at,
        prior_pending_amount=_decimal(state.prior_pending_amount),
        applied_amount=_decimal(state.applied_amount),
        pending_for_later_amount=_decimal(state.pending_for_later_amount),
        period_result_amount=_decimal(state.period_result_amount),
        final_result_amount=_decimal(state.final_result_amount),
        generated_amount=str(state.generated_amount),
        available_end_amount=str(state.available_end_amount),
    )


def carry_forward_lot_row(lot: IvaCompensationCarryForwardLot) -> IvaCompensationCarryForwardLotRow:
    """Project one persisted carry-forward lot into the live-state DTO."""
    return IvaCompensationCarryForwardLotRow(
        taxpayer_ref=taxpayer_ref(lot.taxpayer_nif),
        source_filing_year=lot.source_filing_year,
        source_period=lot.source_period,
        generated_amount=str(lot.generated_amount),
        applied_amount=str(lot.applied_amount),
        remaining_amount=str(lot.remaining_amount),
        age_years=lot.age_years,
        expiry_review_state=lot.expiry_review_state.value,
        source_observation_key=evidence_ref(lot.source_observation_key),
    )


def _decision_row(decision: IvaCompensationReconciliationDecision) -> IvaWalletAuthorityDecisionRow:
    return IvaWalletAuthorityDecisionRow(
        taxpayer_ref=taxpayer_ref(decision.taxpayer_nif),
        target_year=decision.target_year,
        target_period=decision.target_period,
        selected_authority=decision.selected_authority,
        selected_amount=_decimal(decision.selected_amount),
        wallet_amount=_decimal(decision.wallet_amount),
        local_recurrence_amount=_decimal(decision.local_recurrence_amount),
        override_amount=_decimal(decision.override_amount),
        divergence=decision.divergence,
        blocked=decision.blocked,
        stale_wallet=decision.stale_wallet,
        reason_identity=decision.reason_identity,
        operator_explanation=decision.operator_explanation,
        wallet_captured_at=decision.wallet_captured_at,
        decided_at=decision.decided_at,
        authority_sources=tuple(_authority_source_text(source) for source in decision.authority_sources),
    )


def _authority_source_text(source: IvaCompensationAuthoritySource) -> str:
    parts = [str(source.source_kind)]
    if source.source_modelo is not None:
        parts.append(f"modelo={source.source_modelo}")
    if source.source_filing_year is not None:
        parts.append(f"year={source.source_filing_year}")
    if source.source_periods:
        parts.append(f"periods={','.join(period.registry_token for period in source.source_periods)}")
    if source.amount is not None:
        parts.append(f"amount={source.amount}")
    parts.append(f"ref={evidence_ref(source.source_locator)}")
    return " ".join(parts)


def _decimal(value: object) -> str | None:
    return str(value) if value is not None else None


__all__ = [
    "AEAT_SEDE_FILED_REGISTER",
    "AppIvaRemoteStatePort",
    "FiledDataPortFactory",
    "FiledRegisterSource",
    "LiveStateComposition",
    "carry_forward_lot_row",
    "compose_filed_observation_persistence_ports",
    "compose_live_state",
    "compose_notification_document_service",
    "compose_notifications_ports",
    "persist_and_reconcile_iva_compensation_wallet",
    "taxpayer_ref",
]


async def _capture_one_iva_history_declaration(
    register: DeclaracionesRegisterSession,
    declaration: ExpedientesDeclaration,
    store: FiledObservationPersistencePort,
    persist_artefact: Callable[
        [tuple[str, int, Period, str], FiledDeclaracionArtefact, bytes], FiledDeclaracionArtefact
    ],
    capture_timeout: float,
    effect_guard: FiledEffectGuard | None,
    failures: list[str],
    operation: PinnedAuthorityOperation,
) -> tuple[FiledObservationProtocol, Path] | None:
    """Capture one declaration under the original refusal, timeout, and artefact-write fence."""
    if effect_guard is None:
        try:
            observation = await asyncio.wait_for(
                register.capture_observation(declaration, artefact_sink=persist_artefact),
                timeout=capture_timeout,
            )
        except (TimeoutError, CadrumoError, OSError) as exc:
            raise_if_aeat_session_ended(exc)
            failures.append(
                f"modelo={declaration.modelo};ejercicio={declaration.ejercicio};"
                f"period={declaration.period.registry_token};failure_type={type(exc).__name__}"
            )
            return None
        manifest_path = store.persist_observation(observation, operation=operation)
    else:
        try:
            deferred = await asyncio.wait_for(
                capture_deferred_sede_observation(register, declaration),
                timeout=capture_timeout,
            )
        except (ProfileAccessRefusedError, AutomationCustodyError, RefusalError):
            raise
        except (TimeoutError, CadrumoError, OSError) as exc:
            raise_if_aeat_session_ended(exc)
            failures.append(
                f"modelo={declaration.modelo};ejercicio={declaration.ejercicio};"
                f"period={declaration.period.registry_token};failure_type={type(exc).__name__}"
            )
            return None
        async with effect_guard():
            observation = deferred.persist_artefacts(persist_artefact)
            manifest_path = store.persist_observation(observation, operation=operation)
    return observation, manifest_path


def _stage_iva_history_declaration_progress(
    progress_context: dict[str, object] | None, declaration: ExpedientesDeclaration
) -> None:
    """Publish the current declaration immediately before its capture begins."""
    if progress_context is not None:
        progress_context.update(
            {
                "stage": "capture_declaration_observation",
                "modelo": declaration.modelo,
                "ejercicio": declaration.ejercicio,
                "period": declaration.period.registry_token,
            }
        )
