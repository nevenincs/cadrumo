"""The door: started from the desktop's pipe, admitted at the runtime, listening while the switch is on.

The desktop starts the door as its own child with ``--http --starter-pipe`` and
keeps the door's standard input open as the starter pipe. The pipe carries
fixed-length records of :data:`DOOR_SECRET_BYTES` bytes, each a fresh
registration secret: the first after the desktop attaches, another whenever it
registers the door again, as after a runtime restart. On each record the door
opens its control connection at the runtime by that secret, replacing any it
held. The pipe's close is the stop signal: the door closes its listener, ends
its connections and exits. A door started without a pipe reads its end at once
and exits.

The runtime pushes the switch record on the control connection; it alone
opens, rebinds and closes the listener (:meth:`DoorProcess.follow_switch`).
While the door holds no control connection, before its registration or after
the runtime revoked it, every request is answered 503.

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

No key can be verified yet, so an admitted door refuses every request with
401 and ``WWW-Authenticate: Bearer`` before it reads the request's body, and
no MCP code runs behind it.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import io
import ipaddress
import socket
import sys
import threading
from collections.abc import Callable, Generator
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final, override

import uvicorn
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Mount
from starlette.types import Receive, Scope, Send

from cadrumo_client.contracts import service_access
from cadrumo_client.contracts.service_access import DoorSwitch

from .runtime_admission import DOOR_SECRET_BYTES, DoorAdmission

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

MCP_PATH: Final = "/mcp"
"""The path an outside agent's MCP client posts to: the MCP SDK's streamable-HTTP path."""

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


@dataclass(frozen=True, slots=True)
class DoorBind:
    """The port and the reach the door binds."""

    port: int
    reach: service_access.DoorBind = service_access.DoorBind.ALL_INTERFACES
    address: DoorAddress | None = None

    @classmethod
    def of(cls, switch: DoorSwitch) -> DoorBind:
        """Return the bind the switch record chooses; an address that is no IP address is a ``ValueError``."""
        address = None if switch.address is None else ipaddress.ip_address(switch.address)
        return cls(switch.port, switch.bind, address)

    def __post_init__(self) -> None:
        """Refuse a port outside the person's range and an address that does not match the reach."""
        if not LOWEST_PORT <= self.port <= 65535:
            raise ValueError(f"the door's port must be between {LOWEST_PORT} and 65535")
        if (self.reach is service_access.DoorBind.ONE_ADDRESS) != (self.address is not None):
            raise ValueError("one address, and only that reach, names the address it binds")

    def addresses(self) -> tuple[tuple[DoorAddress, ...], DoorAddress | None]:
        """Return the addresses that must bind for the door to listen, and the chosen address beside them."""
        if self.reach is service_access.DoorBind.ALL_INTERFACES:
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

    async def refuse(self, result: DoorBindResult) -> DoorBindResult:
        """End any bind and hold ``result``, the failure of a bind that could not be attempted."""
        await self._end()
        return self._settle(result)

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


def door_application(admitted: Callable[[], bool]) -> Starlette:
    """Return the door's application: 503 while not ``admitted``, otherwise 401 until a key can be verified.

    Neither answer reads the request's body.
    """

    async def answer(scope: Scope, receive: Receive, send: Send) -> None:
        if not admitted():
            await Response(status_code=503)(scope, receive, send)
            return
        await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)

    # MCP is served at its streamable-HTTP path once keys are verified; until then every path answers alike.
    return Starlette(routes=[Mount(MCP_PATH, app=answer), Mount("/", app=answer)])


class DoorAdmissionState(StrEnum):
    """What the door reports of its admission at the runtime."""

    REGISTERED = "registered"
    UNREGISTERED = "unregistered"
    REVOKED = "revoked"


def read_starter_pipe(pipe: io.BufferedIOBase, deliver: Callable[[bytearray | None], None]) -> None:
    """Deliver each whole record of ``pipe`` as a registration secret, then ``None`` at its end.

    A record cut short by the end is wiped and not delivered.
    """
    while True:
        record = bytearray(DOOR_SECRET_BYTES)
        view = memoryview(record)
        filled = 0
        while filled < DOOR_SECRET_BYTES:
            read = pipe.readinto(view[filled:])
            if not read:
                break
            filled += read
        view.release()
        if filled < DOOR_SECRET_BYTES:
            record[:] = bytes(DOOR_SECRET_BYTES)
            deliver(None)
            return
        deliver(record)


class DoorProcess:
    """The started door: its admission at the runtime, its listener, and the switch that drives the listener."""

    def __init__(self, root: Path, *, report: Callable[[dict[str, object]], None]) -> None:
        """Admit against the runtime that owns ``root``; ``report`` hears every state, one document each."""
        self._report = report
        self._loop: asyncio.AbstractEventLoop | None = None
        self._switches: asyncio.Queue[DoorSwitch] = asyncio.Queue()
        self._admission = DoorAdmission(root, on_switch=self._switched, on_revoked=self._revoked)
        self._listener = DoorListener(
            door_application(lambda: self._admission.admitted), on_state=lambda state: report(asdict(state))
        )

    def _switched(self, switch: DoorSwitch) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._switches.put_nowait, switch)

    async def _follow_switches(self) -> None:
        followed: DoorSwitch | None = None
        while True:
            switch = await self._switches.get()
            # A record that changes nothing the listener holds, such as a new revision alone, leaves it bound.
            if (
                followed is not None
                and switch.model_copy(update={"revision": followed.revision}) == followed
                and self._listener.state.state is not DoorBindState.BIND_FAILED
            ):
                continue
            followed = switch
            await self.follow_switch(switch)

    def _revoked(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._report, {"admission": DoorAdmissionState.REVOKED.value})

    async def _register(self, secret: bytearray) -> None:
        registered = await asyncio.to_thread(self._admission.register, secret)
        state = DoorAdmissionState.REGISTERED if registered else DoorAdmissionState.UNREGISTERED
        self._report({"admission": state.value})

    async def follow_switch(self, switch: DoorSwitch) -> DoorBindResult:
        """Open, rebind or close the listener as the runtime's switch record says; the only driver of the listener."""
        if not switch.on:
            return await self._listener.close()
        try:
            bind = DoorBind.of(switch)
        except ValueError:
            return await self._listener.refuse(
                DoorBindResult(DoorBindState.BIND_FAILED, switch.port, (), "no IP address")
            )
        return await self._listener.open(bind)

    async def run(self, pipe: io.BufferedIOBase) -> None:
        """Register by each secret the starter pipe carries, and end everything when the pipe closes."""
        self._loop = loop = asyncio.get_running_loop()
        secrets: asyncio.Queue[bytearray | None] = asyncio.Queue()
        threading.Thread(
            target=read_starter_pipe,
            args=(pipe, lambda record: loop.call_soon_threadsafe(secrets.put_nowait, record)),
            name="cadrumo-mcp-door-pipe",
            daemon=True,
        ).start()
        registering: asyncio.Task[None] | None = None
        following = asyncio.create_task(self._follow_switches(), name="cadrumo-mcp-door-switch")
        try:
            while (secret := await secrets.get()) is not None:
                if registering is not None:
                    self._admission.abort()
                    await registering
                registering = asyncio.create_task(self._register(secret), name="cadrumo-mcp-door-registration")
        finally:
            if registering is not None:
                self._admission.abort()
                await registering
            following.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await following
            if self._listener.state.state is not DoorBindState.CLOSED:
                await self._listener.close()
            await asyncio.to_thread(self._admission.revoke)
