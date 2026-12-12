"""The ladder's real components: a runtime on a marked development root, a synthetic profile pair, the stand-in.

The runtime is this environment's own ``cadrumo-runtime`` started on a fresh
storage root under the run directory, marked as a development root. Profiles
A and B are created through the person-facing command line with random
passwords that travel only on standard input. The development desktop
stand-in attaches to that runtime, spawns the real door with its pipe and
registers it exactly as the desktop host does; where the product does not yet
offer a step of that sequence the stand-in names the step it cannot drive.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import sysconfig
import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import cadrumo
from cadrumo_client.contracts.service_access import DoorBind
from cadrumo_client.transport.door_admission import register_door
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_mcp.mcp.runtime_admission import (
    DOOR_MODULE,
    DOOR_REGISTRATION_SECONDS,
    DOOR_SECRET_BYTES,
    open_runtime_connection,
)
from cadrumo_runtime.adapters.service_verification import native_process_identity
from cadrumo_runtime.application.development_root import declare_development_door, mark_development_root
from dev.runtime_lifecycle.caller_owned_root import (
    AcceptanceError,
    Programs,
    caller_owned_runtime,
    consumer_environment,
    require,
    run_cli,
)
from dev.runtime_lifecycle.proof_support import Profile, create_profile

from .desktop_acts import DesktopPerson, attach

PROFILE_NAMES: Final = ("ladder-a", "ladder-b")
"""The synthetic profile pair every harness run creates."""

_FRAME_SECONDS: Final = 10.0
_STOP_SECONDS: Final = 30.0
_NO_WINDOW: Final = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def environment_programs() -> Programs:
    """Return this environment's ``aeat``, ``cadrumo-runtime`` and ``cadrumo-mcp`` entries."""
    scripts = Path(sysconfig.get_path("scripts"))
    suffix = ".exe" if sys.platform == "win32" else ""
    return Programs(
        *((scripts / f"{name}{suffix}").resolve(strict=True) for name in ("aeat", "cadrumo-runtime", "cadrumo-mcp"))
    )


@dataclass(frozen=True, slots=True)
class DevelopmentRuntime:
    """A running runtime on a marked development root, with its synthetic profile pair."""

    programs: Programs
    root: Path
    environment: dict[str, str]
    ready: dict[str, Any]
    profiles: tuple[Profile, Profile]


def _profile_ids(programs: Programs, environment: dict[str, str]) -> dict[str, UUID]:
    code, document = run_cli(
        programs, {**environment, "CADRUMO_CLI_REVEAL_IDENTIFIERS": "true"}, "config", "profile", "list"
    )
    require(code == 0, "the profile listing was refused")
    listing = document.get("result")
    rows = listing.get("profiles") if isinstance(listing, dict) else None
    if not isinstance(rows, list):
        raise AcceptanceError("the profile listing has no rows")
    identities: dict[str, UUID] = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("bucket_id"), str):
            identities[row["name"]] = UUID(row["bucket_id"])
    return identities


def product_environment(root: Path) -> dict[str, str]:
    """Return the runtime's environment for ``root``, its children loading the product source this ladder judges.

    The ladder reads the product's facts from the packages it imported; the
    runtime, the door and every command it starts import the same source tree
    first, so a run from a source snapshot judges that snapshot and not an
    editable install the environment points elsewhere.
    """
    environment = consumer_environment(root)
    environment["PYTHONPATH"] = str(Path(cadrumo.__file__).resolve().parents[1])
    return environment


@contextmanager
def development_runtime(run_directory: Path, programs: Programs | None = None) -> Generator[DevelopmentRuntime]:
    """Start the runtime on a fresh marked root under ``run_directory`` and create profiles A and B."""
    programs = environment_programs() if programs is None else programs
    root = run_directory / "storage"
    root.mkdir(parents=True)
    mark_development_root(root)
    declare_development_door(root, DOOR_MODULE)
    environment = product_environment(root)
    environment["CADRUMO_LOG_STDERR_LEVEL"] = "WARNING"
    # A checkout resolves its published authority through this root; a package carries it at its own path.
    authority_root = os.environ.get("CADRUMO_AUTHORITY_ROOT")
    if authority_root is not None:
        environment["CADRUMO_AUTHORITY_ROOT"] = authority_root
    with caller_owned_runtime(programs, environment, run_directory / "runtime.log") as runtime:
        ready = runtime.ready()
        created = [create_profile(programs, environment, name) for name in PROFILE_NAMES]
        identities = _profile_ids(programs, environment)
        require(set(identities) == set(PROFILE_NAMES), "the root does not hold exactly the profile pair")
        first, second = (
            Profile(item.name, item.password, identities[item.name], ((item.name, str(identities[item.name]), False),))
            for item in created
        )
        yield DevelopmentRuntime(programs, root, environment, ready, (first, second))


@dataclass(frozen=True, slots=True)
class StartedDoor:
    """The door the stand-in started: its process, its platform creation stamp, and its loopback URL.

    The URL names the port the stand-in's switch will choose; nothing listens
    there until the switch is on.
    """

    process_id: int
    birth: int
    url: str


@dataclass(frozen=True, slots=True)
class DoorReading:
    """The starter's kernel reading of the door it started: its parent, its creation stamp and the starter itself."""

    parent: int
    birth: int
    starter: int
    running: bool


def native_interpreter() -> Path:
    """Return the interpreter process itself, as the runtime runs; a Windows venv redirector would parent the door.

    On POSIX a virtual environment's interpreter is a link that runs as the base
    image; on Windows it is a redirector process, so the base image is started
    and named the environment by ``__PYVENV_LAUNCHER__``.
    """
    return Path(sys.base_prefix) / "python.exe" if sys.platform == "win32" else Path(sys.executable)


def _owner() -> str:
    if sys.platform == "win32":
        from cadrumo_client.transport.windows_native_io import current_windows_owner_sid

        return current_windows_owner_sid()
    return str(os.getuid())


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class _DoorChild:
    """The door process the stand-in started, on a loop of its own, its pipe held and its state lines read."""

    def __init__(self, command: tuple[str, ...], environment: dict[str, str], log: Path) -> None:
        self._loop = asyncio.new_event_loop()
        self._unclaimed: list[dict[str, Any]] = []
        self._exit: int | None = None
        with log.open("ab") as errors:
            self.process = self._loop.run_until_complete(
                asyncio.create_subprocess_exec(
                    *command,
                    env=environment,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=errors,
                    creationflags=_NO_WINDOW,
                )
            )

    def hand(self, record: bytes | bytearray) -> None:
        """Write one record on the starter pipe."""
        stdin = self.process.stdin
        if stdin is None:
            raise AcceptanceError("the door's starter pipe was not opened")
        stdin.write(record)
        self._loop.run_until_complete(stdin.drain())

    def await_state(self, name: str, value: str, *, seconds: float) -> dict[str, Any]:
        """Return the first state line not yet claimed whose ``name`` is ``value``, or fail when none arrives in time.

        Lines read while awaiting another state stay for a later claim, since the
        door reports its admission and its listener independently.
        """
        for document in self._unclaimed:
            if document.get(name) == value:
                self._unclaimed.remove(document)
                return document
        stdout = self.process.stdout
        if stdout is None:
            raise AcceptanceError("the door's state lines were not piped")
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                line = self._loop.run_until_complete(asyncio.wait_for(stdout.readline(), remaining))
            except TimeoutError:
                break
            if not line:
                break
            document = json.loads(line)
            if not isinstance(document, dict):
                continue
            if document.get(name) == value:
                return document
            self._unclaimed.append(document)
        raise AcceptanceError(f"the door reported no {name} {value!r}; door exit {self.process.returncode}")

    def end(self) -> int:
        """Close the starter pipe, the door's stop signal, and wait for its exit; a second call returns it again."""
        if self._exit is not None:
            return self._exit
        try:
            if self.process.stdin is not None:
                self.process.stdin.close()
            try:
                self._exit = self._loop.run_until_complete(asyncio.wait_for(self.process.wait(), _STOP_SECONDS))
                return self._exit
            except TimeoutError:
                self.process.kill()
                self._loop.run_until_complete(asyncio.wait_for(self.process.wait(), _STOP_SECONDS))
                raise AcceptanceError("the door did not exit when its starter pipe closed") from None
        finally:
            self._loop.close()


class DesktopStandIn:
    """Do what the desktop host does for the door: attach, spawn the door with its pipe, register it.

    Each step is separate, so that a rung provisions only what its parts
    include. A step raises :class:`DriverMissingError` naming the host step the
    product carries but the stand-in cannot yet drive; the stand-in is
    extended in the change that lands that step.
    """

    def __init__(self, runtime: DevelopmentRuntime) -> None:
        """Bind the stand-in to the runtime it attaches to."""
        self.runtime = runtime
        self._resources = ExitStack()
        self._attach: VerifiedConnection | None = None
        self._door: _DoorChild | None = None
        self._secret: bytearray | None = None
        self._port = _free_port()
        self._persons: dict[str, DesktopPerson] = {}

    @property
    def profile_names(self) -> tuple[str, str]:
        """Name the synthetic profile pair the stand-in can make keys for."""
        first, second = self.runtime.profiles
        return first.name, second.name

    @property
    def profile_ids(self) -> tuple[str, str]:
        """Identify the synthetic profile pair, as a client names them in an operation's payload."""
        first, second = self.runtime.profiles
        return str(first.profile_id), str(second.profile_id)

    @property
    def door(self) -> _DoorChild:
        """Return the door the stand-in started."""
        if self._door is None:
            raise AcceptanceError("the stand-in started no door")
        return self._door

    def attach(self) -> None:
        """Make the desktop's sessionless application attach to the runtime."""
        if self._attach is not None:
            return
        connection = self._connection()
        try:
            attach(connection)
        except BaseException:
            connection.close()
            raise
        self._resources.callback(connection.close)
        self._attach = connection

    def _connection(self) -> VerifiedConnection:
        return open_runtime_connection(self.runtime.root.resolve(), deadline=time.monotonic() + _FRAME_SECONDS)

    def person(self, profile: str) -> DesktopPerson:
        """Return the person signed in to the profile named ``profile`` on a desktop connection of their own.

        The runtime holds one signed-in person, as the desktop does, so a sign-in to another profile signs the
        current person out first.
        """
        person = self._persons.get(profile)
        if person is None:
            self.sign_out()
            match = [item for item in self.runtime.profiles if item.name == profile]
            if not match:
                raise AcceptanceError(f"no synthetic profile is named {profile!r}")
            person = self._persons[profile] = DesktopPerson.sign_in(self._connection(), match[0])
            self._resources.callback(person.close)
        return person

    def detach(self) -> None:
        """Close the attach, as the desktop's exit does; the runtime then revokes the door."""
        if self._attach is not None:
            self._attach.close()
            self._attach = None

    def spawn_door(self) -> StartedDoor:
        """Spawn the door in HTTP mode as the desktop's own child, and hand it a registration secret on its pipe."""
        self.attach()
        environment = dict(self.runtime.environment)
        if sys.platform == "win32":
            # The interpreter process itself, told its environment as the venv redirector tells the runtime.
            environment["__PYVENV_LAUNCHER__"] = sys.executable
        command = (str(native_interpreter()), "-m", DOOR_MODULE, "--http", "--starter-pipe")
        door = self._door = _DoorChild(command, environment, self.runtime.root.parent / "door.log")
        self._resources.callback(door.end)
        self.hand_secret()
        process = door.process
        born = native_process_identity(process.pid, _owner()).born
        return StartedDoor(process.pid, born, f"http://127.0.0.1:{self._port}/mcp")

    def hand_secret(self) -> None:
        """Write a fresh registration secret on the door's starter pipe, as the desktop does before it registers."""
        self._secret = bytearray(secrets.token_bytes(DOOR_SECRET_BYTES))
        self.door.hand(self._secret)

    def register_door(self, door: StartedDoor) -> None:
        """Register the spawned door on the attach, and wait for the door to report its control connection."""
        if self._attach is None or self._secret is None:
            raise AcceptanceError("register the door after the stand-in attached and spawned it")
        secret, self._secret = self._secret, None
        register_door(self._attach, door.process_id, door.birth, secret, deadline=time.monotonic() + _FRAME_SECONDS)
        self.door.await_state("admission", "registered", seconds=DOOR_REGISTRATION_SECONDS + _FRAME_SECONDS)

    def read_door(self, door: StartedDoor) -> DoorReading:
        """Read the door's parent and creation stamp from the kernel, as the desktop reads its own child."""
        running = self.door.process.returncode is None
        identity = native_process_identity(door.process_id, _owner())
        return DoorReading(identity.parent_pid, identity.born, os.getpid(), running)

    def end_door(self) -> int:
        """Exit as the desktop does: close the door's pipe, the person sessions and the attach; return the door's exit.

        A later door is started by a desktop that attaches and signs in again.
        """
        exit_code = self.door.end()
        self.sign_out()
        self.detach()
        return exit_code

    @property
    def port(self) -> int:
        """Return the port the stand-in's switch chooses."""
        return self._port

    def set_switch(self, *, on: bool, bind: DoorBind = DoorBind.THIS_COMPUTER_ONLY) -> None:
        """Turn the switch on or off with ``bind`` on the stand-in's port, as the first profile's desktop person."""
        first, _ = self.profile_names
        switched = self.person(first).set_switch(on=on, port=self._port, bind=bind)
        if switched.on is not on:
            raise AcceptanceError("the switch act did not leave the switch as asked")

    def add_key(self, profile: str, *, label: str) -> bytearray:
        """Add a key for the profile named ``profile`` by the real add act and return it from the real secret reply."""
        return self.person(profile).add_key(label)

    def remove_key(self, profile: str, *, label: str) -> None:
        """Remove the key labelled ``label`` of the profile named ``profile`` by the real remove act."""
        self.person(profile).remove_key(label)

    def sign_out(self) -> None:
        """End every person's session, as signing out of the desktop does; a later act signs in again."""
        persons, self._persons = self._persons, {}
        for person in persons.values():
            person.close()

    def close(self) -> None:
        """End everything the stand-in started, the door first."""
        self._resources.close()
