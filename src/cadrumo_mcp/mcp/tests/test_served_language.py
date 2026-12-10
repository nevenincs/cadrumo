"""The service words every reply in the language of the session it serves.

Before a session is held nothing of the profile is read, so the tool list and
every remedy are worded in the settings default. Once a session is held, its
profile's output language words them, read once for that session through the
registered profile view. The leases here store a language of their own; the
wording and the plumbing under test are the server's.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast, override
from uuid import uuid4

import pytest
from mcp.types import Tool

from cadrumo.application.user_profile.view_operation import ProfileViewFactItem, ProfileViewPageKind
from cadrumo.core.config import override_settings
from cadrumo.core.i18n.render import lookup_translation
from cadrumo.domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH
from cadrumo_client.transport.frontend_client import FrontendClient

from ..protocol_contract import mcp_tool_catalogue, tool_title
from ..runtime_adapter import RuntimeMcpAdapter
from ..served_words import McpNotice, notice, tool_word_key
from ..server import build_server
from .admitted_lease import AdmittedLease
from .session import connected_server_and_client_session

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]


class _SpeakingLease(AdmittedLease):
    """A held session whose profile stores ``language``, counting each read of its preferences."""

    def __init__(self, language: str | None) -> None:
        super().__init__(uuid4())
        self.language = language
        self.preference_reads = 0

    @override
    def read_profile_view(self, page_kinds: tuple[ProfileViewPageKind, ...]) -> SimpleNamespace:
        assert page_kinds == (ProfileViewPageKind.PREFERENCES,)
        self.preference_reads += 1
        items = (
            ()
            if self.language is None
            else (ProfileViewFactItem(path=PROFILE_OUTPUT_LANGUAGE_PATH, value=self.language),)
        )
        return SimpleNamespace(items=lambda _kind: items, record_revision=1, content_digest="0" * 64)


def _served(tools: list[Tool]) -> list[tuple[str, str | None, str | None, dict[str, Any]]]:
    return [
        (tool.name, tool.description, None if tool.annotations is None else tool.annotations.title, tool.input_schema)
        for tool in tools
    ]


def _expected(language: str) -> list[tuple[str, str | None, str | None, dict[str, Any]]]:
    return [
        (name, description, tool_title(name, language), cast(dict[str, Any], schema))
        for name, description, schema in mcp_tool_catalogue(language)
    ]


@pytest.mark.anyio
async def test_the_tool_list_before_a_session_is_worded_in_the_settings_default_and_reads_no_profile() -> None:
    adapter = RuntimeMcpAdapter(profile_id=uuid4(), client=None)
    try:
        with override_settings(cadrumo_output_language="en"):
            async with connected_server_and_client_session(build_server(adapter)) as sdk:
                listed = (await sdk.list_tools()).tools
                refused = (await sdk.call_tool("search", {})).structured_content
    finally:
        await adapter.close()

    assert _served(listed) == _expected("en")
    assert adapter.client is None
    assert refused == {
        "outcome": "refused",
        "code": "authentication_required",
        "remedy": notice(McpNotice.SIGN_IN_REMEDY, "en"),
    }


@pytest.mark.anyio
@pytest.mark.parametrize("door", [False, True], ids=["key", "door"])
async def test_a_held_session_is_worded_in_its_profiles_language_read_once(door: bool) -> None:
    lease = _SpeakingLease("en")
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease), door=door)
    try:
        # The settings default is another language: only the profile's can word these replies.
        with override_settings(cadrumo_output_language="ca"):
            async with connected_server_and_client_session(build_server(adapter)) as sdk:
                first = (await sdk.list_tools()).tools
                second = (await sdk.list_tools()).tools
                views = (await sdk.call_tool("views", {"id": "ledger/invoices"})).structured_content
    finally:
        await adapter.close()

    assert _served(first) == _served(second) == _expected("en")
    assert views is not None and views["language"] == "en"
    assert lease.preference_reads == 1


@pytest.mark.anyio
async def test_a_held_profile_that_stores_no_language_is_worded_in_the_settings_default() -> None:
    lease = _SpeakingLease(None)
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    try:
        with override_settings(cadrumo_output_language="en"):
            async with connected_server_and_client_session(build_server(adapter)) as sdk:
                listed = (await sdk.list_tools()).tools
    finally:
        await adapter.close()

    assert _served(listed) == _expected("en")
    assert lease.preference_reads == 1


@pytest.mark.anyio
async def test_a_new_session_reads_its_own_profiles_language() -> None:
    first, second = _SpeakingLease("en"), _SpeakingLease("ca")
    adapter = RuntimeMcpAdapter(profile_id=first.profile_id, client=cast(FrontendClient, first))
    try:
        assert await adapter.language() == "en"
        adapter.client = cast(FrontendClient, second)
        assert await adapter.language() == "ca"
        assert await adapter.language() == "ca"
    finally:
        adapter.client = cast(FrontendClient, first)
        await adapter.close()

    assert (first.preference_reads, second.preference_reads) == (1, 1)


def test_the_english_catalogue_words_every_tool_and_splices_no_placeholder() -> None:
    for name, description, schema in mcp_tool_catalogue("en"):
        assert description.strip() and "%{" not in description, name
        assert tool_title(name, "en").strip(), name
        for member in cast(dict[str, Any], schema)["properties"].values():
            assert "%{" not in str(member.get("description", "")), name


@pytest.mark.anyio
@pytest.mark.parametrize("language", ["es", "ca", "en", "hu"])
async def test_the_tool_list_of_a_session_is_authored_in_its_profiles_language(language: str) -> None:
    lease = _SpeakingLease(language)
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            listed = _served((await sdk.list_tools()).tools)
    finally:
        await adapter.close()

    assert listed == _expected(language)
    for name, _description, title, _schema in listed:
        # A key this language does not author is served as a humanised key name, so each must be authored.
        assert lookup_translation(tool_word_key(name, "description"), locale=language) is not None, name
        assert title == lookup_translation(tool_word_key(name, "title"), locale=language), name
