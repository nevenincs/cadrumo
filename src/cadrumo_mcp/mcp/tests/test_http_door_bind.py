"""The HTTP door binds as the person chose, on real sockets, and reports every outcome as a typed state.

Each case opens the real listener on a free port of this computer and asserts
what is bound by what the operating system then refuses or admits on that
port: a second bind on an address the door holds is ``port_in_use``, and a
request over loopback is answered by the door. The door binds beyond loopback
at once; nothing in it reads a firewall. An admitted door refuses every
request with 401 while no key can be verified, and a door without its control
connection answers 503.
"""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import socket
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.types import ASGIApp

from cadrumo_client.contracts.service_access import DoorBind as DoorReach
from cadrumo_client.contracts.service_access import DoorSwitch
from cadrumo_client.transport.framing import VerifiedConnection

from ..http_door import (
    DoorAddress,
    DoorBind,
    DoorBindResult,
    DoorBindState,
    DoorKeys,
    DoorListener,
    DoorProcess,
    bind_failure,
    door_application,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_ABSENT_ADDRESSES = (ipaddress.IPv4Address("192.0.2.1"), ipaddress.IPv6Address("2001:db8::1"))
"""Documentation addresses (RFC 5737, RFC 3849) that no interface of a computer carries."""

_WILDCARDS = (str(ipaddress.IPv4Address(0)), str(ipaddress.IPv6Address(0)))
"""The IPv4 and IPv6 wildcard addresses, as the listener names them."""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _host_address(version: int) -> DoorAddress:
    """Return an address of this computer's own interfaces, beyond loopback, of IP ``version``."""
    link_local: DoorAddress | None = None
    for family, _, _, _, sockaddr in socket.getaddrinfo(socket.gethostname(), None):
        if family not in (socket.AF_INET, socket.AF_INET6):
            continue
        address = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
        if address.version != version or address.is_loopback:
            continue
        if not address.is_link_local:
            return address
        if isinstance(address, ipaddress.IPv6Address) and len(sockaddr) == 4 and link_local is None:
            link_local = ipaddress.IPv6Address(f"{address}%{sockaddr[3]}")
    assert link_local is not None, f"this computer needs an IPv{version} address beyond loopback for this test"
    return link_local


def _url(address: str, port: int) -> str:
    host = f"[{address}]" if ipaddress.ip_address(address).version == 6 else address
    return f"http://{host}:{port}/mcp"


async def _answer(address: str, port: int) -> httpx.Response:
    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
        return await client.post(_url(address, port), json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})


async def _assert_refused_unread(address: str, port: int) -> None:
    response = await _answer(address, port)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.content == b""


def _no_runtime() -> VerifiedConnection:
    raise AssertionError("no request without a well-formed key reaches the runtime")


def _admitted() -> ASGIApp:
    return door_application(lambda: True, DoorKeys(_no_runtime))


def _run(scenario: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(scenario())


def _bindable(address: DoorAddress, port: int) -> bool:
    """Return whether a plain socket of another program could bind ``address`` and ``port`` now."""
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    sockaddr = socket.getaddrinfo(str(address), port, family, socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST)[0][4]
    with socket.socket(family, socket.SOCK_STREAM) as other:
        try:
            other.bind(sockaddr)
        except OSError:
            return False
    return True


async def _second_bind(bind: DoorBind) -> DoorBindResult:
    """Bind ``bind`` on another listener, close it, and return what the bind reported."""
    other = DoorListener(_admitted())
    try:
        return await other.open(bind)
    finally:
        await other.close()


def test_all_interfaces_binds_both_wildcards_at_once_and_answers_on_both_loopbacks() -> None:
    async def scenario() -> None:
        port = _free_port()
        listener = DoorListener(_admitted())
        try:
            opened = await listener.open(DoorBind(port))
            assert opened == DoorBindResult(DoorBindState.LISTENING, port, _WILDCARDS)
            await _assert_refused_unread("127.0.0.1", port)
            await _assert_refused_unread("::1", port)
            for version in (4, 6):
                assert not _bindable(_host_address(version), port), "the wildcards hold every host address at once"
        finally:
            await listener.close()

    _run(scenario)


def test_this_computer_only_binds_loopback_and_leaves_the_host_addresses_free() -> None:
    async def scenario() -> None:
        port = _free_port()
        listener = DoorListener(_admitted())
        try:
            opened = await listener.open(DoorBind(port, DoorReach.THIS_COMPUTER_ONLY))
            assert opened == DoorBindResult(DoorBindState.LISTENING, port, ("127.0.0.1", "::1"))
            await _assert_refused_unread("127.0.0.1", port)
            await _assert_refused_unread("::1", port)
            for version in (4, 6):
                assert _bindable(_host_address(version), port), "no host address beyond loopback is bound"
        finally:
            await listener.close()

    _run(scenario)


@pytest.mark.parametrize("version", [4, 6])
def test_one_address_binds_it_beside_loopback(version: int) -> None:
    async def scenario() -> None:
        port = _free_port()
        address = _host_address(version)
        listener = DoorListener(_admitted())
        try:
            opened = await listener.open(DoorBind(port, DoorReach.ONE_ADDRESS, address))
            assert opened == DoorBindResult(DoorBindState.LISTENING, port, ("127.0.0.1", "::1", str(address)))
            await _assert_refused_unread("127.0.0.1", port)
            await _assert_refused_unread("::1", port)
            assert not _bindable(address, port)
            other_version = _host_address(10 - version)
            assert _bindable(other_version, port), "only the chosen address is bound beyond loopback"
        finally:
            await listener.close()

    _run(scenario)


@pytest.mark.parametrize("reach", [DoorReach.ALL_INTERFACES, DoorReach.THIS_COMPUTER_ONLY])
def test_a_port_another_listener_holds_is_port_in_use_and_binds_nothing(reach: DoorReach) -> None:
    async def scenario() -> None:
        port = _free_port()
        holder = DoorListener(_admitted())
        try:
            assert (await holder.open(DoorBind(port, DoorReach.THIS_COMPUTER_ONLY))).state is DoorBindState.LISTENING
            contender = DoorListener(_admitted())
            refused = await contender.open(DoorBind(port, reach))
            assert refused.state is DoorBindState.PORT_IN_USE
            assert refused.port == port
            assert refused.listening == ()
            assert refused.cause is not None
            assert contender.state == refused
            await _assert_refused_unread("127.0.0.1", port)
        finally:
            await holder.close()

    _run(scenario)


def test_a_port_a_plain_socket_holds_is_port_in_use() -> None:
    async def scenario() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as foreign:
            foreign.bind(("127.0.0.1", 0))
            foreign.listen()
            port = int(foreign.getsockname()[1])
            refused = await _second_bind(DoorBind(port, DoorReach.THIS_COMPUTER_ONLY))
            assert refused.state is DoorBindState.PORT_IN_USE
            assert refused.listening == ()

    _run(scenario)


@pytest.mark.parametrize("absent", _ABSENT_ADDRESSES, ids=str)
def test_an_absent_address_is_address_unavailable_and_loopback_keeps_listening(absent: DoorAddress) -> None:
    async def scenario() -> None:
        port = _free_port()
        states: list[DoorBindResult] = []
        listener = DoorListener(_admitted(), on_state=states.append, address_retry_seconds=0.05)
        try:
            opened = await listener.open(DoorBind(port, DoorReach.ONE_ADDRESS, absent))
            assert opened.state is DoorBindState.ADDRESS_UNAVAILABLE
            assert opened.listening == ("127.0.0.1", "::1")
            assert opened.cause is not None
            assert str(absent) in opened.cause
            await asyncio.sleep(0.2)
            assert listener.state == opened, "the address is tried again and is still absent"
            await _assert_refused_unread("127.0.0.1", port)
            await _assert_refused_unread("::1", port)
        finally:
            await listener.close()
        assert states == [opened, DoorBindResult(DoorBindState.CLOSED)]

    _run(scenario)


def test_any_other_bind_failure_names_its_cause() -> None:
    bind = DoorBind(_free_port(), DoorReach.THIS_COMPUTER_ONLY)
    failure = bind_failure(bind, ipaddress.IPv4Address("127.0.0.1"), OSError(errno.ENOBUFS, "no buffer space"))
    # Windows spells the code as its socket error (WSAENOBUFS); the cause carries the system's own name.
    cause = f"{errno.errorcode[errno.ENOBUFS]} binding 127.0.0.1"
    assert failure == DoorBindResult(DoorBindState.BIND_FAILED, bind.port, (), cause)


def test_the_listener_closes_reopens_and_rebinds_inside_the_process() -> None:
    async def scenario() -> None:
        port = _free_port()
        states: list[DoorBindResult] = []
        listener = DoorListener(_admitted(), on_state=states.append)
        try:
            assert (await listener.open(DoorBind(port))).state is DoorBindState.LISTENING
            await _assert_refused_unread("127.0.0.1", port)
            assert await listener.close() == DoorBindResult(DoorBindState.CLOSED)
            with pytest.raises(httpx.ConnectError):
                await _answer("127.0.0.1", port)
            assert (await listener.open(DoorBind(port))).state is DoorBindState.LISTENING
            await _assert_refused_unread("127.0.0.1", port)
            rebound = await listener.rebind(DoorBind(port, DoorReach.THIS_COMPUTER_ONLY))
            assert rebound == DoorBindResult(DoorBindState.LISTENING, port, ("127.0.0.1", "::1"))
            await _assert_refused_unread("::1", port)
            moved = _free_port()
            assert (await listener.rebind(DoorBind(moved))).listening == _WILDCARDS
            await _assert_refused_unread("127.0.0.1", moved)
            with pytest.raises(httpx.ConnectError):
                await _answer("127.0.0.1", port)
        finally:
            await listener.close()
        assert [state.state for state in states] == [
            DoorBindState.LISTENING,
            DoorBindState.CLOSED,
            DoorBindState.LISTENING,
            DoorBindState.LISTENING,
            DoorBindState.LISTENING,
            DoorBindState.CLOSED,
        ]

    _run(scenario)


@pytest.mark.parametrize("port", [80, 1023, 65536])
def test_a_port_outside_the_persons_range_is_refused(port: int) -> None:
    with pytest.raises(ValueError, match="1024"):
        DoorBind(port)


def test_a_door_without_its_control_connection_answers_503_unread() -> None:
    async def scenario() -> None:
        port = _free_port()
        admitted = False
        listener = DoorListener(door_application(lambda: admitted, DoorKeys(_no_runtime)))
        try:
            assert (await listener.open(DoorBind(port, DoorReach.THIS_COMPUTER_ONLY))).state is DoorBindState.LISTENING
            response = await _answer("127.0.0.1", port)
            assert (response.status_code, response.content) == (503, b"")
            admitted = True
            await _assert_refused_unread("127.0.0.1", port)
        finally:
            await listener.close()

    _run(scenario)


def test_the_switch_record_chooses_the_bind() -> None:
    switch = DoorSwitch(on=True, bind=DoorReach.ONE_ADDRESS, address="2001:db8::1", port=23000, revision=4)
    assert DoorBind.of(switch) == DoorBind(23000, DoorReach.ONE_ADDRESS, ipaddress.IPv6Address("2001:db8::1"))
    assert DoorBind.of(DoorSwitch(port=23000, revision=0)) == DoorBind(23000)
    with pytest.raises(ValueError):
        DoorBind.of(DoorSwitch(bind=DoorReach.ONE_ADDRESS, address="nowhere", port=23000, revision=1))


def test_the_switch_alone_opens_rebinds_and_closes_the_door_listener(tmp_path: Path) -> None:
    async def scenario() -> None:
        reported: list[dict[str, object]] = []
        door = DoorProcess(tmp_path, report=reported.append)
        port, moved = _free_port(), _free_port()
        on = DoorSwitch(on=True, bind=DoorReach.THIS_COMPUTER_ONLY, port=port, revision=1)
        try:
            assert (await door.follow_switch(on)).listening == ("127.0.0.1", "::1")
            # No registration has admitted this door, so it is reached and answers 503.
            assert (await _answer("::1", port)).status_code == 503
            rebound = await door.follow_switch(on.model_copy(update={"port": moved, "revision": 2}))
            assert rebound.port == moved
            assert (await _answer("127.0.0.1", moved)).status_code == 503
        finally:
            closed = await door.follow_switch(on.model_copy(update={"on": False, "revision": 3}))
        assert closed == DoorBindResult(DoorBindState.CLOSED)
        with pytest.raises(httpx.ConnectError):
            await _answer("127.0.0.1", moved)
        assert [item["state"] for item in reported] == ["listening", "listening", "closed"]

    _run(scenario)
