"""The notification snapshot list serves the encrypted store in pages: every row once, newest first, under writes."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.profile.snapshots import SecureSnapshotRepository
from cadrumo.adapters.persistence.storage.secure_object_namespaces import LIVE_NOTIFICATIONS_SNAPSHOT_NAMESPACE
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.live.errors import LiveApplicationInputError
from cadrumo.application.live.notification_ports import (
    NotificationDocumentsProtocol,
    NotificationSnapshotQueryProtocol,
    NotificationsPorts,
    NotificationType,
    RemoteNotification,
)
from cadrumo.application.live.notifications import (
    NotificationsSnapshotNotFoundError,
    PersistedNotificationsSnapshot,
    notifications_snapshot_object_key,
)
from cadrumo.application.live.notifications_read_operation import (
    NOTIFICATIONS_LIST_DEFINITION_ID,
    NotificationsListPublicResultV1,
    NotificationsListRequest,
    build_notifications_list_definition,
    build_notifications_list_registration,
)
from cadrumo.application.operations.frontend_requests import OperationResultProjectionSuccessV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.page_contract import PAGE_LIMIT_DEFAULT, encode_page_cursor
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.operations import OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .supervised_operation_rig import build_supervised_operation, run_to_terminal, settle_and_project

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_NOW = datetime(filing_year_envelope().horizon, 8, 24, 20, tzinfo=UTC)
_STORED = PAGE_LIMIT_DEFAULT + 7


class _NeverQuery:
    async def fetch(self, session: object, *, settings: object) -> object:
        del session, settings
        raise AssertionError("a local notifications snapshot read must not query AEAT")


def _snapshot(*, bucket_id: str, index: int) -> PersistedNotificationsSnapshot:
    captured_at = _NOW + timedelta(minutes=index)
    row = RemoteNotification(
        certificado_id=f"{index:010d}",
        tipo=NotificationType.NOTIFICACION,
        concepto="Notificación sintética",
        titular_nif="X0001500M",
        titular_nombre="Titular sintético",
        destinatario_nif="X0001500M",
        destinatario_nombre="Titular sintético",
        fecha_emision=captured_at.date(),
        fecha_notificacion=None,
        modo_notificacion=None,
        leida=False,
        source_url="https://sede.example/notification",
        mode="read",
    )
    return PersistedNotificationsSnapshot(
        snapshot_id=f"{index:064x}",
        bucket_id=bucket_id,
        captured_at=captured_at,
        source_url="https://sede.example/notifications",
        authenticated_identity="X0001500M",
        rows=(row,),
        persisted_at=captured_at + timedelta(seconds=1),
    )


def _repository(profile: Any) -> SecureSnapshotRepository[PersistedNotificationsSnapshot]:
    return SecureSnapshotRepository(
        bucket_id=profile.bucket_id,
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
        objects=profile.repository,
    )


def test_pages_serve_every_stored_snapshot_once_newest_first_and_refuse_a_foreign_or_altered_cursor(
    tmp_path: Any,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile, bundled_indexed_authority().operation() as authority:
        profile_id = UUID(profile.bucket_id)
        profile.repository.adopt_row_layout()
        repository = _repository(profile)
        stored = [_snapshot(bucket_id=profile.bucket_id, index=index) for index in range(_STORED)]
        for snapshot in stored:
            repository.save(snapshot)

        definition = build_notifications_list_definition(
            lambda: NotificationsPorts(
                snapshot_query=cast(NotificationSnapshotQueryProtocol, _NeverQuery()),
                snapshot_repository_factory=lambda _bucket_id: repository,
                documents=cast(NotificationDocumentsProtocol, object()),
            )
        )
        registry = OperationRegistry(
            definitions=(definition,), public_registrations=(build_notifications_list_registration(definition),)
        )
        rig = build_supervised_operation(
            tmp_path=tmp_path, objects=profile.repository, authority=authority, registry=registry, now=_NOW
        )

        def request(cursor: str | None) -> OperationRequest[NotificationsListRequest]:
            return OperationRequest(
                definition_id=NOTIFICATIONS_LIST_DEFINITION_ID,
                subject_ref=profile_operation_subject(profile.bucket_id),
                payload=NotificationsListRequest(profile_id=profile_id, cursor=cursor),
            )

        def page(cursor: str | None, operation_id: str) -> NotificationsListPublicResultV1:
            _terminal, projected = asyncio.run(
                settle_and_project(
                    rig.supervisor,
                    rig.result_service,
                    registry,
                    request(cursor),
                    NotificationsListPublicResultV1,
                    operation_id=operation_id,
                )
            )
            assert isinstance(projected, OperationResultProjectionSuccessV1)
            assert isinstance(projected.projection, NotificationsListPublicResultV1)
            return projected.projection

        def refusal(cursor: str, operation_id: str) -> str | None:
            submitted = asyncio.run(rig.supervisor.submit(request(cursor), operation_id=operation_id))
            terminal = asyncio.run(run_to_terminal(rig.supervisor, submitted))
            assert terminal.terminal_condition is OperationTerminalCondition.REFUSED
            assert terminal.terminal_receipt is not None
            return terminal.terminal_receipt.refusal_ref

        first = page(None, "3" * 64)
        assert first.next_cursor is not None
        assert first.total == _STORED

        # A capture and a rewrite of a served snapshot land between the pages.
        repository.save(_snapshot(bucket_id=profile.bucket_id, index=_STORED))
        repository.save(stored[_STORED - 1])

        second = page(first.next_cursor, "4" * 64)
        assert second.next_cursor is None
        assert second.total == _STORED + 1

        tampered = first.next_cursor[:-1] + ("0" if first.next_cursor[-1] != "0" else "1")
        foreign = encode_page_cursor((10,), operation="live.expedientes.list", profile_id=profile_id)
        tampered_code = refusal(tampered, "5" * 64)
        foreign_code = refusal(foreign, "6" * 64)

    served = [item.snapshot_id for item in (*first.items, *second.items)]
    assert len(first.items) == PAGE_LIMIT_DEFAULT
    assert served == [snapshot.snapshot_id for snapshot in reversed(stored)]
    assert tampered_code == foreign_code == "REFUSED_PAGE_CURSOR"
