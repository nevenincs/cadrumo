"""The door rungs' checks, on the real runtime, the stand-in, the real door and the SDK client.

The door and its keys are started once, by the first reachable rung that
needs them, and shared by the rest of the run. A check reads only tool calls,
tool results, HTTP status and body bytes; it never returns a key or a value
of the profile in its detail.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final

import anyio
from mcp.types.version import LATEST_MODERN_VERSION

from .catalogue import Rung
from .door_client import LEGACY_ERA, ProtocolEra, bearer, door_session, plain_post
from .evaluation import CheckOutcome, DriverMissingError, LadderCheckError, RungCheck
from .harness import DesktopStandIn, StartedDoor, development_runtime
from .verdicts import RungState

REQUIRED_TOOLS: Final = frozenset({"status", "describe", "execute", "result_page"})
"""The tools every key-admitted client is listed."""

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


@dataclass(slots=True)
class _Door:
    stand_in: DesktopStandIn
    started: StartedDoor
    keys: dict[str, bytearray]


class DoorRun:
    """Start the runtime, the stand-in and the door once, on the first rung that reaches them."""

    def __init__(self, run_directory: Path) -> None:
        """Keep the run directory; nothing starts until a reachable rung asks."""
        self.run_directory = run_directory
        self._resources = ExitStack()
        self._door: _Door | None = None
        self._failure: DriverMissingError | None = None

    def door(self) -> _Door:
        """Return the started door with a key of each profile; a step it cannot drive is raised every time."""
        if self._failure is not None:
            raise self._failure
        if self._door is None:
            try:
                runtime = self._resources.enter_context(development_runtime(self.run_directory / "harness"))
                stand_in = DesktopStandIn(runtime)
                self._resources.callback(stand_in.close)
                started = stand_in.start_door()
                stand_in.set_switch(on=True)
                first, second = runtime.profiles
                keys = {"a": stand_in.add_key(first, label="ladder-a"), "b": stand_in.add_key(second, label="ladder-b")}
            except DriverMissingError as error:
                self._failure = error
                raise
            self._door = _Door(stand_in, started, keys)
            for key in keys.values():
                self._resources.callback(key.__setitem__, slice(None), bytes(len(key)))
        return self._door

    def close(self) -> None:
        """End the door, the stand-in and the runtime, and wipe the keys."""
        self._resources.close()


def _key(door: _Door, name: str) -> str:
    return bytes(door.keys[name]).decode("ascii")


def _no_bearer(run: DoorRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.door()
        answer = anyio.run(plain_post, door.started.url)
        if answer.status != 401:
            raise LadderCheckError(f"a request with no Authorization got {answer.status}")
        return CheckOutcome(RungState.PASSED)

    return check


def _handshake(run: DoorRun, era: ProtocolEra) -> RungCheck:
    async def connect(url: str, key: str) -> str | None:
        async with door_session(url, key, era) as session:
            if era != "legacy":
                await session.tool_names()
            return session.protocol_version

    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.door()
        if anyio.run(connect, door.started.url, _key(door, "a")) is None:
            raise LadderCheckError(f"the {era} client agreed no protocol version")
        refused = anyio.run(partial(plain_post, door.started.url, headers=bearer(_key(door, "a") + "x")))
        if refused.status != 401:
            raise LadderCheckError(f"a wrong key got {refused.status} before any protocol byte")
        return CheckOutcome(RungState.PASSED)

    return check


def _tools(run: DoorRun) -> RungCheck:
    async def texts(url: str, key: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        async with door_session(url, key, LEGACY_ERA) as session:
            return await session.tool_names(), await session.tool_texts()

    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        door = run.door()
        names, listed = anyio.run(texts, door.started.url, _key(door, "a"))
        absent = REQUIRED_TOOLS - set(names)
        if absent:
            raise LadderCheckError(f"tools not listed: {', '.join(sorted(absent))}")
        hits = surface_hits(listed, door.keys.values())
        if hits:
            raise LadderCheckError(f"the tool surface carries: {', '.join(hits)}")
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
        door = run.door()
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


def _undriven(run: DoorRun, capability: str) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        run.door()
        raise DriverMissingError(capability)

    return check


def door_checks(run: DoorRun) -> Mapping[str, RungCheck]:
    """Return the check of every door rung, sharing one started door."""
    undriven: dict[str, str] = {
        "door.lifecycle": "the starter's reading of the door's parent and creation stamp",
        "door.registered": "the runtime's read of its door-class control connection",
        "door.listener": "the listener check across the switch",
        "key.refused-set": "the key form, to derive a malformed bearer, an unknown key id and a wrong secret",
        "key.admitted": "the runtime's report of a key-admitted session",
        "read.profile": "the seeded nonce of each profile",
        "read.sign-in-independent": "the sign-in states around the read",
        "write.readback": "the profile patch and the person-session readback",
        "person-acts.refused": "the person acts from the key-admitted session",
        "retire.switch-off": "the open stream across the switch",
        "retire.key-removed": "the key removal act",
        "retire.key-expired": "a key with a one-minute expiry",
        "retire.starter-exit": "the starter's exit",
        "activity.recorded": "the activity projection read",
        "reach.non-loopback": "the bind on all interfaces",
    }
    checks: dict[str, Callable[[Rung, frozenset[str]], CheckOutcome]] = {
        slug: _undriven(run, capability) for slug, capability in undriven.items()
    }
    checks["http.no-bearer"] = _no_bearer(run)
    checks["mcp.handshake.legacy"] = _handshake(run, LEGACY_ERA)
    checks["mcp.handshake.modern"] = _handshake(run, LATEST_MODERN_VERSION)
    checks["mcp.tools"] = _tools(run)
    checks["hygiene.no-key"] = _hygiene(run)
    return checks
