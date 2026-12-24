"""The MCP adapter follows the person's sign-in, and never offers the agent the person's own acts.

A sign-in the person holds is followed only when that person approves the
exact connection.

With no stored sign-in and no configured key, the agent's server has one more
way in: it asks the person holding a live sign-in to the same profile, and the
person's approval admits that connection and nothing else. The ask carries no
secret. The adapter, the installed clients, the native transport, the runtime,
its attendance broker, the session authority and the profile worker are real;
the native login, the keychain and the wall clock are ports held by the test,
and the MCP SDK uses its memory transport.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from cadrumo.adapters.persistence.storage.custody.tests.enrollment_support import PROFILE_INPUT
from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.operations.person_acts import declared_persons_acts
from cadrumo.application.user_profile.profile_operation_contracts import PROFILE_BUNDLE_EXPORT_OPERATION_DEFINITION_ID
from cadrumo.application.user_profile.view_operation import PROFILE_VIEW_OPERATION_DEFINITION_ID
from cadrumo.core.auth_provider import AuthProviderKind, ClaveMovilRoute
from cadrumo.core.config import override_settings
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo.core.i18n.render import output_language
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo_client.contracts.access_refusals import AccessDenialCode, ProfileAccessStatus
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.installed_client import open_installed_client
from cadrumo_mcp.mcp.protocol_contract import sign_in_remedy_notice
from cadrumo_mcp.mcp.runtime_adapter import RuntimeMcpAdapter
from cadrumo_mcp.mcp.runtime_admission import McpAdmission
from cadrumo_mcp.mcp.served_words import McpNotice, notice
from cadrumo_mcp.mcp.server import build_server
from cadrumo_mcp.mcp.tests.agent_key_reads import edit_profile_and_read_back, tool_document
from cadrumo_mcp.mcp.tests.session import connected_server_and_client_session
from cadrumo_runtime.host.frontend.tui.profile.manager_client import ProfileManagerClientComposition
from cadrumo_runtime.host.tests.stored_sign_in_runtime import StoredSignInRuntime, stored_sign_in_runtime

from ..proof_support import ProcessIdentity
from .attended_mcp_support import attended_status, holding_person, review_attendance

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows worker and protected pipes"),
    pytest.mark.usefixtures("authority_operation"),
]


def _sign_in_remedy(code: str, facts: Mapping[str, Any] | None = None) -> str | None:
    """The remedy a connection nothing admits words for ``code``, in the settings default a fresh session serves."""
    which = sign_in_remedy_notice(code, facts)
    return None if which is None else notice(which, output_language())


_PROFILE_CALL: tuple[str, dict[str, object]] = ("search", {"family": AUTH_READ_OPERATION_DEFINITION_ID})
"""A read of the profile's own operations, answered only under a session."""
_FULL_STATUS: dict[str, object] = {"detail": "full"}
"""The status call answered with how the session was admitted and the runtime's own status document."""
_PAGE = 50
"""A page small enough that reading its contracts stays well inside one call's budget."""
_SWEEPS = 2.0
"""Seconds that span several of the runtime's lease sweeps, which run at most twice a second."""


def _adapter() -> RuntimeMcpAdapter:
    """An adapter started with no credential reference and no profile named."""
    return RuntimeMcpAdapter(profile_id=None, client=None, requests_attendance=True)


async def _holding(
    runtime: StoredSignInRuntime, frontend: OperationFrontendProjection = OperationFrontendProjection.CLI
) -> FrontendClient:
    """The person signs in at the command line, keeps no stored sign-in, and holds it for attendance."""
    holder = await open_installed_client(profile_id=runtime.profile_id, frontend=frontend)
    await asyncio.to_thread(holder.login_password, bytearray(PROFILE_INPUT.encode()), timeout=120)
    await asyncio.to_thread(holder.attendance_inventory)
    return holder


def _decide_first_ask(holder: FrontendClient, *, approve: bool) -> None:
    """Wait for the agent's ask to reach the person, then decide it as the person."""
    identity = ProcessIdentity.capture(os.getpid())
    deadline = time.monotonic() + 60
    while review_attendance(holder, identity, approve=approve) is None:
        assert time.monotonic() < deadline, "the exact native agent ask never reached the person"
        time.sleep(0.05)


async def _status_while_deciding(
    sdk: Any, holder: FrontendClient, *, approve: bool, tool: str = "status", arguments: dict[str, object] | None = None
) -> Any:
    deciding = asyncio.create_task(asyncio.to_thread(_decide_first_ask, holder, approve=approve))
    try:
        return await sdk.call_tool(tool, _FULL_STATUS if arguments is None else arguments)
    finally:
        await deciding


async def _every_listed_operation(sdk: Any) -> list[dict[str, Any]]:
    """Page an unfiltered search to its end, as an agent discovering what it may do would."""
    rows: list[dict[str, Any]] = []
    args: dict[str, Any] = {"limit": _PAGE}
    while True:
        page = await sdk.call_tool("search", args)
        assert page.is_error is False, page.structured_content
        assert page.structured_content["outcome"] == "found"
        rows.extend(page.structured_content["operations"])
        if "next_cursor" not in page.structured_content:
            return rows
        args = {"limit": _PAGE, "cursor": page.structured_content["next_cursor"]}


async def _discovery_offers_no_persons_act(sdk: Any) -> None:
    """Search lists the session's operations without the person's acts; describing one is refused, typed."""
    listed = {row["definition_id"]: row for row in await _every_listed_operation(sdk)}
    assert AUTH_READ_OPERATION_DEFINITION_ID in listed
    assert not declared_persons_acts() & listed.keys()
    assert PROFILE_BUNDLE_EXPORT_OPERATION_DEFINITION_ID not in listed
    assert not [identity for identity, row in listed.items() if row["ephemeral_secret_required"]]
    for persons_act in (PROFILE_BUNDLE_EXPORT_OPERATION_DEFINITION_ID, "user-profile.automation-inventory"):
        described = await sdk.call_tool("describe", {"definition_id": persons_act})
        assert described.is_error is True
        assert described.structured_content == {
            "outcome": "refused",
            "code": "person_act_required",
            "remedy": notice(McpNotice.PERSON_ACT_REMEDY, output_language()),
        }, persons_act


@pytest.mark.anyio
async def test_a_person_reviewed_attended_session_searches_every_operation_but_the_persons_acts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        holder = holding_person(runtime)
        adapter = _adapter()
        try:
            await attended_status(runtime, holder, adapter)
            async with connected_server_and_client_session(build_server(adapter)) as sdk:
                await _discovery_offers_no_persons_act(sdk)
                assert adapter.admission is McpAdmission.ATTENDED
        finally:
            try:
                await adapter.close()
            finally:
                await asyncio.to_thread(holder.close)


@pytest.mark.anyio
async def test_an_approved_attended_connection_reads_the_profile_with_no_stored_sign_in_or_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch, signed_in=False) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        holder = await _holding(runtime)
        try:
            assert runtime.stored_sign_in() is None
            persons_session = holder.session_id
            # As on a Windows logon that holds no credentials: the automation store cannot be reached.
            # An attended session answers to the person's session, not to that store.
            runtime.enrollment.native.unavailable = True
            adapter = _adapter()
            try:
                async with connected_server_and_client_session(build_server(adapter)) as sdk:
                    status = await _status_while_deciding(sdk, holder, approve=True)
                    private = await sdk.call_tool(*_PROFILE_CALL)
                    assert adapter.admission is McpAdmission.ATTENDED
                    await asyncio.sleep(_SWEEPS)
                    swept = await sdk.call_tool("status", _FULL_STATUS)
                    await _discovery_offers_no_persons_act(sdk)
            finally:
                await adapter.close()
        finally:
            await asyncio.to_thread(holder.close)

        assert status.is_error is False
        reply = status.structured_content
        assert reply["outcome"] == "status" and reply["session"] == McpAdmission.ATTENDED.value, reply
        admitted = ProfileAccessStatus.model_validate_json(canonical_json_bytes(reply["status"]))
        assert admitted.profile_id == runtime.profile_id and admitted.denial is None
        assert admitted.session_id is not None and admitted.session_id != persons_session
        # The lease sweeps that ran while the automation store was unavailable left the attended session in place.
        assert swept.structured_content["session"] == McpAdmission.ATTENDED.value, swept.structured_content
        assert swept.structured_content["status"]["session_id"] == str(admitted.session_id)
        # The authenticated read the attended session admits.
        assert private.is_error is False, private.structured_content
        assert private.structured_content["outcome"] == "found"


@pytest.mark.anyio
async def test_an_attended_request_takes_the_sessions_profile_and_the_runtime_refuses_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = uuid4()
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        person = holding_person(runtime)
        adapter = _adapter()
        try:
            await attended_status(runtime, person, adapter)
            read = {"definition_id": PROFILE_VIEW_OPERATION_DEFINITION_ID, "payload": {"page_kind": "facts"}}
            own = await adapter.call("execute", read)
            foreign = await adapter.call(
                "execute", {**read, "payload": {"page_kind": "facts", "profile_id": str(other)}}
            )
        finally:
            try:
                await adapter.close()
            finally:
                person.close()

    assert own["outcome"] == "submitted", own
    assert (foreign["outcome"], foreign["code"]) == ("refused", AccessDenialCode.PROFILE_MISMATCH.value), foreign


@pytest.mark.anyio
async def test_a_declined_ask_leaves_only_status_and_sends_the_agent_to_the_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch, signed_in=False) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        holder = await _holding(runtime)
        try:
            adapter = _adapter()
            try:
                async with connected_server_and_client_session(build_server(adapter)) as sdk:
                    status = await _status_while_deciding(sdk, holder, approve=False)
                    private = await _status_while_deciding(
                        sdk, holder, approve=False, tool=_PROFILE_CALL[0], arguments=_PROFILE_CALL[1]
                    )
                    assert adapter.client is None
            finally:
                await adapter.close()
        finally:
            await asyncio.to_thread(holder.close)

        remedy = _sign_in_remedy("authentication_required")
        assert status.is_error is False
        assert status.structured_content["session"] == "none"
        assert status.structured_content["authenticated"] is False
        assert status.structured_content["denial"] == "authentication_required"
        assert status.structured_content["remedy"] == remedy
        assert private.is_error is True
        assert private.structured_content["code"] == "authentication_required"
        assert private.structured_content["remedy"] == remedy


@pytest.mark.anyio
async def test_an_approved_attended_connection_edits_the_profile_and_reads_each_change_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent inside the person's held sign-in patches the profile, mutates a field and edits rows."""
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch, signed_in=False) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        holder = await _holding(runtime)
        try:
            adapter = _adapter()
            try:
                async with connected_server_and_client_session(build_server(adapter)) as sdk:
                    status = await _status_while_deciding(sdk, holder, approve=True)
                    assert status.structured_content["session"] == McpAdmission.ATTENDED.value, status
                    await edit_profile_and_read_back(sdk, runtime.profile_id)
            finally:
                await adapter.close()
        finally:
            await asyncio.to_thread(holder.close)


@pytest.mark.anyio
async def test_aeat_setup_handoff_through_admitted_mcp_measures_calls_and_keeps_person_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise real MCP, native runtime and profile worker; no provider/network needed."""
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch, signed_in=False) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        holder = await _holding(runtime, OperationFrontendProjection.TUI)
        adapter = _adapter()
        try:
            async with connected_server_and_client_session(build_server(adapter)) as sdk:
                status = await _status_while_deciding(sdk, holder, approve=True)
                assert status.structured_content["session"] == McpAdmission.ATTENDED.value
                description_started = time.perf_counter()
                description = tool_document(await sdk.call_tool("describe", {"definition_id": "auth.local-read"}))
                assert description["outcome"] == "described", description
                description_ms = (time.perf_counter() - description_started) * 1000
                timings: list[float] = []
                inline_count = 0
                for _ in range(5):
                    started = time.perf_counter()
                    submitted = tool_document(
                        await sdk.call_tool(
                            "execute",
                            {
                                "definition_id": "auth.local-read",
                                "payload": {"profile_id": str(runtime.profile_id), "kind": "setup"},
                                "wait_seconds": 5,
                            },
                        )
                    )
                    completion = submitted.get("completion")
                    assert completion is not None, submitted
                    inline_count += 1
                    projection = completion["document"]["projection"]
                    timings.append(time.perf_counter() - started)
                    assert projection["kind"] == "setup"
                    assert projection["setup"]["url"] == "cadrumo://view/profile/aeat-access"
                    assert projection["sync_readiness"]["ready"] is False
                    assert any(item["field"] == "auth.provider" for item in projection["setup"]["missing"])
                denied = await sdk.call_tool(
                    "execute",
                    {
                        "definition_id": "auth.credential.save",
                        "payload": {"provider": "clave_permanente"},
                    },
                )
                assert denied.is_error
                assert denied.structured_content["code"] == "person_act_required"
                assert denied.structured_content["remedy"] == notice(McpNotice.PERSON_ACT_REMEDY, output_language())
                assert denied.structured_content["next_call"]["arguments"]["payload"]["kind"] == "setup"
                editor = ProfileManagerClientComposition(
                    holder, profile_label="AEAT setup test", output_language=OutputLanguage.EN
                ).auth_setup()
                editor_started = time.perf_counter()
                await editor.snapshot()
                snapshot_ms = (time.perf_counter() - editor_started) * 1000
                save_started = time.perf_counter()
                _, saved_readiness = await editor.save(
                    AuthProviderKind.CLAVE_MOVIL,
                    ClaveMovilRoute.APP_REQUEST,
                    {"identity.tax_id": "X0001500M", "auth.numero_soporte": "E12345678"},
                    "",
                    None,
                )
                save_ms = (time.perf_counter() - save_started) * 1000
                assert saved_readiness.ready
                resumed = tool_document(
                    await sdk.call_tool(
                        "execute",
                        {
                            "definition_id": "auth.local-read",
                            "payload": {"profile_id": str(runtime.profile_id), "kind": "setup"},
                            "wait_seconds": 5,
                        },
                    )
                )
                after = resumed["completion"]["document"]["projection"]
                assert after["sync_readiness"]["ready"] is True
                assert after["setup"]["missing"] == []
                assert "E12345678" not in json.dumps(after)
                print(
                    json.dumps(
                        {
                            "benchmark": "aeat_setup_admitted_mcp",
                            "samples_ms": [round(value * 1000, 2) for value in timings],
                            "median_ms": round(statistics.median(timings) * 1000, 2),
                            "tool_calls_per_check": 1,
                            "inline_results": inline_count,
                            "cold_describe_ms": round(description_ms, 2),
                            "editor_snapshot_ms": round(snapshot_ms, 2),
                            "editor_save_and_readback_ms": round(save_ms, 2),
                        }
                    )
                )
        finally:
            await adapter.close()
            await asyncio.to_thread(holder.close)
