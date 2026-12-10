"""The door's HTTP listener: its bind model, its typed bind result and its life inside one process.

While the listener is open it always listens on loopback, ``127.0.0.1`` and
``::1``, so an outside agent on the same computer can connect whatever the
host's firewall does. Its network reach is one of three: all interfaces (the
IPv4 and IPv6 wildcards, which take in loopback), one chosen address beside
loopback, or this computer only. It binds as chosen at once, on every system,
and reads no firewall state: whether another computer can reach a bound
address is the host's matter, explained elsewhere.

Each address is bound with exclusive use of the port, so no other program can
listen on the same address and port while the door holds it. A bind that
fails is reported as a typed state rather than raised: ``port_in_use`` when
another program holds the port, ``address_unavailable`` when the chosen
address is not present on this computer (loopback is kept and the address is
bound as soon as it appears), and ``bind_failed`` with its cause otherwise.

The listener opens, closes and rebinds inside the living process; whatever
drives it (the switch, the port and the reach the person chose) calls
:meth:`DoorListener.open`, :meth:`DoorListener.rebind` and
:meth:`DoorListener.close`.

No key can be verified yet, so the application this module serves refuses
every request with 401 and ``WWW-Authenticate: Bearer`` before it reads the
request's body, and no MCP code runs behind it.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import ipaddress
import socket
import sys
from collections.abc import Callable, Generator
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, override

import uvicorn
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Mount
from starlette.types import Receive, Scope, Send

type DoorAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

LOOPBACK_ADDRESSES: Final[tuple[DoorAddress, ...]] = (
    ipaddress.IPv4Address("127.0.0.1"),
    ipaddress.IPv6Address("::1"),
)
"""The addresses the door listens on whenever it listens, whatever reach was chosen."""

WILDCARD_ADDRESSES: Final[tuple[DoorAddress, ...]] = (
    ipaddress.IPv4Address(0),
    ipaddress.IPv6Address(0),
)
"""The IPv4 and IPv6 wildcards of the all-interfaces reach; each takes in its family's loopback."""

LOWEST_PORT: Final = 1024
"""The lowest port the person may choose; the ports below it are privileged on POSIX systems."""

ADDRESS_RETRY_SECONDS: Final = 2.0
"""How often an absent chosen address is bound again while loopback keeps listening."""

GRACEFUL_CLOSE_SECONDS: Final = 5
"""How long a closing listener lets requests in flight finish before it ends them."""

# Bind errors by meaning. On Windows a port another program holds for exclusive
# use, or one the system has reserved, refuses a bind with WSAEACCES rather than
# WSAEADDRINUSE.
if sys.platform == "win32":
    _PORT_IN_USE_CODES: Final = frozenset({errno.EADDRINUSE, errno.WSAEADDRINUSE, errno.WSAEACCES})
    _ADDRESS_UNAVAILABLE_CODES: Final = frozenset({errno.EADDRNOTAVAIL, errno.WSAEADDRNOTAVAIL})
    _FAMILY_UNSUPPORTED_CODES: Final = frozenset({errno.EAFNOSUPPORT, errno.WSAEAFNOSUPPORT})
else:
    _PORT_IN_USE_CODES: Final = frozenset({errno.EADDRINUSE})
    _ADDRESS_UNAVAILABLE_CODES: Final = frozenset({errno.EADDRNOTAVAIL})
    _FAMILY_UNSUPPORTED_CODES: Final = frozenset({errno.EAFNOSUPPORT})


class DoorReach(StrEnum):
    """Where, beyond loopback, the door can be reached."""

    ALL_INTERFACES = "all_interfaces"
    ONE_ADDRESS = "one_address"
    THIS_COMPUTER = "this_computer"


@dataclass(frozen=True, slots=True)
class DoorBind:
    """The port and the reach the door binds."""

    port: int
    reach: DoorReach = DoorReach.ALL_INTERFACES
    address: DoorAddress | None = None

    def __post_init__(self) -> None:
        """Refuse a port outside the person's range and an address that does not match the reach."""
        if not LOWEST_PORT <= self.port <= 65535:
            raise ValueError(f"the door's port must be between {LOWEST_PORT} and 65535")
        if (self.reach is DoorReach.ONE_ADDRESS) != (self.address is not None):
            raise ValueError("one address, and only that reach, names the address it binds")

    def addresses(self) -> tuple[tuple[DoorAddress, ...], DoorAddress | None]:
        """Return the addresses that must bind for the door to listen, and the chosen address beside them."""
        if self.reach is DoorReach.ALL_INTERFACES:
            return WILDCARD_ADDRESSES, None
        if self.address is None or self.address in LOOPBACK_ADDRESSES:
            return LOOPBACK_ADDRESSES, None
        return LOOPBACK_ADDRESSES, self.address


class DoorBindState(StrEnum):
    """The state of the door's listener after an open, a rebind, a close or an address that appeared."""

    LISTENING = "listening"
    ADDRESS_UNAVAILABLE = "address_unavailable"
    PORT_IN_USE = "port_in_use"
    BIND_FAILED = "bind_failed"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class DoorBindResult:
    """What the listener holds: its state, the addresses it listens on, and the cause of a failed bind."""

    state: DoorBindState
    port: int | None = None
    listening: tuple[str, ...] = ()
    cause: str | None = None


def _error_code(error: OSError) -> int | None:
    winerror = getattr(error, "winerror", None)
    return winerror if isinstance(winerror, int) else error.errno


def _cause(address: DoorAddress, error: OSError) -> str:
    code = _error_code(error)
    name = errno.errorcode.get(code, str(code)) if code is not None else type(error).__name__
    return f"{name} binding {address}"


def _bound_socket(address: DoorAddress, port: int) -> socket.socket:
    """Return a listening socket on ``address`` and ``port`` that no other program can share."""
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    host = str(address)
    sockaddr = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST)[0][4]
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # POSIX SO_REUSEADDR admits a rebind over connections in TIME_WAIT and
            # never a second listener on the same address and port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind(sockaddr)
        sock.listen(socket.SOMAXCONN)
        sock.setblocking(False)
    except BaseException:
        sock.close()
        raise
    return sock


def _ipv6_supported() -> bool:
    if not socket.has_ipv6:
        return False
    try:
        socket.socket(socket.AF_INET6, socket.SOCK_STREAM).close()
    except OSError as error:
        if _error_code(error) in _FAMILY_UNSUPPORTED_CODES:
            return False
        raise
    return True


def bind_failure(
    bind: DoorBind, address: DoorAddress, error: OSError, listening: tuple[str, ...] = ()
) -> DoorBindResult:
    """Return the typed result of ``error`` binding ``address``: ``port_in_use``, or ``bind_failed`` with its cause."""
    state = DoorBindState.PORT_IN_USE if _error_code(error) in _PORT_IN_USE_CODES else DoorBindState.BIND_FAILED
    return DoorBindResult(state, bind.port, listening, _cause(address, error))


class _QuietServer(uvicorn.Server):
    """A uvicorn server that leaves the process's signals to the door; several serve in one process."""

    @override
    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


@dataclass(slots=True)
class _Served:
    address: DoorAddress
    server: _QuietServer
    task: asyncio.Task[None]


def _uvicorn_config(application: Starlette) -> uvicorn.Config:
    return uvicorn.Config(
        application,
        http="h11",
        ws="none",
        lifespan="off",
        log_config=None,
        access_log=False,
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=GRACEFUL_CLOSE_SECONDS,
    )


class DoorListener:
    """The door's listener, opened, closed and rebound inside the living process."""

    def __init__(
        self,
        application: Starlette,
        *,
        on_state: Callable[[DoorBindResult], None] | None = None,
        address_retry_seconds: float = ADDRESS_RETRY_SECONDS,
    ) -> None:
        """Serve ``application`` once opened; ``on_state`` hears every state the listener reaches."""
        self._application = application
        self._on_state = on_state
        self._address_retry_seconds = address_retry_seconds
        self._served: list[_Served] = []
        self._retry: asyncio.Task[None] | None = None
        self._state = DoorBindResult(DoorBindState.CLOSED)

    @property
    def state(self) -> DoorBindResult:
        """Return the listener's present state."""
        return self._state

    def _settle(self, state: DoorBindResult) -> DoorBindResult:
        self._state = state
        if self._on_state is not None:
            self._on_state(state)
        return state

    def _listening(self) -> tuple[str, ...]:
        return tuple(str(served.address) for served in self._served)

    async def _serve(self, address: DoorAddress, sock: socket.socket) -> None:
        server = _QuietServer(_uvicorn_config(self._application))
        task = asyncio.create_task(server.serve(sockets=[sock]), name=f"cadrumo-mcp-door-{address}")
        # Held before it starts, so a close that interrupts the start still ends it.
        self._served.append(_Served(address, server, task))
        while not server.started:
            if task.done():
                task.result()
                raise RuntimeError(f"the door's server on {address} ended before it started")
            await asyncio.sleep(0.01)

    async def open(self, bind: DoorBind) -> DoorBindResult:
        """Bind as ``bind`` chooses, ending any earlier bind first, and return the typed result."""
        await self._end()
        required, chosen = bind.addresses()
        ipv6 = _ipv6_supported()
        sockets: list[tuple[DoorAddress, socket.socket]] = []
        for address in required:
            if address.version == 6 and not ipv6:
                continue
            try:
                sockets.append((address, _bound_socket(address, bind.port)))
            except OSError as error:
                for _, sock in sockets:
                    sock.close()
                return self._settle(bind_failure(bind, address, error))
        for address, sock in sockets:
            await self._serve(address, sock)
        if chosen is None:
            return self._settle(DoorBindResult(DoorBindState.LISTENING, bind.port, self._listening()))
        return await self._bind_chosen(bind, chosen)

    async def _bind_chosen(self, bind: DoorBind, chosen: DoorAddress) -> DoorBindResult:
        try:
            sock = _bound_socket(chosen, bind.port)
        except OSError as error:
            if _error_code(error) in _ADDRESS_UNAVAILABLE_CODES:
                state = DoorBindResult(
                    DoorBindState.ADDRESS_UNAVAILABLE, bind.port, self._listening(), _cause(chosen, error)
                )
                if self._retry is None:
                    self._retry = asyncio.create_task(
                        self._await_address(bind, chosen), name="cadrumo-mcp-door-address"
                    )
                return self._settle(state)
            return self._settle(bind_failure(bind, chosen, error, self._listening()))
        await self._serve(chosen, sock)
        return self._settle(DoorBindResult(DoorBindState.LISTENING, bind.port, self._listening()))

    async def _await_address(self, bind: DoorBind, chosen: DoorAddress) -> None:
        while self._state.state is DoorBindState.ADDRESS_UNAVAILABLE:
            await asyncio.sleep(self._address_retry_seconds)
            try:
                sock = _bound_socket(chosen, bind.port)
            except OSError as error:
                if _error_code(error) in _ADDRESS_UNAVAILABLE_CODES:
                    continue
                self._retry = None
                self._settle(bind_failure(bind, chosen, error, self._listening()))
                return
            await self._serve(chosen, sock)
            self._retry = None
            self._settle(DoorBindResult(DoorBindState.LISTENING, bind.port, self._listening()))

    async def rebind(self, bind: DoorBind) -> DoorBindResult:
        """Close the listener and bind again as ``bind`` chooses, without leaving the process."""
        return await self.open(bind)

    async def close(self) -> DoorBindResult:
        """Stop listening on every address; requests in flight finish within the graceful bound."""
        await self._end()
        return self._settle(DoorBindResult(DoorBindState.CLOSED))

    async def _end(self) -> None:
        retry, self._retry = self._retry, None
        if retry is not None:
            retry.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await retry
        served, self._served = self._served, []
        for item in served:
            item.server.should_exit = True
        for item in served:
            await item.task


async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
    await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)


def refusing_application() -> Starlette:
    """Return the door's application while no key can be verified: every request is refused unread."""
    return Starlette(routes=[Mount("/", app=_refuse)])
