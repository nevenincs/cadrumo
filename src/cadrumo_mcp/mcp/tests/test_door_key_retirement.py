"""A key's binding at the door stays warm all day and still ends at once when the runtime retires its session."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable, Generator
from typing import cast
from uuid import UUID, uuid4

import pytest

from cadrumo.adapters.persistence.storage.custody.api_key_form import mint_api_key
from cadrumo.application.user_profile.session_retirement import SessionRetirementKind
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.profile_access import AccessRefusal
from cadrumo_client.contracts.service_access import KeyVerification, KeyVerified
from cadrumo_client.contracts.session_events import ConnectionEvent, SessionEvent
from cadrumo_client.transport.framing import VerifiedConnection

from ..http_door import KEY_IDLE_SECONDS, DoorKeys, DoorRefusal

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_BOOT = uuid4()
_TWELVE_HOURS = 12 * 60 * 60


class _Reply:
    def __init__(self, root: KeyVerified | AccessRefusal) -> None:
        self.root = root


class _Held:
    def __init__(self, reply: KeyVerified | AccessRefusal) -> None:
        self._reply = reply

    def send_secret(self, presented: bytearray) -> None:
        presented[:] = bytes(len(presented))

    def reply(self) -> _Reply:
        return _Reply(self._reply)


class _KeyConnection:
    """The runtime's end of one key's door connection as the door meets it: each verification admitted, events pushed."""

    def __init__(self, profile_id: UUID, session_id: UUID) -> None:
        self.connection_id = uuid4()
        self.profile_id = profile_id
        self.session_id = session_id
        self.closed = False
        self.verifications = 0
        self.presented: list[bytes] = []
        self.matching: bytes | None = None
        self.publish: Callable[[ConnectionEvent], None] | None = None

    @contextlib.contextmanager
    def held_exchange(
        self, request: KeyVerification, request_id: UUID, *, deadline: float, secret: bytearray
    ) -> Generator[_Held]:
        del request_id, deadline
        self.verifications += 1
        self.presented.append(bytes(secret))
        if self.matching is not None and bytes(secret) != self.matching:
            yield _Held(
                AccessRefusal(
                    request_id=request.request_id,
                    runtime_boot_id=_BOOT,
                    connection_id=self.connection_id,
                    code=AccessDenialCode.KEY_INACTIVE,
                )
            )
            return
        yield _Held(
            KeyVerified(
                request_id=request.request_id,
                runtime_boot_id=_BOOT,
                connection_id=self.connection_id,
                profile_id=self.profile_id,
                session_id=self.session_id,
                key_expires_at=None,
            )
        )

    def subscribe_session_events(
        self, receive: Callable[[ConnectionEvent], None], *, disconnected: Callable[[], None] | None = None
    ) -> Callable[[], None]:
        del disconnected
        self.publish = receive
        return lambda: None

    def close(self) -> None:
        self.closed = True


def _key() -> tuple[UUID, bytearray]:
    key_id, key = mint_api_key()
    return key_id, bytearray(key.get_secret_value())


async def _admit(keys: DoorKeys, key_id: UUID, key: bytearray) -> None:
    binding = await keys._admitted(key_id, key)
    assert not isinstance(binding, DoorRefusal)


@pytest.mark.parametrize(
    ("event", "reason"),
    [
        (SessionRetirementKind.REVOKED, AccessDenialCode.KEY_INACTIVE),
        (SessionRetirementKind.REVOKED, AccessDenialCode.DOOR_SWITCHED_OFF),
        (SessionRetirementKind.SIGNED_OUT, AccessDenialCode.AUTHENTICATION_REQUIRED),
    ],
    ids=["key-removed", "door-switched-off", "person-signed-out"],
)
@pytest.mark.asyncio
async def test_a_retired_key_session_ends_its_binding_at_once_however_recently_it_was_used(
    event: SessionRetirementKind, reason: AccessDenialCode
) -> None:
    connection = _KeyConnection(uuid4(), uuid4())
    keys = DoorKeys(lambda: cast(VerifiedConnection, connection))
    key_id, key = _key()
    try:
        await _admit(keys, key_id, key)
        binding = keys._bindings[key_id]
        assert binding.live
        assert connection.publish is not None
        retirement = SessionEvent(
            runtime_boot_id=_BOOT,
            connection_id=connection.connection_id,
            profile_id=connection.profile_id,
            session_id=connection.session_id,
            event=event,
            reason=reason,
        )
        # The runtime's event reader delivers from its own thread.
        await asyncio.to_thread(connection.publish, retirement)
        async with asyncio.timeout(5):
            while key_id in keys._bindings:
                await asyncio.sleep(0.01)
        assert not binding.live
        assert binding._closing is not None
        await binding._closing
        assert connection.closed
    finally:
        await keys.close()


@pytest.mark.asyncio
async def test_a_key_binding_and_its_mcp_sessions_are_kept_twelve_hours_and_each_request_verifies_again() -> None:
    connection = _KeyConnection(uuid4(), uuid4())
    keys = DoorKeys(lambda: cast(VerifiedConnection, connection))
    key_id, key = _key()
    presented = bytes(key)
    try:
        await _admit(keys, key_id, key)
        binding = keys._bindings[key_id]
        assert KEY_IDLE_SECONDS >= _TWELVE_HOURS
        assert binding.manager.session_idle_timeout == KEY_IDLE_SECONDS
        # Every request still presents its key again on the same warm connection.
        await _admit(keys, key_id, bytearray(presented))
        assert keys._bindings[key_id] is binding
        assert connection.verifications == 2
        assert binding.live and not connection.closed
    finally:
        await keys.close()


@pytest.mark.asyncio
async def test_a_secret_that_differs_from_a_served_requests_key_never_reaches_the_runtime() -> None:
    connection = _KeyConnection(uuid4(), uuid4())
    keys = DoorKeys(lambda: cast(VerifiedConnection, connection))
    key_id, key = _key()
    right = bytes(key)
    wrong = bytes(reversed(right))
    connection.matching = right
    try:
        await _admit(keys, key_id, key)
        binding = keys._bindings[key_id]
        served = bytearray(right)
        binding.presented.append(served)
        offered = bytearray(wrong)
        assert await keys._admitted(key_id, offered) == DoorRefusal()
        # The runtime judges the session by the secret last presented, so it is never shown this one.
        assert connection.presented == [right]
        assert not any(offered) and bytes(served) == right
        await _admit(keys, key_id, bytearray(right))
        assert connection.presented == [right, right]
        binding.presented.clear()
        assert await keys._admitted(key_id, bytearray(wrong)) == DoorRefusal()
        # With no request being served the door holds no key to compare, and the runtime answers.
        assert connection.presented == [right, right, wrong]
        assert binding.live
    finally:
        await keys.close()


@pytest.mark.asyncio
async def test_a_keys_first_requests_open_one_connection_and_hold_up_no_other_key() -> None:
    profile_id = uuid4()
    slow, quick = _KeyConnection(profile_id, uuid4()), _KeyConnection(profile_id, uuid4())
    opening, release = threading.Event(), threading.Event()
    connections = iter((slow, quick))

    def connect() -> VerifiedConnection:
        connection = next(connections)
        if connection is slow:
            opening.set()
            assert release.wait(10)
        return cast(VerifiedConnection, connection)

    keys = DoorKeys(connect)
    key_id, key = _key()
    other_id, other = _key()
    try:
        first = asyncio.create_task(_admit(keys, key_id, bytearray(key)))
        assert await asyncio.to_thread(opening.wait, 10)
        second = asyncio.create_task(_admit(keys, key_id, bytearray(key)))
        # Another key is admitted while this one's connection is still being opened.
        await asyncio.wait_for(_admit(keys, other_id, other), timeout=10)
        assert not first.done() and not second.done()
        gone = bytearray(key)
        leaving = asyncio.create_task(keys._admitted(key_id, gone))
        await asyncio.sleep(0)
        leaving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leaving
        # A request that goes away while it waits for the key's connection leaves no key behind.
        assert not any(gone)
        release.set()
        await asyncio.gather(first, second)
        # One connection for the key: its second request presented its own key on it.
        assert (slow.verifications, quick.verifications) == (2, 1)
        assert keys._bindings[key_id].client is not keys._bindings[other_id].client
    finally:
        release.set()
        await keys.close()
