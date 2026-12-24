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
:meth:`DoorListener.open` (again, to rebind) and :meth:`DoorListener.close`.

MCP is served at :data:`MCP_PATH` with the same server and tools as the stdio
mode, behind a bearer key on every request (:class:`DoorKeys`). The bearer's
form is judged by the door alone; a request without a key of the current form,
or with a key anywhere in its URL, is refused at once. Each key is verified by
the runtime on a ticketed door connection of its own before any MCP code runs
for the request. A refusal of the credential itself (a key absent, removed,
expired or not matching, or no bearer of the current form) is the same 401
with ``WWW-Authenticate: Bearer``, no reason and no body read. A refusal that
says nothing of the key, because the runtime or its key store cannot answer
now, is 503 with ``Retry-After`` instead, so an agent waits rather than asks
for a new key; a use the person has switched off or narrowed is a bare 403
(:func:`door_refusal`). Neither Host nor Origin is checked, and
no CORS header or OAuth metadata is served.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hmac
import io
import ipaddress
import math
import socket
import sys
import threading
import time
from collections.abc import Callable, Generator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Final, override
from uuid import UUID

import uvicorn
from pydantic import SecretBytes
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from cadrumo.adapters.persistence.storage.custody.api_key_form import API_KEY_PREFIX, parse_api_key
from cadrumo.core.async_cleanup import await_cancellation_complete
from cadrumo_client.contracts import service_access
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.contracts import RefusalError
from cadrumo_client.contracts.service_access import DoorSwitch
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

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


def _uvicorn_config(application: ASGIApp) -> uvicorn.Config:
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
        application: ASGIApp,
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


KEY_IDLE_SECONDS: Final = 12 * 60 * 60.0
"""How long a key's runtime connection, session and MCP sessions are kept with no request of that key in flight.

A person works through a key all day, so its session stays warm that long; a
removed key, a door switched off or any other runtime retirement still ends it
at once.
"""
_KEY_FRAME_SECONDS: Final = 10.0
_IDLE_SWEEP_SECONDS: Final = 30.0
_BEARER: Final = b"bearer"
_AUTHORIZATION: Final = b"authorization"


RETRY_AFTER_SECONDS: Final = 2
"""How long a transient refusal asks the agent to wait before it presents its key again."""

_TRANSIENT_DENIALS: Final = frozenset(
    {
        AccessDenialCode.KEY_STORE_UNAVAILABLE.value,
        AccessDenialCode.SUBJECT_BUSY.value,
        AccessDenialCode.RUNTIME_CHANGED.value,
        AccessDenialCode.STORAGE_UNAVAILABLE.value,
        AccessDenialCode.CUSTODY_UNAVAILABLE.value,
        AccessDenialCode.CUSTODY_RECOVERING.value,
        AccessDenialCode.CLOCK_UNTRUSTED.value,
        AccessDenialCode.CLOCK_INVALID.value,
        AccessDenialCode.PROFILE_LOCKED.value,
        AccessDenialCode.OS_SESSION_UNAVAILABLE.value,
        AccessDenialCode.DOOR_UNAVAILABLE.value,
        AccessDenialCode.CONNECTION_MISMATCH.value,
        AccessDenialCode.AUTHENTICATION_REQUIRED.value,
        AccessDenialCode.SESSION_INACTIVE.value,
        AutomationCustodyCode.UNAVAILABLE.value,
        AutomationCustodyCode.CONFLICT.value,
    }
)
"""Key refusals of a condition on the runtime's side that a later request can find cleared."""

_DENIED_DENIALS: Final = frozenset(
    {
        AccessDenialCode.AUTOMATION_SUSPENDED.value,
        AccessDenialCode.DOOR_SWITCHED_OFF.value,
        AccessDenialCode.PRIVILEGE_EXPANSION.value,
    }
)
"""Refusals the person chose: the key is sound, and neither a new key nor a retry soon is admitted."""


@dataclass(frozen=True, slots=True)
class DoorRefusal:
    """Why the door refused a request before its key was admitted.

    ``status`` is 401 when the key cannot be used, 403 when the person denies
    its use, and 503 when the runtime cannot answer now; only a 503 has
    ``retry_after``, the whole seconds to wait.
    """

    status: int = 401
    retry_after: int | None = None


CREDENTIAL_REFUSAL: Final = DoorRefusal()
DENIED_REFUSAL: Final = DoorRefusal(status=403)
TRANSIENT_REFUSAL: Final = DoorRefusal(status=503, retry_after=RETRY_AFTER_SECONDS)


def _seconds_until(instant: datetime) -> int:
    return max(1, math.ceil((instant - datetime.now(UTC)).total_seconds()))


def door_refusal(error: RefusalError | FrontendRefusedError | OSError) -> DoorRefusal:
    """Classify a refusal met while the runtime verified a key: unusable key (401), denied (403) or transient (503).

    A transport refusal never speaks of the key, so it is always transient. A
    refusal not named here stays a credential refusal, so the door never
    invites a retry the runtime would not honour.
    """
    if isinstance(error, (OSError, RefusalError)):
        return TRANSIENT_REFUSAL
    if error.reason in _DENIED_DENIALS:
        return DENIED_REFUSAL
    if error.reason not in _TRANSIENT_DENIALS:
        return CREDENTIAL_REFUSAL
    releases_by = error.holder_releases_by
    if releases_by is not None:
        return DoorRefusal(status=503, retry_after=_seconds_until(releases_by))
    return TRANSIENT_REFUSAL


async def _refuse(scope: Scope, receive: Receive, send: Send, refusal: DoorRefusal = CREDENTIAL_REFUSAL) -> None:
    """Answer a refusal before a key was admitted: no reason and no body, whatever its cause.

    An unusable key is the one 401 with ``WWW-Authenticate: Bearer``; a denied
    one is a bare 403; a transient one is 503 with ``Retry-After``.
    """
    if refusal.retry_after is not None:
        await _unavailable(scope, receive, send, refusal.retry_after)
        return
    if refusal.status == 403:
        await Response(status_code=403)(scope, receive, send)
        return
    await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)


async def _unavailable(scope: Scope, receive: Receive, send: Send, retry_after: int = RETRY_AFTER_SECONDS) -> None:
    await Response(status_code=503, headers={"Retry-After": str(retry_after)})(scope, receive, send)


def presented_key(scope: Scope) -> tuple[UUID, bytearray] | None:
    """Return the key id and the whole key of the request's one bearer, judged by form alone, or ``None``.

    A key anywhere in the URL refuses the request, whatever its header says.
    """
    query = scope.get("query_string", b"")
    path = scope.get("raw_path") or str(scope.get("path", "")).encode("utf-8", "replace")
    if API_KEY_PREFIX in query or API_KEY_PREFIX in path:
        return None
    values = [value for name, value in scope.get("headers", ()) if name.lower() == _AUTHORIZATION]
    if len(values) != 1:
        return None
    scheme, _, token = values[0].partition(b" ")
    if scheme.lower() != _BEARER:
        return None
    parsed = parse_api_key(SecretBytes(token))
    if parsed is None:
        return None
    return parsed[0], bytearray(token)


def _wipe(buffer: bytearray) -> None:
    buffer[:] = bytes(len(buffer))


class _KeyBinding:
    """One key in use: its runtime connection and session, its adapter, and the MCP sessions opened with it.

    The MCP session manager is the key's own, so an MCP session id is found
    only under the key that opened it.
    """

    def __init__(self, key_id: UUID, client: FrontendClient) -> None:
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
        from mcp.server.transport_security import TransportSecuritySettings

        from .runtime_adapter import RuntimeMcpAdapter
        from .server import build_server

        self.key_id = key_id
        self.client = client
        self.adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=client, door=True)
        # The bearer is no ambient credential, so neither Host nor Origin is checked.
        self.manager = StreamableHTTPSessionManager(
            build_server(self.adapter),
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            # An MCP session lives as long as its key's binding, not the library's half hour.
            session_idle_timeout=KEY_IDLE_SECONDS,
        )
        self.in_flight = 0
        # The keys of the requests being served, each matched by the runtime and wiped when its request ends.
        self.presented: list[bytearray] = []
        self.last_used = time.monotonic()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._closing: asyncio.Task[None] | None = None

    @property
    def live(self) -> bool:
        """Whether the key's session and connection still stand."""
        return self._closing is None and not self.client.connection_closed and self.client.holds_session

    async def start(self) -> None:
        """Run the key's MCP session manager until the binding closes."""
        started = asyncio.Event()

        async def run() -> None:
            async with self.manager.run():
                started.set()
                await self._stop.wait()

        self._task = asyncio.create_task(run(), name="cadrumo-mcp-door-key")
        waiting = asyncio.create_task(started.wait())
        await asyncio.wait({self._task, waiting}, return_when=asyncio.FIRST_COMPLETED)
        if not started.is_set():
            waiting.cancel()
            self._task.result()

    def close(self) -> asyncio.Task[None]:
        """End the key's open MCP streams, then its adapter and runtime connection; once."""
        if self._closing is None:
            self._closing = asyncio.create_task(self._close(), name="cadrumo-mcp-door-key-close")
        return self._closing

    async def _close(self) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(Exception):
                await self._task
        await self.adapter.close()
        await asyncio.to_thread(self.client.close)


class DoorKeys:
    """The keys in use at the door: one runtime connection, one key session and one MCP session manager per key.

    Every request presents its key again; the runtime verifies it before any
    MCP code runs for that request, and the door keeps no secret between
    requests. Two clients of one key share its connection, which carries one
    exchange at a time: their requests take turns on it, and none holds it
    while it waits for an operation to settle. A key's connection ends when the runtime retires its
    session, when the connection is lost, and when no request of the key came
    for :data:`KEY_IDLE_SECONDS`.
    """

    def __init__(self, connect: Callable[[], VerifiedConnection], *, idle_seconds: float = KEY_IDLE_SECONDS) -> None:
        """Open each key's connection with ``connect``, a ticketed door connection to the runtime."""
        self._connect = connect
        self._idle_seconds = idle_seconds
        self._bindings: dict[UUID, _KeyBinding] = {}
        # A key whose connection is being opened, so its other first requests wait for that one connection.
        self._opening: dict[UUID, asyncio.Task[_KeyBinding | DoorRefusal]] = {}
        self._sweeper: asyncio.Task[None] | None = None

    def _open_client(self, key_id: UUID, key: bytearray) -> FrontendClient | DoorRefusal:
        try:
            connection = self._connect()
        except (RefusalError, FrontendRefusedError, OSError):
            # No key was presented: whatever refused the connection, it says nothing of the key.
            _wipe(key)
            return TRANSIENT_REFUSAL
        try:
            return FrontendClient.on_door_key(connection, key_id, key, deadline=time.monotonic() + _KEY_FRAME_SECONDS)
        except (RefusalError, FrontendRefusedError, OSError) as error:
            connection.close()
            return door_refusal(error)
        except BaseException:
            connection.close()
            raise
        finally:
            _wipe(key)

    async def _open(self, key_id: UUID, key: bytearray) -> _KeyBinding | DoorRefusal:
        client = await asyncio.to_thread(self._open_client, key_id, key)
        if isinstance(client, DoorRefusal):
            return client
        binding = _KeyBinding(key_id, client)
        loop = asyncio.get_running_loop()

        def retired() -> None:
            loop.call_soon_threadsafe(self._retire, binding)

        try:
            await binding.start()
        except BaseException:
            await binding.close()
            raise
        client.subscribe_session_retirement(retired)
        if self._sweeper is None:
            self._sweeper = asyncio.create_task(self._sweep(), name="cadrumo-mcp-door-idle")
        return binding

    def _retire(self, binding: _KeyBinding) -> None:
        if self._bindings.get(binding.key_id) is binding:
            del self._bindings[binding.key_id]
        binding.close()

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(min(_IDLE_SWEEP_SECONDS, self._idle_seconds))
            deadline = time.monotonic() - self._idle_seconds
            for binding in tuple(self._bindings.values()):
                if binding.in_flight == 0 and binding.last_used <= deadline:
                    self._retire(binding)

    async def _opened(self, key_id: UUID, key: bytearray) -> _KeyBinding | DoorRefusal:
        try:
            opened = await self._open(key_id, key)
            if not isinstance(opened, DoorRefusal):
                self._bindings[key_id] = opened
            return opened
        finally:
            del self._opening[key_id]

    async def _admitted(self, key_id: UUID, key: bytearray) -> _KeyBinding | DoorRefusal:
        """Return the key's binding with this request's key verified, or why it was refused.

        A key not yet in use opens its connection without holding up any other
        key's requests; the key's other first requests wait for that one
        connection and then present their own key on it.
        """
        while True:
            binding = self._bindings.get(key_id)
            if binding is not None and not binding.live:
                self._retire(binding)
                binding = None
            if binding is not None:
                break
            opening = self._opening.get(key_id)
            if opening is None:
                opening = self._opening[key_id] = asyncio.create_task(
                    self._opened(key_id, key), name="cadrumo-mcp-door-key-open"
                )
                # A request that goes away leaves its connection to be opened for the key's next one.
                opening.add_done_callback(lambda done: done.cancelled() or done.exception())
                return await asyncio.shield(opening)
            try:
                await asyncio.wait({opening})
            except BaseException:
                _wipe(key)
                raise
        try:
            async with binding.adapter.turn():
                standing = binding.presented[-1] if binding.presented else None
                if standing is not None and not hmac.compare_digest(standing, key):
                    # A key has one secret, and the runtime matched the one a served request holds, so
                    # this one cannot match. The runtime judges every frame of the session by the secret
                    # last presented for it: presenting this one would have it refuse the served requests.
                    return CREDENTIAL_REFUSAL
                # A request that goes away is still answered by the runtime before its key is wiped.
                await await_cancellation_complete(
                    asyncio.to_thread(
                        binding.client.present_door_key, key_id, key, deadline=time.monotonic() + _KEY_FRAME_SECONDS
                    ),
                    task_name="mcp-door-key-present",
                )
        except (RefusalError, FrontendRefusedError, OSError) as error:
            if not binding.live:
                # The runtime retired the session or lost the connection, as when it restarts:
                # the next request opens a fresh binding and gets the key's own answer.
                self._retire(binding)
                return TRANSIENT_REFUSAL
            return door_refusal(error)
        finally:
            _wipe(key)
        if not binding.live:
            self._retire(binding)
            return TRANSIENT_REFUSAL
        return binding

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve one request at the MCP path: verify its bearer, then hand it to its key's MCP session manager."""
        presented = presented_key(scope) if scope["type"] == "http" else None
        if presented is None:
            await _refuse(scope, receive, send)
            return
        key_id, key = presented
        # A standing stream holds no request of the key's connection, so it keeps no key.
        kept = None if scope.get("method") == "GET" else bytearray(key)
        try:
            binding = await self._admitted(key_id, key)
            if isinstance(binding, DoorRefusal):
                await _refuse(scope, receive, send, binding)
                return
            binding.in_flight += 1
            if kept is not None:
                binding.presented.append(kept)
            try:
                await binding.manager.handle_request(scope, receive, send)
            finally:
                binding.presented[:] = [held for held in binding.presented if held is not kept]
                binding.in_flight -= 1
                binding.last_used = time.monotonic()
        finally:
            if kept is not None:
                _wipe(kept)

    async def close(self) -> None:
        """End every key's streams and runtime connection."""
        if self._sweeper is not None:
            self._sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._sweeper
            self._sweeper = None
        if self._opening:
            await asyncio.wait(tuple(self._opening.values()))
        bindings, self._bindings = tuple(self._bindings.values()), {}
        await asyncio.gather(*(binding.close() for binding in bindings))


def door_application(admitted: Callable[[], bool], keys: DoorKeys) -> ASGIApp:
    """Return the door's application: 503 while not ``admitted``, otherwise MCP at its path behind the bearer.

    No answer before a key is verified reads the request's body.
    """

    async def answer(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        if not admitted():
            await _unavailable(scope, receive, send)
            return
        if scope.get("path") == MCP_PATH:
            await keys(scope, receive, send)
            return
        await _refuse(scope, receive, send)

    return answer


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
        self._keys = DoorKeys(self._admission.connect)
        self._listener = DoorListener(
            door_application(lambda: self._admission.admitted, self._keys),
            on_state=lambda state: report(asdict(state)),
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
            await self._keys.close()
            await asyncio.to_thread(self._admission.revoke)
