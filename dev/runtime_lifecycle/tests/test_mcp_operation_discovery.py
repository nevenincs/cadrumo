"""Finding and describing operations through MCP: under a session the runtime answers, and without one nothing does.

The adapter, the installed client it opens, the native transport, the runtime,
the session authority, the profile worker and the person's CLI receipt are real. The
native login the runtime observes, the keychain holding the proof and the
runtime's wall clock are ports held by the test. What every answer is held to
is the production registry's own description of the operation, which is what
the runtime serves a finite, person-reviewed attended lease. The adapter shows
that description in words and with the session's own profile left to it; both
are undone before the comparison and checked by themselves. With no held human
session discovery is refused like every call but status, with the remedy that
sends the agent to the person.
"""

from __future__ import annotations

import json
import sys
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.operations.person_acts import operation_is_persons_act
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1, OperationRegistry
from cadrumo.application.operations.request_schema_wording import request_description_key, text_free_json_schema
from cadrumo.application.user_profile.profile_operation_contracts import PROFILE_PATCH_OPERATION_DEFINITION_ID
from cadrumo.core.config import override_settings
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo.core.i18n.render import lookup_translation, output_language
from cadrumo_client.contracts.access_refusals import ProfileAccessStatus
from cadrumo_mcp.mcp.described_request_schema import described_request_schema
from cadrumo_mcp.mcp.runtime_adapter import RuntimeMcpAdapter
from cadrumo_mcp.mcp.served_words import McpNotice, notice
from cadrumo_runtime.host.tests.stored_sign_in_runtime import stored_sign_in_runtime
from dev.operation_contract_manifest.tests.test_operation_catalogue import production_operation_registry

from .attended_mcp_support import attended_status, holding_person

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows worker and protected pipes"),
    pytest.mark.usefixtures("authority_operation"),
]

_READ = AUTH_READ_OPERATION_DEFINITION_ID
_PATCH = PROFILE_PATCH_OPERATION_DEFINITION_ID
_UNREGISTERED = "auth.synthetic-unregistered"


@cache
def _registry() -> OperationRegistry:
    return production_operation_registry()


def _adapter() -> RuntimeMcpAdapter:
    """An adapter started with no credential reference and no profile named."""
    return RuntimeMcpAdapter(profile_id=None, client=None, requests_attendance=True)


def _assert_describes(reply: dict[str, Any], definition_id: str) -> None:
    """Hold a ``describe`` reply to the registry's description, but for its words and the profile the session fills in.

    The registered schema carries no prose and requires ``profile_id``. With
    the words taken out and that one requirement put back, the schema shown
    must be what the adapter shows of the registered one. The rest of the
    reply with the registered schema must be the typed description, whose own
    validator checks that schema against the contract's fingerprint.
    """
    assert reply["outcome"] == "described", reply
    registered = _registry().describe_public_definition(definition_id)
    shown = reply["description"]["request_json_schema"]
    language = output_language()
    assert shown["description"] == lookup_translation(
        request_description_key(definition_id, "summary"), locale=language
    )
    assert shown["properties"]["profile_id"]["description"].endswith(notice(McpNotice.SESSION_PROFILE_NOTE, language))

    required = registered.request_json_schema["required"]
    assert isinstance(required, list) and "profile_id" in required
    assert shown.get("required", []) == [name for name in required if name != "profile_id"]
    restored = {**text_free_json_schema(shown), "required": required}
    assert restored == described_request_schema(registered.request_json_schema)
    described = {**reply["description"], "request_json_schema": registered.request_json_schema}
    assert OperationPublicDefinitionDescriptionV1.model_validate_json(json.dumps(described)) == registered


def _persons_act(definition_id: str) -> bool:
    contract = _registry().describe_public_definition(definition_id).contract
    return operation_is_persons_act(definition_id, ephemeral_secret_required=contract.ephemeral_secret_required)


async def _ranked(adapter: RuntimeMcpAdapter, args: dict[str, Any]) -> dict[str, Any]:
    """Search by query as an agent does: a search that ran out of time resumes from the contracts it read."""
    for _attempt in range(10):
        reply = await adapter.call("search", args)
        if reply.get("code") != "runtime_timeout":
            return reply
    return reply


async def _discover(adapter: RuntimeMcpAdapter) -> dict[str, dict[str, Any]]:
    """Make the same discovery calls, whatever session the adapter holds."""
    return {
        "ranked": await _ranked(adapter, {"query": _READ, "limit": 3}),
        "family": await adapter.call("search", {"family": "auth", "limit": 200}),
        "read": await adapter.call("describe", {"definition_id": _READ}),
        "patch": await adapter.call("describe", {"definition_id": _PATCH}),
        "patch_vocabulary": await adapter.call("describe", {"definition_id": _PATCH, "vocabulary": True}),
        "patch_page": await adapter.call("describe", {"definition_id": _PATCH, "vocabulary_limit": 2}),
        "unregistered": await adapter.call("describe", {"definition_id": _UNREGISTERED}),
    }


@pytest.mark.anyio
async def test_with_nobody_signed_in_discovery_is_refused_and_the_runtime_admits_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch, signed_in=False) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        adapter = _adapter()
        try:
            status = await adapter.call("status", {})
            answers = await _discover(adapter)
        finally:
            await adapter.close()

        assert (status["session"], status["denial"]) == ("none", "authentication_required")
        assert status["remedy"] == notice(McpNotice.SIGN_IN_REMEDY, output_language())
        for name, answer in answers.items():
            assert answer == {
                "outcome": "refused",
                "code": "authentication_required",
                "remedy": notice(McpNotice.SIGN_IN_REMEDY, output_language()),
            }, name
        # Attendance carries no receipt proof; nobody held or approved a lease.
        assert "sign_in_reason" not in status
        assert runtime.profiles.logins == [] and runtime.leases() == ()
        assert adapter.client is None


@pytest.mark.anyio
async def test_under_a_session_the_runtime_answers_with_the_registrys_descriptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        person = holding_person(runtime)
        adapter = _adapter()
        try:
            status = await attended_status(runtime, person, adapter)
            under = await _discover(adapter)
        finally:
            try:
                await adapter.close()
            finally:
                person.close()

    assert status["session"] == "attended"
    scope = ProfileAccessStatus.model_validate_json(canonical_json_bytes(status["status"])).effective_scope
    assert all("session" not in answer for answer in under.values())
    assert set(under["read"]) == {"outcome", "description"}
    assert set(under["patch"]) == {"outcome", "description", "on_request"}
    assert under["patch"]["on_request"] == ["vocabulary"]
    assert set(under["patch_vocabulary"]) == {"outcome", "description", "payload_vocabulary"}
    assert under["ranked"]["operations"][0]["definition_id"] == _READ
    listed = [row["definition_id"] for row in under["family"]["operations"]]
    # Every operation of the family in scope, except the person's own acts, which no agent is offered.
    assert listed == sorted(item for item in scope.operations if item.startswith("auth.") and not _persons_act(item))
    assert len(listed) < len([item for item in scope.operations if item.startswith("auth.")])
    for name, definition_id in (("read", _READ), ("patch", _PATCH)):
        _assert_describes(under[name], definition_id)
    vocabulary = under["patch_vocabulary"]["payload_vocabulary"]
    assert vocabulary == {
        "path": "values[].question_id",
        "saved_answers_source": {"definition_id": "user-profile.view", "page_kind": "questions"},
        "next_cursor": 0,
    }
    _assert_describes(under["patch_page"], _PATCH)
    vocabulary_page = under["patch_page"]["payload_vocabulary"]
    assert 0 < len(vocabulary_page["questions"]) <= 2
    assert vocabulary_page["saved_answers_source"] == vocabulary["saved_answers_source"]
    assert vocabulary_page["total"] >= len(vocabulary_page["questions"])
    assert under["unregistered"] == {"outcome": "refused", "code": "operation_denied"}
