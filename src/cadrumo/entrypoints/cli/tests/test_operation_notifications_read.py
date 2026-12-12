"""Registered local notification reads preserve exact scope and CLI output."""

from __future__ import annotations

from datetime import UTC, date, datetime
from functools import partial
from typing import cast
from uuid import UUID

import pytest
import typer
from pydantic import BaseModel

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.contracts.contracts import RefusalCode

from ....application.live.notification_ports import NotificationType
from ....application.live.notifications_read_operation import (
    NOTIFICATIONS_LATEST_DEFINITION_ID,
    NOTIFICATIONS_LIST_DEFINITION_ID,
    NOTIFICATIONS_SHOW_DEFINITION_ID,
    NotificationRowPublicV1,
    NotificationsLatestPublicResultV1,
    NotificationsLatestRequest,
    NotificationsListPublicResultV1,
    NotificationsListRequest,
    NotificationsShowPublicResultV1,
    NotificationsShowRequest,
    NotificationsSnapshotSummaryPublicV1,
)
from ....application.operations.page_contract import PAGE_LIMIT_DEFAULT
from ....core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from .. import operation_notifications_read as bridge
from .. import operation_profile_operation as profile_operation
from .operation_bridge_support import bind_profile_submission

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_OPERATION_ID = "a" * 64
_CAPTURED_AT = datetime(2025, 3, 6, 7, 8, tzinfo=UTC)
_SOURCE_URL = "https://sede.example/notifications"


def _list_projection() -> NotificationsListPublicResultV1:
    return NotificationsListPublicResultV1(
        bucket_id=str(_PROFILE),
        total=1,
        next_cursor=None,
        items=(
            NotificationsSnapshotSummaryPublicV1(
                snapshot_id="2" * 64,
                captured_at=_CAPTURED_AT,
                row_count=1,
            ),
        ),
    )


def _show_projection() -> NotificationsShowPublicResultV1:
    return NotificationsShowPublicResultV1(
        bucket_id=str(_PROFILE),
        snapshot_id="2" * 64,
        captured_at=_CAPTURED_AT,
        source_url=_SOURCE_URL,
        row_count=1,
        rows=(
            NotificationRowPublicV1(
                certificado_id="1234567890",
                tipo=NotificationType.NOTIFICACION,
                concepto="Synthetic notification",
                titular_nif="X0001500M",
                titular_nombre="Synthetic taxpayer",
                destinatario_nif="X0001500M",
                destinatario_nombre="Synthetic taxpayer",
                fecha_emision=date(2025, 3, 6),
                fecha_notificacion=None,
                modo_notificacion=None,
                leida=False,
                source_url="https://sede.example/notification/1234567890",
                mode="read",
            ),
        ),
    )


def _latest_projection() -> NotificationsLatestPublicResultV1:
    return NotificationsLatestPublicResultV1(
        bucket_id=str(_PROFILE),
        snapshot_id="2" * 64,
        captured_at=_CAPTURED_AT,
        source_url=_SOURCE_URL,
        row_count=1,
    )


_bind = partial(
    bind_profile_submission,
    bridge=bridge,
    operation_id=_OPERATION_ID,
    profile_id=_PROFILE,
    submit_module=profile_operation,
    effect=OperationEffect.NONE,
)


def _context() -> typer.Context:
    return cast(typer.Context, cast(object, None))


def test_list_show_latest_submit_exact_profile_and_validate_public_results(monkeypatch: pytest.MonkeyPatch) -> None:
    projections = {
        NOTIFICATIONS_LIST_DEFINITION_ID: _list_projection(),
        NOTIFICATIONS_SHOW_DEFINITION_ID: _show_projection(),
        NOTIFICATIONS_LATEST_DEFINITION_ID: _latest_projection(),
    }
    submitted, bound_profiles = _bind(monkeypatch, projections)

    listed = bridge.read_notifications_list_for_cli(_context())
    shown = bridge.read_notifications_show_for_cli(_context(), snapshot_id="22")
    latest = bridge.read_notifications_latest_for_cli(_context())

    assert bound_profiles == [_PROFILE, _PROFILE, _PROFILE]
    assert (
        listed.completion.operation_id
        == shown.completion.operation_id
        == latest.completion.operation_id
        == _OPERATION_ID
    )
    assert [request for request, _ in submitted] == [
        NotificationsListRequest(profile_id=_PROFILE),
        NotificationsShowRequest(profile_id=_PROFILE, snapshot_id="22"),
        NotificationsLatestRequest(profile_id=_PROFILE),
    ]
    for (_request, options), definition_id, result_type in zip(
        submitted,
        (
            NOTIFICATIONS_LIST_DEFINITION_ID,
            NOTIFICATIONS_SHOW_DEFINITION_ID,
            NOTIFICATIONS_LATEST_DEFINITION_ID,
        ),
        (
            NotificationsListPublicResultV1,
            NotificationsShowPublicResultV1,
            NotificationsLatestPublicResultV1,
        ),
        strict=True,
    ):
        assert options["definition_id"] == definition_id
        assert options["subject_ref"] == profile_operation_subject(str(_PROFILE))
        assert options["result_type"] is result_type
        assert options["request_version"] == options["result_version"] == 1

    assert listed.projection == _list_projection()
    assert shown.projection == _show_projection()
    assert latest.projection == _latest_projection()


@pytest.mark.parametrize(
    ("definition_id", "projection_name", "update", "snapshot_prefix", "effect", "condition", "refusal"),
    [
        (
            NOTIFICATIONS_LIST_DEFINITION_ID,
            "list",
            {"bucket_id": "foreign"},
            None,
            OperationEffect.NONE,
            OperationTerminalCondition.SUCCEEDED,
            None,
        ),
        (
            NOTIFICATIONS_LIST_DEFINITION_ID,
            "list",
            {"items": _list_projection().items * (PAGE_LIMIT_DEFAULT + 1)},
            None,
            OperationEffect.NONE,
            OperationTerminalCondition.SUCCEEDED,
            None,
        ),
        (
            NOTIFICATIONS_SHOW_DEFINITION_ID,
            "show",
            {"bucket_id": "foreign"},
            "22",
            OperationEffect.NONE,
            OperationTerminalCondition.SUCCEEDED,
            None,
        ),
        (
            NOTIFICATIONS_SHOW_DEFINITION_ID,
            "show",
            {"snapshot_id": "3" * 64},
            "22",
            OperationEffect.NONE,
            OperationTerminalCondition.SUCCEEDED,
            None,
        ),
        (
            NOTIFICATIONS_SHOW_DEFINITION_ID,
            "show",
            {"row_count": 0},
            "22",
            OperationEffect.NONE,
            OperationTerminalCondition.SUCCEEDED,
            None,
        ),
        (
            NOTIFICATIONS_LATEST_DEFINITION_ID,
            "latest",
            {"bucket_id": "foreign"},
            None,
            OperationEffect.NONE,
            OperationTerminalCondition.SUCCEEDED,
            None,
        ),
        (
            NOTIFICATIONS_LIST_DEFINITION_ID,
            "list",
            {},
            None,
            OperationEffect.UPDATED,
            OperationTerminalCondition.SUCCEEDED,
            None,
        ),
        (
            NOTIFICATIONS_LIST_DEFINITION_ID,
            "list",
            {},
            None,
            OperationEffect.NONE,
            OperationTerminalCondition.REFUSED,
            None,
        ),
        (
            NOTIFICATIONS_LIST_DEFINITION_ID,
            "list",
            {},
            None,
            OperationEffect.NONE,
            OperationTerminalCondition.SUCCEEDED,
            RefusalCode.UNAVAILABLE.value,
        ),
    ],
)
def test_scope_or_receipt_mismatch_is_a_correlated_invalid_frame(
    monkeypatch: pytest.MonkeyPatch,
    definition_id: str,
    projection_name: str,
    update: dict[str, object],
    snapshot_prefix: str | None,
    effect: OperationEffect,
    condition: OperationTerminalCondition,
    refusal: str | None,
) -> None:
    projections: dict[str, BaseModel] = {
        NOTIFICATIONS_LIST_DEFINITION_ID: _list_projection(),
        NOTIFICATIONS_SHOW_DEFINITION_ID: _show_projection(),
        NOTIFICATIONS_LATEST_DEFINITION_ID: _latest_projection(),
    }
    if update:
        projection = projections[definition_id]
        projections[definition_id] = projection.model_copy(update=update)
    _bind(
        monkeypatch,
        projections,
        effect=effect,
        condition=condition,
        refusal_code=refusal,
    )

    with pytest.raises(CliRefusedBoundaryError) as error:
        if projection_name == "list":
            bridge.read_notifications_list_for_cli(_context())
        elif projection_name == "show":
            bridge.read_notifications_show_for_cli(_context(), snapshot_id=cast(str, snapshot_prefix))
        else:
            bridge.read_notifications_latest_for_cli(_context())

    assert error.value.context is not None
    assert error.value.context["operation_id"] == _OPERATION_ID
    assert error.value.context["reason"] == RefusalCode.INVALID_FRAME.value
