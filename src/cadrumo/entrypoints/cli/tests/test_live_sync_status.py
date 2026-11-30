"""CLI surface tests for `aeat app live sync status`: registration, rendering, refusal and correlation."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import TypedDict, cast
from uuid import UUID

import pytest
import typer
from click.testing import Result
from pydantic import BaseModel

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.registered_operation_errors import submitted_operation_error
from cadrumo_client.contracts.contracts import RefusalCode

from ....application.aeat_sync.status_operation import (
    LIVE_SYNC_STATUS_DEFINITION_ID,
    AeatSyncStatusRequest,
    AeatSyncStatusResultV1,
)
from ....application.aeat_sync.workspace import (
    AeatSyncAreaState,
    AeatSyncIvaWalletTargetV1,
    AeatSyncNotificationDocumentV1,
    AeatSyncSelectionScopeV1,
    AeatSyncStatusArea,
    AeatSyncStatusV1,
)
from ....application.aeat_sync.workspace_reader import (
    AeatSyncNotificationsCapture,
    AeatSyncStatusSources,
    read_aeat_sync_status,
)
from ....core.i18n.render import tr
from ....core.json_contract import Notice
from ....core.operations import OperationEffect, OperationTerminalCondition
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .. import app_live_sync_commands as handler
from .. import operation_profile_operation as profile_operation
from .. import operation_sync_status as bridge
from ..app_live_sync_results import SyncStatusResult
from .cli_runner import invoke_cached_cli
from .operation_bridge_support import bind_profile_submission

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_OPERATION_ID = "a" * 64
_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 10, 29, 12, 0, tzinfo=UTC)
_NOTIFICATIONS_AT = _NOW - timedelta(days=30)
_CERT = "2699101808461"


def _status() -> AeatSyncStatusV1:
    """Real judgement over synthetic captures: notifications past their horizon, the rest never brought."""
    return read_aeat_sync_status(
        observed_at=_NOW,
        sources=AeatSyncStatusSources(
            notifications=AeatSyncNotificationsCapture(captured_at=_NOTIFICATIONS_AT, unread_count=2)
        ),
        filed_declaration_years=(_YEAR,),
        iva_wallet_years=(_YEAR,),
        borrador_import_years=(_YEAR,),
        iva_wallet_target=AeatSyncIvaWalletTargetV1(filing_year=_YEAR, period="1T"),
        notification_documents=(AeatSyncNotificationDocumentV1(certificado_id=_CERT),),
        selection_scope=AeatSyncSelectionScopeV1(areas=(), filed_declaration_modelos=()),
    )


def _projection(bucket_id: str | None = None) -> AeatSyncStatusResultV1:
    return AeatSyncStatusResultV1(bucket_id=bucket_id or str(_PROFILE), status=_status())


def _context() -> typer.Context:
    return cast(typer.Context, cast(object, None))


class _Captured(TypedDict):
    command: str
    result: object
    lines: tuple[str, ...]


def _bind(
    monkeypatch: pytest.MonkeyPatch,
    projection: AeatSyncStatusResultV1,
    *,
    effect: OperationEffect = OperationEffect.NONE,
    condition: OperationTerminalCondition = OperationTerminalCondition.SUCCEEDED,
) -> tuple[list[tuple[BaseModel, dict[str, object]]], list[UUID]]:
    return bind_profile_submission(
        monkeypatch,
        projection,
        bridge=bridge,
        operation_id=_OPERATION_ID,
        profile_id=_PROFILE,
        submit_module=profile_operation,
        effect=effect,
        condition=condition,
    )


def _capture(monkeypatch: pytest.MonkeyPatch) -> list[_Captured]:
    emitted: list[_Captured] = []

    def capture(
        _ctx: typer.Context,
        *,
        command: str,
        result: object,
        lines: Iterable[str],
        notices: Sequence[Notice] | None = None,
    ) -> None:
        del notices
        emitted.append({"command": command, "result": result, "lines": tuple(lines)})

    monkeypatch.setattr(handler, "emit_envelope", capture)
    return emitted


def _invoke(args: Sequence[str]) -> Result:
    return invoke_cached_cli(["app", "live", "sync", *args])


def test_status_is_registered_under_app_live_sync() -> None:
    result = _invoke(["--help"])
    assert result.exit_code == 0, result.output
    assert "status" in result.output
    leaf = _invoke(["status", "--help"])
    assert leaf.exit_code == 0, leaf.output


def test_the_bridge_submits_the_exact_profile_request_and_returns_the_served_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submitted, bound = _bind(monkeypatch, _projection())

    read = bridge.read_sync_status_for_cli(_context())

    assert bound == [_PROFILE]
    request, options = submitted[0]
    assert request == AeatSyncStatusRequest(profile_id=_PROFILE)
    assert options["definition_id"] == LIVE_SYNC_STATUS_DEFINITION_ID
    assert options["result_type"] is AeatSyncStatusResultV1
    assert read.projection == _projection()


def test_text_renders_each_area_in_served_order_then_scope_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    _bind(monkeypatch, _projection())
    emitted = _capture(monkeypatch)

    handler.sync_status(_context())

    assert len(emitted) == 1
    assert emitted[0]["command"] == "app.live.sync.status"
    lines = emitted[0]["lines"]
    served = _status().areas
    assert lines[0] == f"bucket\t{_PROFILE}"
    assert len(served) == len(AeatSyncStatusArea)
    area_lines = lines[1 : 1 + len(served)]
    names = [line.split("\t")[0] for line in area_lines]
    assert len(set(names)) == len(served)
    assert all(name and not name.startswith("desktop.") for name in names)
    notifications = area_lines[[area.area for area in served].index(AeatSyncStatusArea.NOTIFICATIONS)]
    assert notifications.split("\t") == [
        tr("desktop.aeat_sync.area.notifications.name"),
        tr("cli.app.live.sync.status.state.possibly_stale"),
        _NOTIFICATIONS_AT.isoformat(),
        tr("cli.app.live.sync.status.freshness.out_of_date"),
    ]
    census = area_lines[[area.area for area in served].index(AeatSyncStatusArea.CENSUS)]
    assert census.split("\t") == [
        tr("desktop.aeat_sync.area.census.name"),
        tr("cli.app.live.sync.status.state.never_brought"),
        "-",
        "-",
    ]
    assert f"{tr('cli.app.live.sync.status.wallet_target')}\t{_YEAR}\t1T" in lines
    assert f"{tr('cli.app.live.sync.status.documents_pending')}\t1" in lines
    assert not any(line.startswith(tr("cli.app.live.sync.status.filed_rows")) for line in lines)


def test_json_result_is_the_served_status_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _bind(monkeypatch, _projection())
    emitted = _capture(monkeypatch)

    handler.sync_status(_context())

    result = emitted[0]["result"]
    assert isinstance(result, SyncStatusResult)
    assert result.model_dump(mode="json") == _projection().model_dump(mode="json")
    states = {area.area: area.state for area in result.status.areas}
    assert states[AeatSyncStatusArea.NOTIFICATIONS] is AeatSyncAreaState.POSSIBLY_STALE
    assert states[AeatSyncStatusArea.CENSUS] is AeatSyncAreaState.NEVER_BROUGHT


def test_a_registered_refusal_passes_through_with_its_operation_and_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> object:
        raise submitted_operation_error(
            _OPERATION_ID,
            "profile_locked",
            terminal_condition=OperationTerminalCondition.REFUSED,
            effect=OperationEffect.NONE,
        )

    monkeypatch.setattr(handler, "read_sync_status_for_cli", refuse)

    with pytest.raises(CliRefusedBoundaryError) as refused:
        handler.sync_status(_context())

    assert refused.value.context is not None
    assert refused.value.context["operation_id"] == _OPERATION_ID
    assert refused.value.context["reason"] == "profile_locked"


@pytest.mark.parametrize(
    ("bucket_id", "effect", "condition"),
    [
        ("foreign", OperationEffect.NONE, OperationTerminalCondition.SUCCEEDED),
        (None, OperationEffect.UPDATED, OperationTerminalCondition.SUCCEEDED),
        (None, OperationEffect.NONE, OperationTerminalCondition.REFUSED),
    ],
    ids=("foreign profile", "unexpected effect", "refused receipt"),
)
def test_a_result_that_disagrees_with_its_request_or_receipt_is_an_invalid_frame(
    monkeypatch: pytest.MonkeyPatch,
    bucket_id: str | None,
    effect: OperationEffect,
    condition: OperationTerminalCondition,
) -> None:
    _bind(monkeypatch, _projection(bucket_id), effect=effect, condition=condition)

    with pytest.raises(CliRefusedBoundaryError) as error:
        bridge.read_sync_status_for_cli(_context())

    assert error.value.context is not None
    assert error.value.context["operation_id"] == _OPERATION_ID
    assert error.value.context["reason"] == RefusalCode.INVALID_FRAME.value
