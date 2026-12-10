"""The door rungs' checks, on the real runtime, the stand-in, the real door and the SDK client.

The door and each stage of its provisioning are started once, by the first
reachable rung whose parts include them, and shared by the rest of the run. A check reads only tool calls,
tool results, HTTP status and body bytes; it never returns a key or a value
of the profile in its detail.
"""

from __future__ import annotations

import re
import socket
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Final, Protocol
from urllib.parse import urlsplit

import anyio
from mcp.types.version import LATEST_MODERN_VERSION

from .catalogue import Rung
from .door_client import LEGACY_ERA, TOOLS_LIST, ProtocolEra, bearer, door_session, plain_post
from .evaluation import CheckOutcome, DriverMissingError, LadderCheckError, PartMissingError, RungCheck
from .harness import DesktopStandIn, DoorReading, StartedDoor, development_runtime
from .parts import DOOR_HTTP, DOOR_PIPE, DOOR_REGISTRATION, KEY_ADD, KEY_SECRET_REPLY, SWITCH, Part, missing_parts
from .product_facts import ProductFacts
from .verdicts import RungState

REQUIRED_TOOLS: Final = frozenset({"status", "describe", "execute", "result_page"})
"""The tools every key-admitted client is listed."""

LISTENER_SECONDS: Final = 30.0
"""How long the door may take to open or close its listener after the switch changes, or to exit."""

SURFACE_WORDS: Final = re.compile(r"(?i)\b(?:api[ _-]?keys?|switch|bind|port|console|terminal)\b")
"""Words no tool name, description or schema may carry."""


def surface_hits(texts: Iterable[str], keys: Iterable[bytes | bytearray]) -> tuple[str, ...]:
    """Return the forbidden words, and a marker per key, that ``texts`` carry; never the key itself."""
    hits: list[str] = []
    materials = [bytes(key) for key in keys if key]
    for text in texts:
        hits.extend(match.group(0).lower() for match in SURFACE_WORDS.finditer(text))
        encoded = text.encode("utf-8")
        hits.extend("key-material" for key in materials if key in encoded)
    return tuple(dict.fromkeys(hits))


def files_holding(directory: Path, keys: Iterable[bytes | bytearray]) -> tuple[str, ...]:
    """Return the run-relative files under ``directory`` that hold the bytes of any key."""
    materials = [bytes(key) for key in keys if key]
    holding: list[str] = []
    for path in sorted(item for item in directory.rglob("*") if item.is_file()):
        content = path.read_bytes()
        if any(key in content for key in materials):
            holding.append(path.relative_to(directory).as_posix())
    return tuple(holding)


class StandIn(Protocol):
    """The starter's steps the ladder drives the door through; see :class:`DesktopStandIn`."""

    @property
    def profile_names(self) -> tuple[str, str]:
        """Name the synthetic profile pair."""
        ...

    def spawn_door(self) -> StartedDoor:
        """Spawn the door with its pipe."""
        ...

    def register_door(self, door: StartedDoor) -> None:
        """Register the spawned door with the runtime."""
        ...

    def set_switch(self, *, on: bool) -> None:
        """Turn the switch on or off."""
        ...

    def add_key(self, profile: str, *, label: str) -> bytearray:
        """Add a key for ``profile`` and return it."""
        ...

    def read_door(self, door: StartedDoor) -> DoorReading:
        """Read the started door's parent and creation stamp as the starter reads them."""
        ...

    def end_door(self) -> int:
        """End the starter's hold on the door, as its exit does, and return the door's exit code."""
        ...


type StandInFactory = Callable[[ExitStack, Path], StandIn]
"""Open the runtime and the stand-in on the run's resources."""


def desktop_stand_in(resources: ExitStack, run_directory: Path) -> StandIn:
    """Start the runtime on a marked development root and attach the desktop stand-in to it."""
    runtime = resources.enter_context(development_runtime(run_directory / "harness"))
    stand_in = DesktopStandIn(runtime)
    resources.callback(stand_in.close)
    return stand_in


@dataclass(slots=True)
class _Door:
    stand_in: StandIn
    started: StartedDoor
    keys: dict[str, bytearray] = field(default_factory=dict)
    registered: bool = False
    switched_on: bool = False


class DoorRun:
    """Start the runtime, the stand-in and the door once, then provision each stage a rung's parts include.

    The stages are the door's start, its registration, the switch and a key
    of each profile. A rung asks only for the stages its parts name, so a
    rung that needs no key never depends on the key acts. A stage whose part
    the product lacks raises :class:`PartMissingError` naming it; a stage the
    product carries but the stand-in cannot drive raises the same
    :class:`DriverMissingError` every time it is asked for.
    """

    def __init__(
        self, run_directory: Path, facts: ProductFacts, open_stand_in: StandInFactory = desktop_stand_in
    ) -> None:
        """Keep the run directory and the product's facts; nothing starts until a reachable rung asks."""
        self.run_directory = run_directory
        self.facts = facts
        self._open = open_stand_in
        self._resources = ExitStack()
        self._door: _Door | None = None
        self._stand_in: StandIn | None = None
        self._failures: dict[str, DriverMissingError] = {}

    def _stage(self, name: str, parts: tuple[Part, ...], act: Callable[[], None]) -> None:
        missing = missing_parts(parts, self.facts)
        if missing:
            raise PartMissingError(missing[0])
        failure = self._failures.get(name)
        if failure is not None:
            raise failure
        try:
            act()
        except DriverMissingError as error:
            self._failures[name] = error
            raise

    def door(self) -> _Door:
        """Return the started door: the runtime, the stand-in and the door spawned with its pipe."""
        if self._door is None:

            def start() -> None:
                if self._stand_in is None:
                    self._stand_in = self._open(self._resources, self.run_directory)
                self._door = _Door(self._stand_in, self._stand_in.spawn_door())

            self._stage("door", (DOOR_HTTP, DOOR_PIPE), start)
        if self._door is None:
            raise DriverMissingError("the door's start")
        return self._door

    def registered(self) -> _Door:
        """Return the door, registered with the runtime as the desktop host registers it."""
        door = self.door()
        if not door.registered:

            def register() -> None:
                door.stand_in.register_door(door.started)
                door.registered = True

            self._stage("registered", (DOOR_REGISTRATION,), register)
        return door

    def switched(self) -> _Door:
        """Return the door with the switch on."""
        door = self.door()
        if not door.switched_on:

            def switch_on() -> None:
                door.stand_in.set_switch(on=True)
                door.switched_on = True

            self._stage("switched", (SWITCH,), switch_on)
        return door

    def keyed(self) -> _Door:
        """Return the door with a key of each profile, made by the real add act."""
        door = self.door()
        if not door.keys:

            def add_keys() -> None:
                first, second = door.stand_in.profile_names
                for name, profile in (("a", first), ("b", second)):
                    key = door.stand_in.add_key(profile, label=f"ladder-{name}")
                    self._resources.callback(key.__setitem__, slice(None), bytes(len(key)))
                    door.keys[name] = key

            self._stage("keyed", (KEY_ADD, KEY_SECRET_REPLY), add_keys)
        return door

    def provision(self, rung: Rung) -> _Door:
        """Start the door and provision exactly the stages ``rung``'s parts include."""
        door = self.door()
        if DOOR_REGISTRATION in rung.parts:
            self.registered()
        if SWITCH in rung.parts:
            self.switched()
        if KEY_ADD in rung.parts:
            self.keyed()
        return door

    def retire(self) -> int:
        """End the started door as its starter's exit does; a later rung starts and provisions a fresh one."""
        door = self.door()
        self._door = None
        for key in door.keys.values():
            key[:] = bytes(len(key))
        return door.stand_in.end_door()

    def close(self) -> None:
        """End the door, the stand-in and the runtime, and wipe the keys."""
        self._resources.close()


def _key(door: _Door, name: str) -> str:
    return bytes(door.keys[name]).decode("ascii")


def _no_bearer(run: DoorRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.provision(rung)
        answer = anyio.run(plain_post, door.started.url)
        if answer.status != 401:
            raise LadderCheckError(f"a request with no Authorization got {answer.status}")
        return CheckOutcome(RungState.PASSED)

    return check


def _handshake(run: DoorRun, era: ProtocolEra) -> RungCheck:
    async def connect(url: str, key: str) -> str | None:
        async with door_session(url, key, era) as session:
            if era != LEGACY_ERA:
                # The sessionless era proves the per-request key binding by discovery and one call.
                if "status" not in await session.tool_names():
                    raise LadderCheckError("the sessionless client was not listed the status tool")
                if (await session.call("status", {})).is_error:
                    raise LadderCheckError("the sessionless client's status call was refused")
            return session.protocol_version

    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.provision(rung)
        if anyio.run(connect, door.started.url, _key(door, "a")) is None:
            raise LadderCheckError(f"the {era} client agreed no protocol version")
        refused = anyio.run(partial(plain_post, door.started.url, headers=bearer(_key(door, "a") + "x")))
        if refused.status != 401:
            raise LadderCheckError(f"a wrong key got {refused.status} before any protocol byte")
        if b"jsonrpc" in refused.body:
            raise LadderCheckError("a wrong key's refusal carried a protocol message")
        return CheckOutcome(RungState.PASSED)

    return check


def _tools(run: DoorRun) -> RungCheck:
    async def texts(url: str, key: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        async with door_session(url, key, LEGACY_ERA) as session:
            return await session.tool_names(), await session.tool_texts()

    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.provision(rung)
        names, listed = anyio.run(texts, door.started.url, _key(door, "a"))
        absent = REQUIRED_TOOLS - set(names)
        if absent:
            raise LadderCheckError(f"tools not listed: {', '.join(sorted(absent))}")
        hits = surface_hits(listed, door.keys.values())
        if hits:
            raise LadderCheckError(f"the tool surface carries: {', '.join(hits)}")
        unlisted = anyio.run(partial(plain_post, door.started.url, payload=TOOLS_LIST))
        if unlisted.status != 401:
            raise LadderCheckError(f"a tool listing with no key got {unlisted.status}")
        sub_checks: dict[str, tuple[RungState, str]] = {}
        if "surface-pin" in reachable:
            planted = surface_hits((*listed, "planted switch"), ())
            sub_checks["surface-pin"] = (
                (RungState.PASSED, "") if "switch" in planted else (RungState.FAIL, "a planted word was not found")
            )
        return CheckOutcome(RungState.PASSED, sub_checks=sub_checks)

    return check


def _hygiene(run: DoorRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.provision(rung)
        holding = files_holding(run.run_directory, door.keys.values())
        if holding:
            raise LadderCheckError(f"{len(holding)} run files hold a key")
        sub_checks: dict[str, tuple[RungState, str]] = {}
        if "planted-line" in reachable:
            planted = run.run_directory / "planted" / "planted.log"
            planted.parent.mkdir(parents=True, exist_ok=True)
            planted.write_bytes(b"planted " + bytes(door.keys["a"]) + b"\n")
            try:
                found = files_holding(planted.parent, door.keys.values())
            finally:
                planted.unlink()
            sub_checks["planted-line"] = (
                (RungState.PASSED, "") if found else (RungState.FAIL, "a planted line was not found")
            )
        return CheckOutcome(RungState.PASSED, sub_checks=sub_checks)

    return check


def _accepts(url: str) -> bool:
    address = urlsplit(url)
    if address.hostname is None or address.port is None:
        raise LadderCheckError("the door's URL names no host and port")
    try:
        with socket.create_connection((address.hostname, address.port), timeout=2):
            return True
    except OSError:
        return False


def _until_accepts(url: str, accepting: bool) -> bool:
    """Wait until the door's port accepts, or refuses, within the listener bound."""
    deadline = time.monotonic() + LISTENER_SECONDS
    while time.monotonic() < deadline:
        if _accepts(url) is accepting:
            return True
        time.sleep(0.25)
    return False


def _lifecycle(run: DoorRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.provision(rung)
        reading = door.stand_in.read_door(door.started)
        if reading.parent != reading.starter:
            raise LadderCheckError("the door's parent is not its starter")
        if reading.birth != door.started.birth:
            raise LadderCheckError("the door's creation stamp is not the one its starter read at spawn")
        if not reading.running:
            raise LadderCheckError("the door exited while its starter lives")
        return CheckOutcome(RungState.PASSED)

    return check


def _registered(run: DoorRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        # The stand-in's registration returns only once the door reports the control connection the runtime admitted.
        door = run.provision(rung)
        if not door.registered:
            raise LadderCheckError("the door was not registered")
        if not door.stand_in.read_door(door.started).running:
            raise LadderCheckError("the registered door exited")
        return CheckOutcome(RungState.PASSED)

    return check


def _listener(run: DoorRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.provision(rung)
        url = door.started.url
        if not _until_accepts(url, True):
            raise LadderCheckError("the switch is on and the door's port does not accept")
        door.stand_in.set_switch(on=False)
        door.switched_on = False
        if not _until_accepts(url, False):
            raise LadderCheckError("the switch is off and the door's port still accepts")
        if not door.stand_in.read_door(door.started).running:
            raise LadderCheckError("the door exited when the switch went off")
        run.switched()
        if not _until_accepts(url, True):
            raise LadderCheckError("the switch is on again and the door's port does not accept")
        return CheckOutcome(RungState.PASSED)

    return check


def _starter_exit(run: DoorRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.provision(rung)
        url = door.started.url
        exit_code = run.retire()
        if exit_code != 0:
            raise LadderCheckError(f"the door exited with {exit_code} when its starter went")
        if _accepts(url):
            raise LadderCheckError("the door's port still accepts after its starter went")
        return CheckOutcome(RungState.PASSED)

    return check


def _undriven(run: DoorRun, capability: str) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        run.provision(rung)
        raise DriverMissingError(capability)

    return check


def door_checks(run: DoorRun) -> Mapping[str, RungCheck]:
    """Return the check of every door rung, sharing one started door."""
    undriven: dict[str, str] = {
        "key.refused-set": "the key form, to derive a malformed bearer, an unknown key id and a wrong secret",
        "key.admitted": "the runtime's report of a key-admitted session",
        "read.profile": "the seeded nonce of each profile",
        "read.sign-in-independent": "the sign-in states around the read",
        "write.readback": "the profile patch and the person-session readback",
        "person-acts.refused": "the person acts from the key-admitted session",
        "retire.switch-off": "the open stream across the switch",
        "retire.key-removed": "the key removal act",
        "retire.key-expired": "a key with a one-minute expiry",
        "activity.recorded": "the activity projection read",
        "reach.non-loopback": "the bind on all interfaces",
    }
    checks: dict[str, Callable[[Rung, frozenset[str]], CheckOutcome]] = {
        slug: _undriven(run, capability) for slug, capability in undriven.items()
    }
    checks["door.lifecycle"] = _lifecycle(run)
    checks["door.registered"] = _registered(run)
    checks["door.listener"] = _listener(run)
    checks["retire.starter-exit"] = _starter_exit(run)
    checks["http.no-bearer"] = _no_bearer(run)
    checks["mcp.handshake.legacy"] = _handshake(run, LEGACY_ERA)
    checks["mcp.handshake.modern"] = _handshake(run, LATEST_MODERN_VERSION)
    checks["mcp.tools"] = _tools(run)
    checks["hygiene.no-key"] = _hygiene(run)
    return checks
