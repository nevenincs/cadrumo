"""Bind the AEAT sync status read to one profile's encrypted stored captures.

Core type: :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.

Capture readers share the exact profile's
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`,
opened lazily when a stored capture is requested.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import date
from functools import cache, wraps
from typing import TYPE_CHECKING
from uuid import UUID

from ..adapters.persistence.profile.filed_register_ledger import FiledRegisterLedgerRepository
from ..application.aeat_sync.status_operation import AeatSyncStatusPorts
from ..application.persistence_errors import PersistenceDegradationError
from ..domain.calculations.registry.form_codes import form_for_role

if TYPE_CHECKING:
    from ..adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
    from ..core.config import Settings
    from ..domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..domain.user_profile.values import UserProfileRecord


def degrade_storage_failure[**P, R](operation: str, read: Callable[P, R]) -> Callable[P, R]:
    """Translate a reader's genuine data-unavailable storage failure into the application's persistence degradation.

    Only a repository failure, a missing blob or an unusable keychain leaves one area unavailable. A sealed
    profile session and every integrity failure (containment, row identity, blob digest, decryption, envelope)
    keep their own meaning and propagate, so a sealed session refuses the read and corruption never reads as an outage.
    """
    from ..adapters.persistence.storage.errors import BlobNotFoundError, KeyringUnavailableError, RepositoryError

    @wraps(read)
    def translated(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return read(*args, **kwargs)
        except (RepositoryError, BlobNotFoundError, KeyringUnavailableError) as exc:
            raise PersistenceDegradationError(operation) from exc

    return translated


def compose_aeat_sync_status_ports(
    settings: Settings, bucket_id: str, operation: PinnedAuthorityOperation
) -> AeatSyncStatusPorts:
    """Bind one reader per stored capture to the exact profile, opening each store only when read."""
    from ..adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..application.live.borrador_100 import Borrador100SnapshotService
    from ..application.live.notifications import NotificationsService
    from ..application.live.snapshot_base import SnapshotLifecycleState
    from ..application.live.verify import VerifyService
    from ..application.user_profile.profile_record_repository import ProfileRecordRepository
    from ..application.user_profile.projections import record_to_path_values
    from ..application.workbench_generation_calendar import declared_tax_id
    from ..core.sync_surface import SyncSurface
    from .adapter_composition_ports import build_borrador_100_snapshot_repository
    from .calendar_evidence_composition import compose_calendar_aeat_reader
    from .censal_readback_composition import read_stored_censal_observation
    from .live_state_composition import compose_notifications_ports
    from .operation_composition_inputs import verify_persistence

    @cache
    def objects() -> SecureObjectRepository:
        return secure_object_repository_for_bucket(bucket_id)

    @cache
    def profile_record() -> UserProfileRecord:
        return ProfileRecordRepository.for_current_session(
            bucket_id, profile_decode_context=operation.profile_decode_context()
        ).load(bucket_id)

    def profile_tax_id() -> str | None:
        return declared_tax_id(record_to_path_values(profile_record()))

    def auth_provider():
        from ..application.auth.preferences import profile_auth_provider

        return profile_auth_provider(record_to_path_values(profile_record()))

    def taxpayer_profile(as_of: date):
        from ..application.live.iva_wallet_target import wallet_taxpayer_profile

        return wallet_taxpayer_profile(profile_record(), operation=operation, as_of=as_of)

    def latest_expedientes():
        from ..application.live.expedientes import ExpedientesService
        from .adapter_composition_work_ports import build_expedientes_ports

        return ExpedientesService(ports=build_expedientes_ports(bucket_id=bucket_id)).latest(bucket_id=bucket_id)

    def held_notification_documents() -> frozenset[str]:
        from .live_state_composition import compose_notification_document_service

        service = compose_notification_document_service(settings=settings)
        return frozenset(record.certificado_id for record in service.list_documents(bucket_id=bucket_id))

    def filed_attempt():
        from ..adapters.persistence.profile.sync_runs import SyncRunRecordRepository
        from ..application.aeat_sync.workspace_reader import AeatSyncAreaAttempt

        runs = [
            record
            for record in SyncRunRecordRepository(objects=objects()).iter_records()
            if record.surface is SyncSurface.FILED_DECLARATIONS
        ]
        latest = max(runs, key=lambda record: record.completed_at, default=None)
        return None if latest is None else AeatSyncAreaAttempt(latest.completed_at, latest.succeeded)

    def iva_wallet_captured_at():
        # The page brings this area with the Modelo 303 history capture, which
        # stores filed 303 observations and no wallet observation, so both
        # stores date the area.
        from ..adapters.outbound.aeat.sede.observation_store import (
            FiledDeclaracionObservationRepository,
            IvaCompensationWalletObservationRepository,
        )

        wallet = (
            observation.captured_at
            for observation in IvaCompensationWalletObservationRepository(objects=objects()).iter_records()
        )
        history = (
            artefact.captured_at
            for observation in FiledDeclaracionObservationRepository(objects=objects()).iter_records()
            if observation.modelo == form_for_role("iva.periodic", authority=operation)
            for artefact in observation.artefacts
        )
        return max((*wallet, *history), default=None)

    def filings():
        return tuple(
            ModeloRecordCatalogueRepository(bucket_id=bucket_id)
            .load_revisioned(operation=operation)[0]
            .records.values()
        )

    def drafts():
        from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository

        return tuple(WorkUnitCatalogueRepository(bucket_id=bucket_id, objects=objects()).load().values())

    def latest_notifications():
        return NotificationsService(ports=compose_notifications_ports(settings=settings)).latest(bucket_id=bucket_id)

    def borrador_snapshots():
        repository = build_borrador_100_snapshot_repository(bucket_id=bucket_id)
        return Borrador100SnapshotService(bucket_id=bucket_id, repository=repository).read_snapshots(
            state=SnapshotLifecycleState.ACTIVE, operation=operation
        )

    def filed_register_pairs() -> frozenset[tuple[str, int]]:
        ledger = FiledRegisterLedgerRepository(objects=objects()).load()
        return frozenset(stored.answer.pair for stored in ledger.answers)

    def verify_observations(nif: str):
        service = VerifyService(persistence=verify_persistence(settings, bucket_id))
        return service.list_observations(bucket_id=bucket_id, nif=nif)

    return AeatSyncStatusPorts(
        profile_tax_id=degrade_storage_failure("aeat_sync_status_profile_tax_id", profile_tax_id),
        filings=degrade_storage_failure("aeat_sync_status_filings", filings),
        drafts=degrade_storage_failure("aeat_sync_status_drafts", drafts),
        census_observation=degrade_storage_failure(
            "aeat_sync_status_census", lambda: asyncio.run(read_stored_censal_observation(UUID(bucket_id)))
        ),
        calendar_aeat_reader=degrade_storage_failure(
            "aeat_sync_status_calendar_evidence", compose_calendar_aeat_reader(operation)
        ),
        filed_attempt=degrade_storage_failure("aeat_sync_status_filed_attempt", filed_attempt),
        latest_notifications=degrade_storage_failure("aeat_sync_status_notifications", latest_notifications),
        iva_wallet_captured_at=degrade_storage_failure("aeat_sync_status_iva_wallet", iva_wallet_captured_at),
        borrador_snapshots=degrade_storage_failure("aeat_sync_status_borrador_snapshots", borrador_snapshots),
        verify_observations=degrade_storage_failure("aeat_sync_status_verify_observations", verify_observations),
        latest_expedientes=degrade_storage_failure("aeat_sync_status_expedientes", latest_expedientes),
        held_notification_documents=degrade_storage_failure(
            "aeat_sync_status_notification_documents", held_notification_documents
        ),
        filed_register_pairs=degrade_storage_failure("aeat_sync_status_filed_register_pairs", filed_register_pairs),
        auth_provider=degrade_storage_failure("aeat_sync_status_auth_provider", auth_provider),
        taxpayer_profile=degrade_storage_failure("aeat_sync_status_taxpayer_profile", taxpayer_profile),
    )


__all__ = ["compose_aeat_sync_status_ports", "degrade_storage_failure"]
