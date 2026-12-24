"""A session fills its own profile into a request that names none, and the runtime still refuses another one.

Each session is admitted the way it is in use: with the key given at launch,
by the person's decision on an attended connection, or by the door. What the
adapter submits is then decided by the registered operation's own request
model and access resolver, the code the runtime decides it with. The native
transport and the stored sign-in are doubles.
"""

from __future__ import annotations

import json
from contextlib import AbstractContextManager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn, cast
from uuid import UUID, uuid4

import pytest

from cadrumo.application.operations.access_resolution import OperationAccessContext, resolve_operation_access
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1, OperationRegistry
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.operations import (
    USER_PROFILE_OPERATION_DEFINITIONS,
    build_user_profile_operation_registrations,
)
from cadrumo.application.user_profile.view_operation import PROFILE_VIEW_OPERATION_DEFINITION_ID
from cadrumo.core.config import Settings, override_settings
from cadrumo.core.operations import OperationFrontendProjection, profile_operation_subject
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability
from cadrumo_client.contracts.operation_access import OperationRun, OperationSubmit
from cadrumo_client.contracts.profile_access import ProfileStatus
from cadrumo_client.contracts.profile_selection import ActiveProfileReply
from cadrumo_client.contracts.sign_in import SignInPresence
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from .. import runtime_adapter as mcp_runtime
from .. import runtime_admission as mcp_admission
from ..runtime_adapter import RuntimeMcpAdapter
from ..runtime_admission import McpAdmission
from ..server import build_server
from .admitted_lease import AdmittedLease, admitted_access_status
from .session import connected_server_and_client_session

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_VIEW = PROFILE_VIEW_OPERATION_DEFINITION_ID
_ADMISSIONS = pytest.mark.parametrize("admission", list(McpAdmission))


class _DecidingConnection(AdmittedLease):
    """An admitted connection that decides each submission with the operation's own request model and resolver."""

    def __init__(self, profile_id: UUID) -> None:
        super().__init__(profile_id)
        self.accepted: list[dict[str, Any]] = []
        self.registry = OperationRegistry(
            definitions=USER_PROFILE_OPERATION_DEFINITIONS,
            public_registrations=build_user_profile_operation_registrations(USER_PROFILE_OPERATION_DEFINITIONS),
        )
        self._status = admitted_access_status(
            profile_id, self.session_id, expires_at=now() + timedelta(minutes=5), operations=frozenset({_VIEW})
        )

    def subscribe_attendance_answers(self, receive: object) -> Any:
        return lambda: None

    def request_attendance(self) -> ProfileStatus:
        """Answer as the runtime does once the person has approved this connection."""
        return ProfileStatus(
            request_id=uuid4(), runtime_boot_id=uuid4(), connection_id=uuid4(), status=self.status().status
        )

    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        assert deadline > 0
        return self.registry.describe_public_definition(definition_id)

    def operation(self, submission: object, *, deadline: float) -> NoReturn:
        assert deadline > 0 and isinstance(submission, OperationSubmit | OperationRun)
        payload = self.registry.lookup(submission.definition_id).request_type.model_validate_json(
            submission.payload_json
        )
        try:
            resolve_operation_access(
                registry=self.registry,
                request=OperationRequest(
                    definition_id=submission.definition_id, subject_ref=submission.subject_ref, payload=payload
                ),
                context=OperationAccessContext(
                    profile_id=self.profile_id,
                    destination_id=uuid4(),
                    action=AccessAction.SUBMIT,
                    frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
                    contract=self.registry.lookup_public_contract(submission.definition_id),
                    published_authority=Availability.AVAILABLE,
                ),
            )
        except ProfileAccessRefusedError as refused:
            raise FrontendRefusedError(refused.reason.value) from None
        self.accepted.append({"subject_ref": submission.subject_ref, **json.loads(submission.payload_json)})
        raise TimeoutError("nothing runs behind this connection")


def _selected(root: Path, profile_id: UUID) -> AbstractContextManager[Settings]:
    return override_settings(
        cadrumo_storage_root=root, cadrumo_active_profile=str(profile_id), cadrumo_output_language="en"
    )


async def _adapter(
    admission: McpAdmission, connection: _DecidingConnection, monkeypatch: pytest.MonkeyPatch
) -> RuntimeMcpAdapter:
    """An adapter that will hold ``connection`` as a session of exactly this kind."""
    profile_id, client = connection.profile_id, cast(FrontendClient, connection)

    async def opened(**_options: object) -> FrontendClient:
        return client

    if admission is McpAdmission.DOOR:
        return RuntimeMcpAdapter(profile_id=profile_id, client=client, door=True)
    if admission is McpAdmission.KEY:
        monkeypatch.setattr(mcp_runtime, "open_installed_credential_client", opened)
        adapter = RuntimeMcpAdapter(profile_id=profile_id, client=None)
        await adapter.bootstrap_reference(uuid4())
        return adapter
    monkeypatch.setattr(mcp_runtime, "open_installed_client", opened)
    selection = ActiveProfileReply(
        request_id=uuid4(),
        runtime_boot_id=uuid4(),
        connection_id=uuid4(),
        selected_profile_id=profile_id,
        signed_in_profile_id=None,
        presence=SignInPresence.ABSENT,
    )
    monkeypatch.setattr(mcp_admission, "runtime_active_profile", lambda: selection)
    # Started as the agent's own server is: no key, and no profile named.
    return RuntimeMcpAdapter(profile_id=None, client=None, requests_attendance=True)


async def _called(
    admission: McpAdmission, connection: _DecidingConnection, monkeypatch: pytest.MonkeyPatch, tool: str, **args: object
) -> SimpleNamespace:
    adapter = await _adapter(admission, connection, monkeypatch)
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            result = await sdk.call_tool(tool, args)
            assert adapter.admission is admission
    finally:
        await adapter.close()
    assert isinstance(result.structured_content, dict)
    return SimpleNamespace(is_error=result.is_error, reply=result.structured_content)


@pytest.mark.anyio
@_ADMISSIONS
async def test_a_request_that_names_no_profile_is_submitted_for_the_sessions_own(
    admission: McpAdmission, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = _DecidingConnection(uuid4())
    with _selected(tmp_path, connection.profile_id):
        called = await _called(
            admission, connection, monkeypatch, "execute", definition_id=_VIEW, payload={"page_kind": "facts"}
        )

    assert connection.accepted == [
        {
            "subject_ref": profile_operation_subject(str(connection.profile_id)),
            "page_kind": "facts",
            "profile_id": str(connection.profile_id),
        }
    ]
    assert called.reply["outcome"] == "unresolved"


@pytest.mark.anyio
@_ADMISSIONS
async def test_a_request_that_names_another_profile_is_passed_on_and_refused(
    admission: McpAdmission, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, other = _DecidingConnection(uuid4()), uuid4()
    with _selected(tmp_path, connection.profile_id):
        called = await _called(
            admission,
            connection,
            monkeypatch,
            "execute",
            definition_id=_VIEW,
            payload={"page_kind": "facts", "profile_id": str(other)},
        )

    assert connection.accepted == []
    assert called.is_error is True
    assert (called.reply["outcome"], called.reply["code"]) == ("refused", AccessDenialCode.PROFILE_MISMATCH.value)


@pytest.mark.anyio
@_ADMISSIONS
async def test_the_described_request_asks_no_session_for_its_profile(
    admission: McpAdmission, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = _DecidingConnection(uuid4())
    registered = connection.registry.describe_public_definition(_VIEW).request_json_schema["required"]
    with _selected(tmp_path, connection.profile_id):
        called = await _called(admission, connection, monkeypatch, "describe", definition_id=_VIEW)

    assert isinstance(registered, list) and "profile_id" in registered
    shown = called.reply["description"]["request_json_schema"]
    assert "profile_id" not in shown.get("required", [])
    # The words fit every session: an attended one holds no key.
    assert "one profile" in shown["properties"]["profile_id"]["description"]
    assert "key" not in shown["properties"]["profile_id"]["description"]
