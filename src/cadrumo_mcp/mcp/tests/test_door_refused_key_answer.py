"""An outside agent cannot tell refused keys apart: every refusal at the door is the same bare 401."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Generator
from typing import cast
from uuid import UUID, uuid4

import httpx
import pytest

from cadrumo.adapters.persistence.storage.custody.api_key_form import mint_api_key
from cadrumo_client.contracts.access_refusals import AccessDenialCode, KeyVerificationOutcome
from cadrumo_client.contracts.profile_access import AccessRefusal
from cadrumo_client.contracts.service_access import KeyVerification
from cadrumo_client.transport.framing import VerifiedConnection

from ..http_door import MCP_PATH, DoorKeys, door_application

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_REFUSED_KEY_DENIALS = tuple(denial for outcome in KeyVerificationOutcome if (denial := outcome.denial) is not None)


class _Reply:
    def __init__(self, root: AccessRefusal) -> None:
        self.root = root


class _Held:
    def __init__(self, reply: AccessRefusal) -> None:
        self._reply = reply

    def send_secret(self, presented: bytearray) -> None:
        presented[:] = bytes(len(presented))

    def reply(self) -> _Reply:
        return _Reply(self._reply)


class _RefusingConnection:
    """The runtime's end of a key's door connection, refusing the key with ``code``."""

    def __init__(self, code: AccessDenialCode) -> None:
        self.code = code
        self.connection_id = uuid4()
        self.closed = False

    @contextlib.contextmanager
    def held_exchange(
        self, request: KeyVerification, request_id: UUID, *, deadline: float, secret: bytearray
    ) -> Generator[_Held]:
        del request_id, deadline, secret
        yield _Held(
            AccessRefusal(
                request_id=request.request_id,
                runtime_boot_id=uuid4(),
                connection_id=self.connection_id,
                code=self.code,
            )
        )

    def close(self) -> None:
        self.closed = True


def _unreachable_runtime() -> VerifiedConnection:
    raise OSError("the runtime is not reachable")


async def _answer(connect: Callable[[], VerifiedConnection]) -> httpx.Response:
    _, key = mint_api_key()
    transport = httpx.ASGITransport(app=door_application(lambda: True, DoorKeys(connect)))
    async with httpx.AsyncClient(transport=transport, base_url="http://door") as client:
        return await client.post(
            MCP_PATH,
            headers={"Authorization": f"Bearer {key.get_secret_value().decode('ascii')}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )


@pytest.mark.asyncio
async def test_every_refused_key_and_an_unreachable_runtime_get_one_and_the_same_answer() -> None:
    assert set(_REFUSED_KEY_DENIALS) == {
        AccessDenialCode.KEY_INACTIVE,
        AccessDenialCode.KEY_EXPIRED,
        AccessDenialCode.CLOCK_UNTRUSTED,
        AccessDenialCode.KEY_STORE_UNAVAILABLE,
    }
    answers: set[tuple[int, tuple[tuple[str, str], ...], bytes]] = set()
    connections: list[_RefusingConnection] = []
    for code in _REFUSED_KEY_DENIALS:
        connection = _RefusingConnection(code)
        connections.append(connection)
        response = await _answer(lambda connection=connection: cast(VerifiedConnection, connection))
        answers.add((response.status_code, tuple(sorted(response.headers.items())), response.content))
    unreachable = await _answer(_unreachable_runtime)
    answers.add((unreachable.status_code, tuple(sorted(unreachable.headers.items())), unreachable.content))
    assert len(answers) == 1
    ((status, headers, body),) = answers
    assert status == 401
    assert dict(headers)["www-authenticate"] == "Bearer"
    assert body == b""
    assert all(connection.closed for connection in connections)
