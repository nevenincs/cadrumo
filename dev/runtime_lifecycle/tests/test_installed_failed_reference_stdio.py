"""Installed stdio stays publicly reachable when OS custody cannot admit a reference."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from click.testing import Result
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from cadrumo.adapters.persistence.storage.custody.automation_secret_store import native_automation_secret_store
from cadrumo.core.i18n.render import output_language
from cadrumo.domain.calculations.registry.authority_location import bundled_authority_descriptor_path
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_mcp.mcp.served_words import McpNotice, notice
from cadrumo_runtime.host.tests.frontend.cli.native_api_cli_support import native_api_cli_session

from .test_installed_authenticated_stdio import (
    installed_mcp_executable,
    native_backend_for_current_platform,
    scope_for_auth_read,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_core,
    pytest.mark.os_keychain,
    pytest.mark.skipif(
        sys.platform not in {"win32", "linux"}, reason="installed native admission is covered on Windows/Linux"
    ),
]


def _object(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return cast(dict[str, Any], value)


@pytest.mark.anyio
async def test_installed_missing_reference_keeps_public_stdio_and_fences_private_tools(
    tmp_path: Path, run_cadrumo_cli: Callable[..., Result]
) -> None:
    """The selected native backend can refuse admission without ending MCP stdio."""
    with native_api_cli_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        scope_for_destination=scope_for_auth_read,
        prepare_profile=lambda _profile_id, _root: None,
    ) as profile:
        backend = native_backend_for_current_platform()
        try:
            native_automation_secret_store(backend)
        except AutomationCustodyError as error:
            assert error.reason in {AutomationCustodyCode.UNAVAILABLE, AutomationCustodyCode.UNSUPPORTED}
            expected_denials = {error.reason.value}
        else:
            expected_denials = {AutomationCustodyCode.MISSING.value, AutomationCustodyCode.UNAVAILABLE.value}

        # The fixture's profile, owner worker, and OS-login observation are
        # synthetic controls. The installed process uses the selected native
        # platform backend for this fresh, never-written reference.
        reference = uuid4()
        executable = installed_mcp_executable()
        assert executable.is_file(), "the installed cadrumo-mcp executable is required"
        parameters = StdioServerParameters(
            command=str(executable),
            args=["--profile-id", str(profile.profile_id), "--credential-reference", str(reference)],
            cwd=tmp_path,
            env={
                "CADRUMO_STORAGE_ROOT": str(tmp_path / "cadrumo-storage"),
                "CADRUMO_AUTHORITY_ROOT": str(bundled_authority_descriptor_path().parent),
                "PYDANTIC_DISABLE_PLUGINS": "__all__",
            },
        )
        with (tmp_path / "installed-mcp-failed-reference.stderr").open("w", encoding="utf-8") as error_log:
            async with (
                stdio_client(parameters, errlog=error_log) as (reader, writer),
                ClientSession(reader, writer, read_timeout_seconds=60) as client,
            ):
                await client.initialize()
                names = {tool.name for tool in (await client.list_tools()).tools}
                assert not names & {"authorization_prepare", "authenticate", "session", "installation"}
                assert {
                    "status",
                    "authority",
                    "search",
                    "describe",
                    "execute",
                    "observe",
                    "result",
                    "result_page",
                } <= names

                status_call = await client.call_tool("status", {"detail": "full"})
                assert status_call.is_error is False
                status = _object(status_call.structured_content)
                assert status["outcome"] == "status"
                assert status["profile_id"] == str(profile.profile_id)
                assert status["authenticated"] is False
                denial = status["denial"]
                assert denial in expected_denials, f"{backend.value} denial was {denial!r}"

                refused = {
                    "outcome": "refused",
                    "code": denial,
                    "remedy": notice(McpNotice.SIGN_IN_REMEDY, output_language()),
                }
                assert status["remedy"] == notice(McpNotice.SIGN_IN_REMEDY, output_language())
                public = await client.call_tool("authority", {"query": "modelos"})
                assert public.is_error is True
                assert public.structured_content == refused
                # No tool names another key: only the person's launch configuration does.
                recovery = await client.call_tool("authorization_prepare", {"credential_reference": str(reference)})
                assert recovery.is_error is True
                assert recovery.structured_content == {"outcome": "refused", "code": "unknown_tool"}

                # With no session nothing but status answers: discovery and reference data are refused too.
                for name, args in (
                    ("search", {"query": "auth.local-read", "limit": 1}),
                    ("describe", {"definition_id": "auth.local-read"}),
                ):
                    discovered = await client.call_tool(name, args)
                    assert discovered.is_error is True, name
                    assert discovered.structured_content == refused, name
                for name, args in (
                    (
                        "execute",
                        {
                            "definition_id": "auth.local-read",
                            "subject_ref": f"profile:{profile.profile_id}",
                            "payload": {"profile_id": str(profile.profile_id), "kind": "status"},
                        },
                    ),
                    ("observe", {"observation": {}}),
                    ("result", {"result": {}}),
                    ("result_page", {"result": {}, "page": {}}),
                ):
                    private = await client.call_tool(name, args)
                    assert private.is_error is True, name
                    assert private.structured_content == refused, name

                retried = await client.call_tool("authenticate", {"credential_reference": str(reference)})
                assert retried.is_error is True
                assert retried.structured_content == {"outcome": "refused", "code": "unknown_tool"}
                after = await client.call_tool("status", {"detail": "full"})
                assert after.structured_content == status
                assert str(reference) not in repr(after.structured_content)
