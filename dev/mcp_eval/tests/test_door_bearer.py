"""An outside agent reaches the real door over HTTP only with a key the runtime verifies on every request.

A real runtime serves a marked development root and the stand-in starts the
real door as the desktop does. Without a key, with a malformed one and with a
real key id under a wrong secret the door answers the same bare 401. A key
added by the real add act, as the desktop person, initializes the real MCP
SDK client, lists the tools, reads its status, which names the key's profile,
searches the operations, and through ``execute`` reads the profile, patches one
answer and reads it back, each as an agent calls it: with no profile id, since
the key belongs to one profile. Naming the other profile, or the key's own id
as a profile, is refused. Turning the switch off ends the key's session and
closes the door, and the key works again once the switch is back on.
"""

from __future__ import annotations

import asyncio
import base64
import secrets
from pathlib import Path
from typing import Any, Final

import httpx2
import pytest

from dev.mcp_eval.door_ladder.door_client import (
    LEGACY_ERA,
    DoorSession,
    PlainAnswer,
    bearer,
    door_session,
    plain_post,
)
from dev.mcp_eval.door_ladder.harness import DesktopStandIn, development_runtime

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_STATE_SECONDS: Final = 30.0
_REFUSED: Final = PlainAnswer(401, b"")
_VIEW: Final = "user-profile.view"
_PATCH: Final = "user-profile.patch"
_WAIT: Final = 5


def _key_id(key: str) -> str:
    return key.split(".")[1]


def _wrong_secret(key: str) -> str:
    prefix, _, _ = key.split(".")
    return f"{prefix}.{_key_id(key)}.{base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b'=').decode('ascii')}"


async def _refusals(url: str, key: str) -> list[PlainAnswer]:
    return [
        await plain_post(url),
        await plain_post(url, headers={"Authorization": "Bearer not-a-key"}),
        await plain_post(url, headers=bearer(_wrong_secret(key))),
        await plain_post(f"{url}?key={key}", headers=bearer(key)),
    ]


def _completed(answer: object) -> dict[str, Any]:
    """The result document an ``execute`` call returned once its operation settled."""
    assert isinstance(answer, dict), answer
    completion = answer.get("completion")
    assert isinstance(completion, dict) and completion.get("outcome") == "reply", answer
    document = completion["document"]
    assert isinstance(document, dict) and document.get("outcome") == "success", answer
    projection = document["projection"]
    assert isinstance(projection, dict), answer
    return projection


async def _questions(session: DoorSession) -> dict[str, Any]:
    read = await session.call(
        "execute",
        {"definition_id": _VIEW, "payload": {"page_kind": "questions"}, "wait_seconds": _WAIT},
    )
    assert not read.is_error, read.content
    return _completed(read.content)


def _saved(page: dict[str, Any], question_id: str) -> object:
    items = page["items"]
    assert isinstance(items, list)
    return next(item["saved_value"] for item in items if item.get("question_id") == question_id)


async def _other_profile_read(session: DoorSession, other: str) -> object:
    refused = await session.call(
        "execute",
        {"definition_id": _VIEW, "payload": {"profile_id": other, "page_kind": "questions"}, "wait_seconds": _WAIT},
    )
    return refused.content


async def _served(url: str, key: str, other: str, language: str) -> tuple[tuple[str, ...], dict[str, Any], object]:
    """List the tools, read the status, search, then patch the output language and read it back."""
    async with door_session(url, key, LEGACY_ERA) as session:
        tools = await session.tool_names()
        status = await session.call("status", {"detail": "full"})
        found = await session.call("search", {"query": "profile"})
        assert not found.is_error, found.content
        refused = await _other_profile_read(session, other)
        assert isinstance(refused, dict), refused
        assert (refused.get("outcome"), refused.get("code")) == ("refused", "profile_mismatch"), refused
        refused = await _other_profile_read(session, _key_id(key))
        assert isinstance(refused, dict), refused
        assert (refused.get("outcome"), refused.get("code")) == ("refused", "profile_mismatch"), refused
        before = await _questions(session)
        written = await session.call(
            "execute",
            {
                "definition_id": _PATCH,
                "payload": {
                    "expected_revision": before["record_revision"],
                    "expected_content_digest": before["content_digest"],
                    "values": [{"question_id": "output-language", "value": language}],
                },
                "wait_seconds": _WAIT,
            },
        )
        assert not written.is_error, written.content
        _completed(written.content)
        after = await _questions(session)
        return tools, status.content, _saved(after, "output-language")


def test_the_door_serves_mcp_only_to_a_verified_key_and_stops_with_the_switch(tmp_path: Path) -> None:
    with development_runtime(tmp_path) as runtime:
        stand_in = DesktopStandIn(runtime)
        try:
            door = stand_in.spawn_door()
            stand_in.register_door(door)
            stand_in.set_switch(on=True)
            stand_in.door.await_state("state", "listening", seconds=_STATE_SECONDS)
            first, second = runtime.profiles
            key = stand_in.add_key(first.name, label="bearer").decode("ascii")

            assert asyncio.run(_refusals(door.url, key)) == [_REFUSED] * 4

            other = str(second.profile_id)
            tools, status, saved = asyncio.run(_served(door.url, key, other, "en"))
            assert {"status", "search", "execute"} <= set(tools)
            assert (status["authenticated"], status["session"]) == (True, "door")
            assert status["profile_id"] == str(first.profile_id)
            assert status["profile_id"] != _key_id(key)
            assert not {"key", "key_id", "port", "bind", "switch"} & set(status)
            assert saved == "en"
            # A wrong secret after the key's session stands is refused alike and does not end it.
            assert asyncio.run(_refusals(door.url, key))[2] == _REFUSED
            assert asyncio.run(_served(door.url, key, other, "ca"))[2] == "ca"

            stand_in.set_switch(on=False)
            stand_in.door.await_state("state", "closed", seconds=_STATE_SECONDS)
            with pytest.raises(httpx2.ConnectError):
                asyncio.run(plain_post(door.url, headers=bearer(key)))

            stand_in.set_switch(on=True)
            stand_in.door.await_state("state", "listening", seconds=_STATE_SECONDS)
            assert asyncio.run(_served(door.url, key, other, "es"))[2] == "es"
        finally:
            stand_in.close()
