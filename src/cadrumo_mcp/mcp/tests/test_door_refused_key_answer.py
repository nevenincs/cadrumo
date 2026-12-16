"""An outside agent cannot tell refused keys apart, and is told to wait, not to replace its key, when the runtime cannot answer.

Every refusal of the key itself is the same bare 401. A refusal that says
nothing of the key (the key store unreadable, the runtime draining, busy or
unreachable) is 503 with ``Retry-After``. A use the person switched off or
narrowed is a bare 403.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Generator
from typing import cast
from uuid import UUID, uuid4

import httpx
import pytest

from cadrumo.adapters.persistence.storage.custody.api_key_form import mint_api_key
from cadrumo_client.contracts.access_refusals import AccessDenialCode, KeyVerificationOutcome
from cadrumo_client.contracts.contracts import RefusalCode
from cadrumo_client.contracts.profile_access import AccessRefusal
from cadrumo_client.contracts.service_access import KeyVerification
from cadrumo_client.transport.framing import VerifiedConnection

from ..http_door import MCP_PATH, RETRY_AFTER_SECONDS, DoorKeys, door_application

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

    def __init__(self, code: AccessDenialCode | RefusalCode) -> None:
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


_CREDENTIAL_DENIALS = (
    AccessDenialCode.KEY_INACTIVE,
    AccessDenialCode.KEY_EXPIRED,
    AccessDenialCode.CUSTODY_CHANGED,
    AccessDenialCode.PROFILE_MISMATCH,
)


def test_the_key_outcomes_are_the_ones_classified_here() -> None:
    assert set(_REFUSED_KEY_DENIALS) == {
        AccessDenialCode.KEY_INACTIVE,
        AccessDenialCode.KEY_EXPIRED,
        AccessDenialCode.CLOCK_UNTRUSTED,
        AccessDenialCode.KEY_STORE_UNAVAILABLE,
    }


@pytest.mark.asyncio
async def test_every_refused_key_gets_one_and_the_same_bare_401() -> None:
    answers: set[tuple[int, tuple[tuple[str, str], ...], bytes]] = set()
    connections: list[_RefusingConnection] = []
    for code in _CREDENTIAL_DENIALS:
        connection = _RefusingConnection(code)
        connections.append(connection)
        response = await _answer(lambda connection=connection: cast(VerifiedConnection, connection))
        answers.add((response.status_code, tuple(sorted(response.headers.items())), response.content))
    assert len(answers) == 1
    ((status, headers, body),) = answers
    assert status == 401
    assert dict(headers)["www-authenticate"] == "Bearer"
    assert "retry-after" not in dict(headers)
    assert body == b""
    assert all(connection.closed for connection in connections)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        AccessDenialCode.KEY_STORE_UNAVAILABLE,
        AccessDenialCode.SUBJECT_BUSY,
        AccessDenialCode.CLOCK_UNTRUSTED,
        RefusalCode.DRAINING,
        RefusalCode.INVALID_FRAME,
    ],
)
async def test_a_runtime_that_cannot_answer_now_gets_503_with_retry_after(
    code: AccessDenialCode | RefusalCode,
) -> None:
    connection = _RefusingConnection(code)
    response = await _answer(lambda: cast(VerifiedConnection, connection))
    assert response.status_code == 503
    assert response.headers["retry-after"] == str(RETRY_AFTER_SECONDS)
    assert "www-authenticate" not in response.headers
    assert response.content == b""
    assert connection.closed


@pytest.mark.asyncio
async def test_an_unreachable_runtime_gets_503_with_retry_after() -> None:
    response = await _answer(_unreachable_runtime)
    assert response.status_code == 503
    assert response.headers["retry-after"] == str(RETRY_AFTER_SECONDS)
    assert "www-authenticate" not in response.headers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [AccessDenialCode.DOOR_SWITCHED_OFF, AccessDenialCode.AUTOMATION_SUSPENDED, AccessDenialCode.PRIVILEGE_EXPANSION],
)
async def test_a_use_the_person_denied_gets_a_bare_403(code: AccessDenialCode) -> None:
    connection = _RefusingConnection(code)
    response = await _answer(lambda: cast(VerifiedConnection, connection))
    assert response.status_code == 403
    assert "retry-after" not in response.headers
    assert "www-authenticate" not in response.headers
    assert response.content == b""
    assert connection.closed
