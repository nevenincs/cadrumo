"""The agent may start the profile's AEAT sign-in, never enter its secrets, and follows the served setup step."""

from __future__ import annotations

from typing import Any, NoReturn, cast, override
from uuid import UUID

import pytest

from cadrumo.application.auth.auth_read_contracts import AuthReadProjection
from cadrumo.application.auth.certificate_secret_backend import CertificateSecretBackendFactory
from cadrumo.application.auth.credential_operations import AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID
from cadrumo.application.auth.operation_definitions import (
    AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID,
    AuthOperationPorts,
    build_auth_operation_definitions,
    build_auth_operation_registrations,
)
from cadrumo.application.auth.operator_probe_ports import OperatorProbePorts
from cadrumo.application.auth.operator_results import AuthLoginPreconditionError
from cadrumo.application.auth.operator_scope_ports import OperatorScopePorts
from cadrumo.application.auth.protocols import BrowserSessionFactoryPort
from cadrumo.application.auth.sessions import (
    AuthProfileIdentityMismatchError,
    AuthSessionUnavailableError,
    ClaveCredentialsIncompleteError,
)
from cadrumo.application.auth.setup_handoff import auth_setup_handoff
from cadrumo.application.auth.sync_readiness import AuthSyncReadiness, AuthSyncRequirement
from cadrumo.application.operations.error_detail import build_operation_error_detail
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.operation_access import OperationRun, OperationSubmit
from cadrumo_client.transport.frontend_client import FrontendClient

from ..protocol_contract import public_value
from ..runtime_adapter import RuntimeMcpAdapter, aeat_setup_step_notice
from ..served_words import McpNotice
from .notices import default_notice
from .test_operation_search_tool import AdmittedClient

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")


def _registry() -> OperationRegistry:
    """Compose the real authentication contracts."""
    definitions = build_auth_operation_definitions(
        ports=AuthOperationPorts(
            # No executor runs behind a transport that never answers, so no port is reached.
            certificate_secret_backend_factory=cast(CertificateSecretBackendFactory, object()),
            browser_session_factory=cast(BrowserSessionFactoryPort, object()),
            operator_probe_ports=cast(OperatorProbePorts, object()),
            operator_scope_ports=cast(OperatorScopePorts, object()),
        )
    )
    return OperationRegistry(
        definitions=definitions, public_registrations=build_auth_operation_registrations(definitions)
    )


class _RecordingClient(AdmittedClient):
    """The admitted lease, keeping each submission it is handed before its transport times out."""

    def __init__(self) -> None:
        super().__init__(_PROFILE, _registry())
        self.submitted: list[OperationSubmit | OperationRun] = []

    @override
    def operation(self, request: object, *, deadline: float) -> NoReturn:
        if isinstance(request, OperationSubmit | OperationRun):
            self.submitted.append(request)
        super().operation(request, deadline=deadline)


async def _execute(client: _RecordingClient, arguments: dict[str, Any]) -> dict[str, Any]:
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        return await adapter.call("execute", arguments)
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_the_agent_submits_aeat_session_acquisition_for_its_own_profile() -> None:
    client = _RecordingClient()

    result = await _execute(client, {"definition_id": AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID, "payload": {}})

    # Submitted, not refused as the person's act; the synthetic transport leaves its outcome unknown.
    assert result["outcome"] == "unresolved"
    assert result.get("code") != AccessDenialCode.PERSON_ACT_REQUIRED.value
    assert [(item.definition_id, item.subject_ref, item.payload_json) for item in client.submitted] == [
        (AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID, f"profile:{_PROFILE}", "{}")
    ]


@pytest.mark.anyio
async def test_saving_an_access_secret_is_refused_before_submission_and_points_to_the_setup_read() -> None:
    client = _RecordingClient()

    result = await _execute(
        client, {"definition_id": AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID, "payload": {"provider": "certificate"}}
    )

    assert result["outcome"] == "refused"
    assert result["code"] == AccessDenialCode.PERSON_ACT_REQUIRED.value
    assert client.submitted == []
    assert result["next_call"]["arguments"]["definition_id"] == "auth.local-read"
    assert result["next_call"]["arguments"]["payload"] == {"profile_id": str(_PROFILE), "kind": "setup"}


_COMPLETE = AuthSyncReadiness(
    provider="certificate",
    ready=True,
    requirements=(AuthSyncRequirement(field="auth.provider", satisfied=True, reason="auth_method_required"),),
)
_INCOMPLETE = AuthSyncReadiness(
    provider="certificate",
    requirements=(
        AuthSyncRequirement(
            field="auth.certificate.passphrase", satisfied=False, reason="auth_method_required", secret=True
        ),
    ),
)


def _setup_result(readiness: AuthSyncReadiness, *, session_valid: bool) -> dict[str, Any]:
    """The ``result`` reply of a settled setup read, as the runtime releases its registered projection."""
    projection = AuthReadProjection(
        profile_id=_PROFILE,
        kind="setup",
        sync_readiness=readiness,
        aeat_session_valid=session_valid,
        setup=auth_setup_handoff(readiness, aeat_session_valid=session_valid),
    )
    return {"outcome": "reply", "document": {"outcome": "success", "projection": public_value(projection)}}


def test_a_sign_in_step_offers_exactly_the_operation_the_handoff_names() -> None:
    reply = _setup_result(_COMPLETE, session_valid=False)

    assert aeat_setup_step_notice("result", reply) is McpNotice.AEAT_SIGN_IN_REMEDY
    assert reply["next_call"] == {
        "tool": "execute",
        "arguments": {"definition_id": AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID, "payload": {}, "wait_seconds": 2},
    }


def test_a_configure_step_sends_the_agent_to_the_person_and_offers_no_call() -> None:
    reply = _setup_result(_INCOMPLETE, session_valid=False)

    assert aeat_setup_step_notice("result", reply) is McpNotice.AEAT_ACCESS_SETUP_REMEDY
    assert "next_call" not in reply
    assert reply["document"]["projection"]["setup"]["url"] == "cadrumo://view/profile/aeat-access"


def test_a_valid_session_adds_nothing() -> None:
    reply = _setup_result(_COMPLETE, session_valid=True)
    before = dict(reply)

    assert aeat_setup_step_notice("result", reply) is None
    assert reply == before


def test_an_inline_completion_of_execute_carries_the_same_hint() -> None:
    completed = _setup_result(_COMPLETE, session_valid=False)
    reply: dict[str, Any] = {"outcome": "submitted", "completion": completed}

    assert aeat_setup_step_notice("execute", reply) is McpNotice.AEAT_SIGN_IN_REMEDY

    assert reply["next_call"]["arguments"]["definition_id"] == AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID
    other: dict[str, Any] = {"outcome": "reply", "document": {"outcome": "success", "projection": {"kind": "status"}}}
    assert aeat_setup_step_notice("result", other) is None
    assert "next_call" not in other


def _stopped_result(error: BaseException) -> dict[str, Any]:
    """The ``result`` reply of an acquisition that stopped on ``error``, with its recorded public detail."""
    detail = build_operation_error_detail(error)
    assert detail is not None
    return {
        "outcome": "reply",
        "document": {"outcome": "refused", "code": "operation_not_successful"},
        "code": "operation_not_successful",
        "error_detail": public_value(detail),
    }


_STORED_ACCESS_ERRORS = [
    ClaveCredentialsIncompleteError(translated_message="application.auth.sessions.errors.clave_identity_missing"),
    ClaveCredentialsIncompleteError(translated_message="application.auth.sessions.errors.clave_contraste_missing"),
    AuthLoginPreconditionError(translated_message="application.auth.operator.errors.provider_not_configured"),
    AuthLoginPreconditionError(translated_message="application.auth.operator.login.refused_certificate_path_unset"),
    AuthLoginPreconditionError(
        translated_message="application.auth.operator.login.refused_certificate_file_missing",
        context={"path": "/synthetic/holder.p12"},
    ),
    AuthLoginPreconditionError(translated_message="application.auth.operator.login.refused_clave_movil_identity_unset"),
    AuthProfileIdentityMismatchError(translated_message="application.auth.sessions.errors.profile_tax_id_missing"),
    AuthProfileIdentityMismatchError(
        translated_message="application.auth.sessions.errors.clave_identity_profile_mismatch"
    ),
]


async def _settle(name: str, reply: dict[str, Any]) -> dict[str, Any]:
    client = _RecordingClient()
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        return await adapter._settled(name, {}, reply)
    finally:
        await adapter.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error", _STORED_ACCESS_ERRORS, ids=lambda error: str(error.translated_message).rsplit(".")[-1]
)
async def test_an_acquisition_stopped_on_stored_access_points_to_the_setup_read(error: BaseException) -> None:
    for name, reply in (
        ("result", _stopped_result(error)),
        ("execute", {"outcome": "submitted", "completion": _stopped_result(error)}),
    ):
        settled = await _settle(name, reply)

        assert settled["remedy"] == default_notice(McpNotice.PERSON_ACT_REMEDY)
        assert settled["next_call"] == {
            "tool": "execute",
            "arguments": {
                "definition_id": "auth.local-read",
                "payload": {"profile_id": str(_PROFILE), "kind": "setup"},
                "wait_seconds": 2,
            },
        }


@pytest.mark.anyio
async def test_a_stop_no_access_edit_fixes_gets_no_setup_read() -> None:
    session_mismatch = AuthProfileIdentityMismatchError(
        translated_message="application.auth.sessions.errors.session_identity_profile_mismatch"
    )
    unavailable = AuthSessionUnavailableError(translated_message="application.auth.sessions.errors.no_session")
    for error in (session_mismatch, unavailable):
        settled = await _settle("result", _stopped_result(error))
        assert "next_call" not in settled
