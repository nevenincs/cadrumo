"""CLI surface tests for `aeat app live notifications {list, view, document}`."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import TypedDict, cast
from uuid import UUID

import pytest
import typer
from click.testing import Result
from pydantic import ValidationError

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import submitted_operation_error

from ....application.live.notification_document_capture_operation import NotificationDocumentCapturePublicResultV1
from ....application.live.notification_document_read_operation import (
    NotificationDocumentHistoryEntryPublicV1,
    NotificationDocumentHistoryPublicResultV1,
    NotificationDocumentViewPublicResultV1,
)
from ....core.json_contract import Notice
from ....core.operations import OperationEffect, OperationTerminalCondition
from ....tests.aeat_literal_fixtures import NOTIFICATION_DETALLE_SEDE_URL_FIXTURE
from .. import app_live_notifications_commands as handler
from .. import operation_notification_document_capture as capture_bridge
from .. import operation_notification_document_read as bridge
from ..app_live_notifications_results import (
    NotificationDocumentHistoryResult,
    NotificationDocumentPullResult,
    NotificationDocumentViewResult,
)
from .cli_runner import invoke_cached_cli

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _invoke_notifications(args: Sequence[str]) -> Result:
    return invoke_cached_cli(["app", "live", "notifications", *args])


def test_notification_snapshot_payloads_refuse_malformed_identity_time_url_and_count() -> None:
    """Notification transport preserves the persisted snapshot's strict fields."""

    from ..app_live_notifications_results import NotificationsCaptureResult, NotificationSnapshotListingPayload

    instant = datetime(2026, 8, 1, tzinfo=UTC)
    with pytest.raises(ValidationError):
        NotificationSnapshotListingPayload(snapshot_id="bad", captured_at=instant, row_count=0)
    with pytest.raises(ValidationError):
        NotificationSnapshotListingPayload(snapshot_id="a" * 64, captured_at="not-a-timestamp", row_count=0)
    with pytest.raises(ValidationError):
        NotificationSnapshotListingPayload(snapshot_id="a" * 64, captured_at=instant, row_count=-1)
    with pytest.raises(ValidationError, match="source_url"):
        NotificationsCaptureResult(
            bucket_id="00000000-0000-4000-8000-000000000000",
            snapshot_id="a" * 64,
            captured_at=instant,
            persisted_at=instant,
            row_count=0,
            source_url="",
            documents_stored=0,
            documents_already_held=0,
            documents_not_read=0,
            documents_failed=[],
            listed_at_aeat=0,
        )


# ── Notification document leaves ───────────────────────────────────────────
#
# The registered operation and encrypted-service tests cover custody. These
# handler tests inject its typed public result so the CLI projection can be
# checked without trying to share in-process storage with a profile worker.

_CERT = "2699101808461"
_CERT2 = "2699101808462"
_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_OPERATION_ID = "a" * 64
_DETAIL_URL = f"{NOTIFICATION_DETALLE_SEDE_URL_FIXTURE}?ncc=2699101808461"


def _view_projection() -> NotificationDocumentViewPublicResultV1:
    return NotificationDocumentViewPublicResultV1(
        bucket_id=str(_PROFILE),
        certificado_id=_CERT,
        attachment_id="d" * 64,
        document_sha256="d" * 64,
        byte_size=123,
        source_url=_DETAIL_URL,
        fetched_at=datetime(2025, 3, 6, 7, 8, tzinfo=UTC),
        mode="read",
    )


def _history_projection(*, count: int = 2) -> NotificationDocumentHistoryPublicResultV1:
    rows = (
        NotificationDocumentHistoryEntryPublicV1(
            certificado_id=_CERT,
            fetched_at=datetime(2025, 3, 6, 7, 8, tzinfo=UTC),
            byte_size=123,
            document_sha256="d" * 64,
        ),
        NotificationDocumentHistoryEntryPublicV1(
            certificado_id=_CERT2,
            fetched_at=datetime(2025, 3, 5, 7, 8, tzinfo=UTC),
            byte_size=123,
            document_sha256="d" * 64,
        ),
    )
    return NotificationDocumentHistoryPublicResultV1(
        bucket_id=str(_PROFILE),
        count=count,
        documents=rows[:count],
    )


def _view_read(projection: NotificationDocumentViewPublicResultV1) -> bridge.NotificationDocumentViewRead:
    completion = RegisteredOperationCompletion(
        operation_id=_OPERATION_ID,
        projection=projection,
        effect=OperationEffect.NONE,
    )
    return bridge.NotificationDocumentViewRead(completion=completion, projection=projection)


def _history_read(
    projection: NotificationDocumentHistoryPublicResultV1,
) -> bridge.NotificationDocumentHistoryRead:
    completion = RegisteredOperationCompletion(
        operation_id=_OPERATION_ID,
        projection=projection,
        effect=OperationEffect.NONE,
    )
    return bridge.NotificationDocumentHistoryRead(completion=completion, projection=projection)


def _context() -> typer.Context:
    return cast(typer.Context, cast(object, None))


class _CapturedEnvelope(TypedDict):
    result: object
    lines: tuple[str, ...]
    notices: tuple[Notice, ...]


def _capture_envelope(monkeypatch: pytest.MonkeyPatch) -> list[_CapturedEnvelope]:
    envelopes: list[_CapturedEnvelope] = []

    def capture(
        _ctx: typer.Context,
        *,
        command: str,
        result: object,
        lines: Iterable[str],
        notices: Sequence[Notice] | None = None,
    ) -> None:
        del command
        envelopes.append({"result": result, "lines": tuple(lines), "notices": tuple(notices or ())})

    monkeypatch.setattr(handler, "active_bucket_id_or_refuse", lambda: str(_PROFILE))
    monkeypatch.setattr(handler, "emit_envelope", capture)
    return envelopes


def test_document_subgroup_offers_only_the_contract_named_verbs() -> None:
    """The fetch verb is ``pull``; no capture/fetch/refresh/sync/download alias exists."""
    result = _invoke_notifications(["document", "--help"])
    assert result.exit_code == 0, result.output
    assert "pull" in result.output
    assert "view" in result.output
    assert "history" in result.output
    for forbidden in ("capture", "refresh", "fetch", "download", "sync"):
        assert forbidden not in result.output, forbidden


def test_document_view_reads_registered_projection_without_aeat_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registered local read renders its typed result without auth preflight."""
    envelopes = _capture_envelope(monkeypatch)
    monkeypatch.setattr(
        handler, "read_notification_document_view_for_cli", lambda *_args, **_kwargs: _view_read(_view_projection())
    )
    monkeypatch.setattr(handler, "emit_live_auth_preflight", lambda *_args: pytest.fail("view invoked auth preflight"))

    handler.notifications_document_view(_context(), _CERT)

    assert len(envelopes) == 1
    result = envelopes[0]["result"]
    assert isinstance(result, NotificationDocumentViewResult)
    assert result.certificado_id == _CERT
    assert result.document_sha256 == result.attachment_id
    assert envelopes[0]["notices"] == ()
    assert "auth_preflight" not in envelopes[0]["lines"]


def test_document_view_refuses_a_certificado_that_is_not_in_custody(monkeypatch: pytest.MonkeyPatch) -> None:
    """A registered not-found refusal remains correlated at the CLI boundary."""

    def refuse(*_args: object, **_kwargs: object) -> bridge.NotificationDocumentViewRead:
        raise submitted_operation_error(
            _OPERATION_ID,
            "notification_document_not_found",
            terminal_condition=OperationTerminalCondition.REFUSED,
            effect=OperationEffect.NONE,
        )

    monkeypatch.setattr(handler, "active_bucket_id_or_refuse", lambda: str(_PROFILE))
    monkeypatch.setattr(handler, "read_notification_document_view_for_cli", refuse)

    with pytest.raises(CliRefusedBoundaryError) as refused:
        handler.notifications_document_view(_context(), "9999999999999")

    assert refused.value.context is not None
    assert refused.value.context["operation_id"] == _OPERATION_ID
    assert refused.value.context["reason"] == "notification_document_not_found"


def test_document_pull_preserves_comparecencia_and_already_in_custody_notices(monkeypatch: pytest.MonkeyPatch) -> None:
    projection = NotificationDocumentCapturePublicResultV1(
        bucket_id=str(_PROFILE),
        certificado_id=_CERT,
        attachment_id="d" * 64,
        document_sha256="d" * 64,
        byte_size=123,
        source_url=_DETAIL_URL,
        fetched_at=datetime(2025, 3, 6, 7, 8, tzinfo=UTC),
        mode="read",
        already_in_custody=True,
    )
    completion = RegisteredOperationCompletion(
        operation_id=_OPERATION_ID,
        projection=projection,
        effect=OperationEffect.NONE,
    )
    captured = capture_bridge.NotificationDocumentCapture(completion=completion, projection=projection)
    envelopes = _capture_envelope(monkeypatch)
    monkeypatch.setattr(handler, "emit_live_auth_preflight", lambda *_args: None)
    monkeypatch.setattr(handler, "capture_notification_document_for_cli", lambda *_args, **_kwargs: captured)

    handler.notifications_document_pull(_context(), _CERT)

    assert len(envelopes) == 1
    emitted = envelopes[0]
    result = emitted["result"]
    assert isinstance(result, NotificationDocumentPullResult)
    assert result.already_in_custody is True
    assert result.certificado_id == _CERT
    assert "already_in_custody\tTrue" in emitted["lines"]
    notices = emitted["notices"]
    by_code = {notice.code: notice for notice in notices}
    assert set(by_code) == {
        "live.notifications.document.comparecencia_guarded",
        "live.notifications.document.already_in_custody",
    }
    assert by_code["live.notifications.document.comparecencia_guarded"].context == {
        "certificado_id": _CERT,
        "comparecencia_performed": "false",
    }
    assert by_code["live.notifications.document.already_in_custody"].context == {
        "certificado_id": _CERT,
        "document_sha256": "d" * 64,
        "fetched_at": "2025-03-06T07:08:00+00:00",
    }
    assert any(line.startswith("notice\tlive.notifications.document.already_in_custody\t") for line in emitted["lines"])


def test_document_history_lists_the_stored_documents_without_a_total(monkeypatch: pytest.MonkeyPatch) -> None:
    envelopes = _capture_envelope(monkeypatch)
    monkeypatch.setattr(
        handler,
        "read_notification_document_history_for_cli",
        lambda *_args, **_kwargs: _history_read(_history_projection()),
    )

    handler.notifications_document_history(_context())

    assert len(envelopes) == 1
    emitted = envelopes[0]
    result = emitted["result"]
    assert isinstance(result, NotificationDocumentHistoryResult)
    assert result.count == 2
    assert {row.certificado_id for row in result.documents} == {_CERT, _CERT2}
    dumped = result.model_dump(mode="json")
    assert not any("total" in key.casefold() or "balance" in key.casefold() for key in dumped)
    assert emitted["notices"] == ()
    assert f"document_sha256\t{'d' * 64}" in emitted["lines"]


def test_an_empty_document_history_lists_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    envelopes = _capture_envelope(monkeypatch)
    monkeypatch.setattr(
        handler,
        "read_notification_document_history_for_cli",
        lambda *_args, **_kwargs: _history_read(_history_projection(count=0)),
    )

    handler.notifications_document_history(_context())

    assert len(envelopes) == 1
    emitted = envelopes[0]
    result = emitted["result"]
    assert isinstance(result, NotificationDocumentHistoryResult)
    assert result.documents == []
