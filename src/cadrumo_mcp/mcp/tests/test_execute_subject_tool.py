"""The MCP server states each operation's subject form and derives the subject on execute."""

from __future__ import annotations

from typing import Any, NoReturn, cast, override
from uuid import UUID, uuid4

import pytest

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.auth.read_operation import build_auth_read_definition, build_auth_read_registration
from cadrumo.application.modelo.revision_operation_access import compose_modelo_revision_access
from cadrumo.application.modelo.revision_snapshot_operation import (
    MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID,
    build_modelo_work_revision_snapshot_definition,
    build_modelo_work_revision_snapshot_registration,
)
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.workflow.run_read_operation import (
    WORKFLOW_RUN_READ_OPERATION_DEFINITION_ID,
    build_workflow_run_read_definition,
    build_workflow_run_read_registration,
)
from cadrumo_client.contracts.operation_access import OperationRun, OperationSubmit
from cadrumo_client.transport.frontend_client import FrontendClient

from ..runtime_adapter import RuntimeMcpAdapter
from ..server import build_server
from .session import connected_server_and_client_session
from .test_operation_search_tool import AdmittedClient

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

RUN_ID = "a" * 16
_REVISION_ID = "b" * 64
_WORK_UNIT_ID = "c" * 64

_PROFILE_FORM = {"kind": "profile", "payload_path": [], "literal": None}
_RUN_FORM = {"kind": "payload_field", "payload_path": ["run_id"], "literal": None}
_STORED_FORM = {"kind": "stored_work_unit", "payload_path": ["calculation_revision_id"], "literal": None}
_FORMS = {
    AUTH_READ_OPERATION_DEFINITION_ID: _PROFILE_FORM,
    MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID: _STORED_FORM,
    WORKFLOW_RUN_READ_OPERATION_DEFINITION_ID: _RUN_FORM,
}


def _unused_ports(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("no executor or resolver runs behind a transport that never answers")


def _registry() -> OperationRegistry:
    """Compose the real contracts of one operation of each form a client meets."""
    auth = build_auth_read_definition(_unused_ports)
    snapshot = build_modelo_work_revision_snapshot_definition(_unused_ports)
    run = build_workflow_run_read_definition(_unused_ports)
    return OperationRegistry(
        definitions=(auth, snapshot, run),
        public_registrations=(
            build_auth_read_registration(auth),
            build_modelo_work_revision_snapshot_registration(
                snapshot, access_resolver=compose_modelo_revision_access(_unused_ports)
            ),
            build_workflow_run_read_registration(run, _unused_ports),
        ),
    )


class RecordingClient(AdmittedClient):
    """The admitted lease, keeping each submission it is handed before its transport times out."""

    def __init__(self, profile_id: UUID) -> None:
        super().__init__(profile_id, _registry())
        self.submitted: list[OperationSubmit | OperationRun] = []

    @override
    def operation(self, request: object, *, deadline: float) -> NoReturn:
        if isinstance(request, OperationSubmit | OperationRun):
            self.submitted.append(request)
        super().operation(request, deadline=deadline)


async def execute(client: RecordingClient, arguments: dict[str, Any]) -> dict[str, Any]:
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        return await adapter.call("execute", arguments)
    finally:
        await adapter.close()


def run_payload(profile_id: UUID) -> dict[str, object]:
    return {"profile_id": str(profile_id), "run_id": RUN_ID}


def snapshot_payload(profile_id: UUID) -> dict[str, object]:
    return {"profile_id": str(profile_id), "calculation_revision_id": _REVISION_ID}


@pytest.mark.anyio
async def test_describe_and_search_state_the_subject_form_of_every_operation() -> None:
    client = RecordingClient(uuid4())
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        found = await adapter.call("search", {})
        described = {
            definition_id: await adapter.call("describe", {"definition_id": definition_id}) for definition_id in _FORMS
        }
    finally:
        await adapter.close()

    rows = cast("list[dict[str, object]]", found["operations"])
    # A search row says what kind of thing the operation acts on; where it is read from is in the contract.
    assert {str(row["definition_id"]): row["subject_kind"] for row in rows} == {
        definition_id: form["kind"] for definition_id, form in _FORMS.items()
    }
    for definition_id, form in _FORMS.items():
        description = cast("dict[str, dict[str, object]]", described[definition_id]["description"])
        assert description["contract"]["subject_reference"] == form, definition_id


@pytest.mark.anyio
async def test_execute_without_a_subject_submits_the_admitted_profile_for_a_profile_operation() -> None:
    profile_id = UUID("5aa00000-0000-4000-8000-0000000000aa")
    client = RecordingClient(profile_id)

    result = await execute(client, {"definition_id": AUTH_READ_OPERATION_DEFINITION_ID, "payload": {"kind": "status"}})

    assert result["outcome"] == "unresolved"
    assert [item.subject_ref for item in client.submitted] == ["profile:5aa00000-0000-4000-8000-0000000000aa"]


@pytest.mark.anyio
async def test_execute_without_a_subject_submits_the_payload_field_the_contract_names() -> None:
    client = RecordingClient(uuid4())

    result = await execute(
        client,
        {"definition_id": WORKFLOW_RUN_READ_OPERATION_DEFINITION_ID, "payload": run_payload(client.profile_id)},
    )

    assert result["outcome"] == "unresolved"
    assert [item.subject_ref for item in client.submitted] == [RUN_ID]


@pytest.mark.anyio
async def test_execute_accepts_a_supplied_subject_that_is_the_declared_one() -> None:
    client = RecordingClient(uuid4())

    result = await execute(
        client,
        {
            "definition_id": WORKFLOW_RUN_READ_OPERATION_DEFINITION_ID,
            "subject_ref": RUN_ID,
            "payload": run_payload(client.profile_id),
        },
    )

    assert result["outcome"] == "unresolved"
    assert [item.subject_ref for item in client.submitted] == [RUN_ID]


@pytest.mark.anyio
async def test_execute_refuses_a_subject_that_contradicts_a_profile_operation_before_submitting() -> None:
    client = RecordingClient(uuid4())

    result = await execute(
        client,
        {
            "definition_id": AUTH_READ_OPERATION_DEFINITION_ID,
            "subject_ref": str(client.profile_id),
            "payload": {"kind": "status"},
        },
    )

    assert result == {
        "outcome": "refused",
        "code": "invalid_request",
        "message": (
            "subject_ref does not match this operation's subject, which is the admitted profile; "
            "leave subject_ref out and it is derived"
        ),
    }
    assert client.submitted == []


@pytest.mark.anyio
async def test_execute_refuses_a_subject_that_contradicts_the_payload_field_before_submitting() -> None:
    client = RecordingClient(uuid4())

    result = await execute(
        client,
        {
            "definition_id": WORKFLOW_RUN_READ_OPERATION_DEFINITION_ID,
            "subject_ref": f"profile:{client.profile_id}",
            "payload": run_payload(client.profile_id),
        },
    )

    assert result == {
        "outcome": "refused",
        "code": "invalid_request",
        "message": (
            "subject_ref does not match this operation's subject, which is payload field run_id; "
            "leave subject_ref out and it is derived"
        ),
    }
    assert client.submitted == []


@pytest.mark.anyio
async def test_execute_refuses_a_payload_without_the_field_its_subject_is_read_from() -> None:
    client = RecordingClient(uuid4())

    result = await execute(
        client,
        {
            "definition_id": WORKFLOW_RUN_READ_OPERATION_DEFINITION_ID,
            "subject_ref": RUN_ID,
            "payload": {"profile_id": str(client.profile_id), "run": RUN_ID},
        },
    )

    assert (result["outcome"], result["code"], result["message"]) == (
        "refused",
        "invalid_request",
        "payload does not carry run_id, which is this operation's subject",
    )
    # The other fields that would refuse the next call are named with it, and the whole payload is written out.
    assert [(fault["location"], fault["type"]) for fault in result["faults"]] == [
        (["run_id"], "missing"),
        (["run"], "extra_forbidden"),
    ]
    assert result["signature"] == "run_id: str, expected_period?: object"
    assert client.submitted == []


@pytest.mark.anyio
async def test_execute_refuses_a_stored_work_unit_operation_without_a_subject_and_names_the_key_field() -> None:
    client = RecordingClient(uuid4())
    arguments: dict[str, Any] = {
        "definition_id": MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID,
        "payload": snapshot_payload(client.profile_id),
    }
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            refused = await sdk.call_tool("execute", arguments)
    finally:
        await adapter.close()

    assert refused.is_error is True
    assert refused.structured_content == {
        "outcome": "refused",
        "code": "invalid_request",
        "message": (
            "subject_ref is required: it is the work unit that owns the record named by "
            "payload field calculation_revision_id"
        ),
    }
    assert client.submitted == []


@pytest.mark.anyio
async def test_execute_passes_on_the_work_unit_a_client_supplies_for_a_stored_record() -> None:
    client = RecordingClient(uuid4())

    result = await execute(
        client,
        {
            "definition_id": MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID,
            "subject_ref": _WORK_UNIT_ID,
            "payload": snapshot_payload(client.profile_id),
        },
    )

    assert result["outcome"] == "unresolved"
    assert [item.subject_ref for item in client.submitted] == [_WORK_UNIT_ID]
