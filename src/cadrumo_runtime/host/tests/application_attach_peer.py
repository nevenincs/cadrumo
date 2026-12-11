"""A process that plays the desktop window, or its hold child, against a test runtime.

The test starts this module through a parent that exits at once, so the desktop
process does not descend from the runtime under test, as the real desktop does
not. The desktop reads one command per line on standard input and answers one
JSON line on standard output:

- ``attach``: send the application attach on its attach connection, opening it first.
- ``close``: close the attach connection.
- ``login <profile> <definition>``: sign in by password on the attach connection with the
  desktop frontend and describe ``definition``; the password is the next input line.
- ``hold <profile> <definition>``: start a hold child that does the same; the password
  is the next input line.

End of input ends the process.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Final, cast
from uuid import UUID, uuid4

from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.tests.process_support import fixture_arguments, fixture_environment, native_python
from cadrumo_client.contracts.contracts import ClientHello, RefusalError
from cadrumo_client.contracts.operation_access import OperationContract, OperationContractReply
from cadrumo_client.contracts.profile_access import AccessRefusal, ProfileLogin, ProfileStatus
from cadrumo_client.contracts.service_access import (
    ApplicationAttach,
    ApplicationAttached,
    DoorSwitch,
    DoorSwitchOff,
    DoorSwitchState,
    ServiceConnect,
)
from cadrumo_client.transport.door_admission import (
    connect_door,
    follow_door_switch,
    register_door,
    request_door_ticket,
)
from cadrumo_client.transport.framing import VerifiedConnection

PEER_MODULE: Final = "cadrumo_runtime.host.tests.application_attach_peer"
"""This module, as the test and the peer itself start it."""
_SECONDS = 5.0
_LOGIN_SECONDS = 75.0


async def _start(*arguments: str, stdin: int, stdout: int) -> asyncio.subprocess.Process:
    """Start this module again under the interpreter process itself, never through a launcher that would parent it."""
    return await asyncio.create_subprocess_exec(
        str(native_python()),
        *fixture_arguments(PEER_MODULE, *arguments),
        stdin=stdin,
        stdout=stdout,
        env=fixture_environment(),
    )


def _answer(document: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(document) + "\n")
    sys.stdout.flush()


def _connect(root: Path, namespace: str, version: str) -> VerifiedConnection:
    if sys.platform == "win32":
        from cadrumo_client.transport.windows import WindowsEndpoint

        endpoint = WindowsEndpoint(storage_root=root)
    else:
        from cadrumo_client.transport.posix_endpoint import PosixEndpoint

        endpoint = PosixEndpoint(storage_root=root, namespace=Path(namespace), create_namespace=False)
    return VerifiedConnection(
        endpoint.connect(timeout=_SECONDS),
        expected=ClientHello(product_version=version, storage_identity=endpoint.storage_identity),
        deadline=time.monotonic() + _SECONDS,
    )


def _attach(connection: VerifiedConnection) -> dict[str, object]:
    request = ApplicationAttach(request_id=uuid4())
    try:
        with connection.held_exchange(request, request.request_id, deadline=time.monotonic() + _SECONDS) as held:
            reply = held.reply().root
    except RefusalError as refused:
        return {"refused": refused.reason.value}
    if isinstance(reply, ApplicationAttached):
        return {"attached": str(reply.connection_id)}
    if isinstance(reply, AccessRefusal):
        return {"refusal": reply.code.value}
    return {"unexpected": type(reply).__name__}


def _switch_off(connection: VerifiedConnection) -> dict[str, object]:
    """Turn the door's switch off on the attached connection, as the desktop application does."""
    request = DoorSwitchOff(request_id=uuid4())
    try:
        with connection.held_exchange(request, request.request_id, deadline=time.monotonic() + _SECONDS) as held:
            reply = held.reply().root
    except RefusalError as refused:
        return {"refused": refused.reason.value}
    if isinstance(reply, DoorSwitchState):
        return {"switch": [reply.switch.on, reply.switch.revision]}
    if isinstance(reply, AccessRefusal):
        return {"refusal": reply.code.value}
    return {"unexpected": type(reply).__name__}


def _sign_in_and_describe(connection: VerifiedConnection, profile: UUID, definition: str) -> dict[str, object]:
    password = bytearray(sys.stdin.readline().rstrip("\n").encode())
    request = ProfileLogin.model_validate(
        {
            "request_id": uuid4(),
            "profile_id": profile,
            "method": "password",
            "frontend": OperationFrontendProjection.DESKTOP,
        }
    )
    try:
        status = connection.login(request, password, deadline=time.monotonic() + _LOGIN_SECONDS)
    except RefusalError as refused:
        return {"login_refused": refused.reason.value}
    if not isinstance(status, ProfileStatus) or status.status.session_id is None:
        return {"login": type(status).__name__}
    reply = connection.operation(
        OperationContract(
            request_id=uuid4(), profile_id=profile, session_id=status.status.session_id, definition_id=definition
        ),
        deadline=time.monotonic() + _LOGIN_SECONDS,
    )
    if isinstance(reply, OperationContractReply):
        return {"described": reply.contract.definition_id}
    if isinstance(reply, AccessRefusal):
        return {"refusal": reply.code.value}
    return {"unexpected": type(reply).__name__}


def _hold_child(arguments: list[str], profile: str, definition: str) -> dict[str, object]:
    password = sys.stdin.readline().encode()

    async def run() -> dict[str, object]:
        child = await _start(
            "hold", *arguments, profile, definition, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )
        output, _ = await asyncio.wait_for(child.communicate(password), timeout=_LOGIN_SECONDS + 30)
        reply = cast("dict[str, object]", json.loads(output.decode().splitlines()[-1]))
        return {"hold_pid": child.pid, **reply}

    return asyncio.run(run())


class _DoorChild:
    """The door this desktop started, as its own child, with its input and output held by the desktop."""

    def __init__(self, arguments: list[str]) -> None:
        self._loop = asyncio.new_event_loop()
        self._process = self._loop.run_until_complete(
            _start("door", *arguments, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        )
        self.pid = self._process.pid
        self.relay("")

    def relay(self, line: str) -> dict[str, object]:
        """Hand the door one command line and return its answer; an empty line reads its first answer."""
        process = self._process
        if process.stdin is None or process.stdout is None:
            raise RuntimeError("the door's pipes are not held")
        stdin, stdout = process.stdin, process.stdout

        async def exchange() -> bytes:
            if line:
                stdin.write(line.encode() + b"\n")
                await stdin.drain()
            return await asyncio.wait_for(stdout.readline(), timeout=_SECONDS * 6)

        return cast("dict[str, object]", json.loads(self._loop.run_until_complete(exchange())))

    def close(self) -> None:
        """Close the door's input, its signal to exit, and wait for it."""
        if self._process.stdin is not None:
            self._process.stdin.close()
        self._loop.run_until_complete(asyncio.wait_for(self._process.wait(), timeout=_SECONDS * 6))
        self._loop.close()


def _service(root: Path, namespace: str, version: str, profile: str, service_id: str) -> dict[str, object]:
    """Ask, on a fresh connection, to register as the named installed service."""
    connection = _connect(root, namespace, version)
    request = ServiceConnect(request_id=uuid4(), profile_id=UUID(profile), service_id=service_id)
    try:
        with connection.held_exchange(request, request.request_id, deadline=time.monotonic() + _SECONDS) as held:
            reply = held.reply().root
    except RefusalError as refused:
        return {"refused": refused.reason.value}
    finally:
        connection.close()
    return {"unexpected": type(reply).__name__}


def _register(attach: VerifiedConnection | None, door: _DoorChild | None, born: str, secret: str) -> dict[str, object]:
    if attach is None or door is None:
        return {"unexpected": "no attach or no door"}
    try:
        reply = register_door(
            attach, door.pid, int(born), bytearray.fromhex(secret), deadline=time.monotonic() + _SECONDS
        )
    except RefusalError as refused:
        return {"refused": refused.reason.value}
    return {"registered": str(reply.registration_id)}


def _door(root: Path, namespace: str, version: str) -> None:
    """Run as the door: open connections by registration secret or ticket, and mint tickets on the first."""
    _answer({"pid": os.getpid()})
    connections: list[VerifiedConnection] = []
    heard: list[DoorSwitch] = []
    for line in sys.stdin:
        if not line.strip():
            continue
        command, *rest = line.split()
        try:
            if command == "connect":
                connection = _connect(root, namespace, version)
                try:
                    connected = connect_door(
                        connection,
                        "registration" if rest[0] == "registration" else "ticket",
                        bytearray.fromhex(rest[1]),
                        deadline=time.monotonic() + _SECONDS,
                    )
                except BaseException:
                    connection.close()
                    raise
                connections.append(connection)
                if connected.control:
                    follow_door_switch(connection, heard.append)
                _answer({"connected": len(connections) - 1, "control": connected.control})
            elif command == "heard":
                # The pushed switch records, as the door's listener receives them.
                deadline = time.monotonic() + _SECONDS
                while len(heard) < int(rest[0]) and time.monotonic() < deadline:
                    time.sleep(0.05)
                _answer({"heard": [[item.on, item.revision] for item in heard]})
            elif command == "ticket":
                issued, secret = request_door_ticket(connections[int(rest[0])], deadline=time.monotonic() + _SECONDS)
                _answer({"ticket": secret.hex(), "ticket_id": str(issued.ticket_id)})
                secret[:] = bytes(len(secret))
            elif command == "attach":
                _answer(_attach(connections[int(rest[0])]))
        except RefusalError as refused:
            _answer({"refused": refused.reason.value})


def _desktop(root: Path, namespace: str, version: str) -> None:
    _answer({"pid": os.getpid()})
    attach: VerifiedConnection | None = None
    door: _DoorChild | None = None
    for line in sys.stdin:
        if not line.strip():
            continue
        command, *rest = line.split()
        if command == "attach":
            if attach is None:
                attach = _connect(root, namespace, version)
            answer = _attach(attach)
            if "attached" not in answer:
                attach.close()
                attach = None
            _answer(answer)
        elif command == "close":
            if attach is not None:
                attach.close()
                attach = None
            _answer({"closed": True})
        elif command == "login":
            if attach is None:
                attach = _connect(root, namespace, version)
            _answer(_sign_in_and_describe(attach, UUID(rest[0]), rest[1]))
        elif command == "hold":
            _answer(_hold_child([str(root), namespace, version], rest[0], rest[1]))
        elif command == "service":
            _answer(_service(root, namespace, version, rest[0], rest[1]))
        elif command == "door":
            door = _DoorChild([str(root), namespace, version])
            _answer({"door_pid": door.pid})
        elif command == "switch_off":
            _answer(_switch_off(attach) if attach is not None else {"unexpected": "no attach"})
        elif command == "register":
            _answer(_register(attach, door, rest[0], rest[1]))
        elif command == "to_door":
            _answer(door.relay(" ".join(rest)) if door is not None else {"unexpected": "no door"})
    if door is not None:
        door.close()


def main(arguments: list[str]) -> None:
    """Run as the orphaning parent, the desktop, its hold child or its door."""
    mode, *rest = arguments
    if mode == "orphan":

        async def orphan() -> None:
            # Hand the test's own pipes to the desktop and leave it without a parent, at once and with no cleanup.
            await _start(*rest, stdin=sys.stdin.fileno(), stdout=sys.stdout.fileno())
            os._exit(0)

        asyncio.run(orphan())
        return
    root, namespace, version = Path(rest[0]), rest[1], rest[2]
    if mode == "desktop":
        _desktop(root, namespace, version)
    elif mode == "door":
        _door(root, namespace, version)
    elif mode == "hold":
        connection = _connect(root, namespace, version)
        try:
            _answer(_sign_in_and_describe(connection, UUID(rest[3]), rest[4]))
        finally:
            connection.close()


if __name__ == "__main__":
    main(sys.argv[1:])
