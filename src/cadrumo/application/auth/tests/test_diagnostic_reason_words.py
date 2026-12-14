"""A diagnostics listing says why each sign-in stopped, in the language the read names.

The rows come from real stored payloads through the real read executor and its
registered projector; only the encrypted store is an in-memory stand-in.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.owner import OperationExecutorContext
from ...state_projection_ports import StateProjectionReadPorts
from .. import read_operation
from ..auth_read_contracts import (
    AUTH_READ_OPERATION_DEFINITION_ID,
    AuthReadProjection,
    AuthReadRequest,
)
from ..certificate_secret_backend import CertificateSecretBackendFactory
from ..diagnostics import (
    AUTH_DIAGNOSTIC_EXCEPTION_REASON_PREFIX,
    AuthDiagnosticReason,
    auth_diagnostic_reason_words,
)
from ..diagnostics_ports import AuthDiagnosticPersistenceRecord
from ..operator_probe_ports import OperatorProbePorts
from ..operator_scope_ports import OperatorScopePorts
from ..read_operation import AuthReadExecutor, AuthReadPorts, project_auth_read_result

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("6bb00000-0000-4000-8000-0000000000bb")
_UNWORDED = "a-reason-a-later-build-wrote"
#: When the made-up records were kept: a fixed instant, not a filing year.
_CAPTURED = datetime.fromtimestamp(1_780_000_000, UTC)
_EXCEPTION = f"{AUTH_DIAGNOSTIC_EXCEPTION_REASON_PREFIX}PlaywrightTimeoutError"
_REASONS = (*(reason.value for reason in AuthDiagnosticReason), _EXCEPTION, _UNWORDED)


class _StoredDiagnostics:
    """Answer the listing from real diagnostic payload bytes, one per reason."""

    def list_records(self) -> tuple[AuthDiagnosticPersistenceRecord, ...]:
        return tuple(
            AuthDiagnosticPersistenceRecord(
                payload=json.dumps(
                    {
                        "diagnostic_id": f"diag-{index:03d}",
                        "reason": reason,
                        "captured_at": (_CAPTURED + timedelta(minutes=index)).isoformat(),
                        "auth_attempt": {"auth_mode": "non_qr"},
                    }
                ).encode("utf-8")
            )
            for index, reason in enumerate(_REASONS)
        )

    def load_record(self, diagnostic_id: str) -> AuthDiagnosticPersistenceRecord | None:
        raise AssertionError(f"a listing loads no single record: {diagnostic_id}")

    def save_record(self, diagnostic_id: str, payload: bytes, *, written_at: datetime) -> None:
        raise AssertionError("a listing writes nothing")


class _Recorder:
    def __init__(self) -> None:
        self.result: BaseModel | None = None

    async def phase(self, code: str) -> None:
        assert code == "auth.local-read.execute"

    async def effect(self, effect: OperationEffect) -> None:
        assert effect is OperationEffect.NONE

    async def put(self, value: BaseModel, *, written_at: object) -> str:
        del written_at
        self.result = value
        return "c" * 64


def _list(
    monkeypatch: pytest.MonkeyPatch, authority: PinnedAuthorityOperation, language: OutputLanguage | None
) -> AuthReadProjection:
    monkeypatch.setattr(read_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    ports = AuthReadPorts(
        certificate_secret_backend_factory=cast(CertificateSecretBackendFactory, object()),
        operator_probe_ports=cast(OperatorProbePorts, object()),
        operator_scope_ports=cast(OperatorScopePorts, object()),
        read_ports=cast(StateProjectionReadPorts, object()),
        diagnostics_persistence=_StoredDiagnostics(),
    )
    identity = OperationIdentity(
        operation_id="a" * 64,
        definition_id=AUTH_READ_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
    )
    recorder = _Recorder()
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(identity=identity, events=recorder, operands=recorder, authority_operation=authority),
    )
    request = OperationRequest[AuthReadRequest](
        definition_id=AUTH_READ_OPERATION_DEFINITION_ID,
        subject_ref=identity.subject_ref,
        payload=AuthReadRequest(profile_id=_PROFILE, kind="diagnostics_list", output_language=language),
    )
    asyncio.run(AuthReadExecutor(lambda _profile, _operation: ports).execute(request, context))
    assert recorder.result is not None
    receipt = OperationTerminalReceipt(
        identity=identity,
        revision=1,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        settled_at=_CAPTURED + timedelta(days=1),
        result_ref="c" * 64,
    )
    projection = project_auth_read_result(recorder.result, receipt)
    assert isinstance(projection, AuthReadProjection)
    return projection


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_each_known_reason_is_served_in_the_read_language_and_an_unknown_one_keeps_its_token(
    monkeypatch: pytest.MonkeyPatch, authority_operation: PinnedAuthorityOperation, language: OutputLanguage
) -> None:
    rows = _list(monkeypatch, authority_operation, language).diagnostics_rows
    assert rows is not None
    by_reason = {row.reason: row for row in rows}
    assert set(by_reason) == set(_REASONS)
    for reason in AuthDiagnosticReason:
        row = by_reason[reason.value]
        assert row.reason_words_language is language
        assert row.reason_words == auth_diagnostic_reason_words(reason.value, language)
        assert row.reason_words is not None
        assert row.reason_words.strip() != ""
        assert not row.reason_words.startswith("application.")
    exception_row = by_reason[_EXCEPTION]
    assert exception_row.reason_words == tr(
        "application.auth.diagnostics.reason.fresh_login_exception",
        locale=language.value,
        error="PlaywrightTimeoutError",
    )
    assert "PlaywrightTimeoutError" in (exception_row.reason_words or "")
    assert by_reason[_UNWORDED].reason_words is None
    assert by_reason[_UNWORDED].reason_words_language is None


def test_every_known_reason_has_distinct_words_in_every_language() -> None:
    for language in OutputLanguage:
        words = [auth_diagnostic_reason_words(reason.value, language) for reason in AuthDiagnosticReason]
        assert None not in words
        assert len(set(words)) == len(words)


def test_a_listing_without_a_language_serves_the_tokens_alone(
    monkeypatch: pytest.MonkeyPatch, authority_operation: PinnedAuthorityOperation
) -> None:
    rows = _list(monkeypatch, authority_operation, None).diagnostics_rows
    assert rows is not None and len(rows) == len(_REASONS)
    assert all(row.reason_words is None and row.reason_words_language is None for row in rows)


def test_a_language_belongs_only_to_a_diagnostics_listing() -> None:
    with pytest.raises(ValidationError):
        AuthReadRequest(profile_id=_PROFILE, kind="status", output_language=OutputLanguage.EN)
    assert AuthReadRequest(profile_id=_PROFILE, kind="diagnostics_list", output_language=OutputLanguage.HU)
