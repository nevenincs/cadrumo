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

import sys
import sysconfig
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from cadrumo_runtime.application.development_root import mark_development_root
from dev.runtime_lifecycle.caller_owned_root import (
    AcceptanceError,
    Programs,
    caller_owned_runtime,
    consumer_environment,
    require,
    run_cli,
)
from dev.runtime_lifecycle.proof_support import Profile, create_profile

from .evaluation import DriverMissingError

PROFILE_NAMES: Final = ("ladder-a", "ladder-b")
"""The synthetic profile pair every harness run creates."""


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


@contextmanager
def development_runtime(run_directory: Path, programs: Programs | None = None) -> Generator[DevelopmentRuntime]:
    """Start the runtime on a fresh marked root under ``run_directory`` and create profiles A and B."""
    programs = environment_programs() if programs is None else programs
    root = run_directory / "storage"
    root.mkdir(parents=True)
    mark_development_root(root)
    environment = consumer_environment(root)
    environment["CADRUMO_LOG_STDERR_LEVEL"] = "WARNING"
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
    """The door the stand-in started: its process, its loopback URL and the stand-in's reading of it."""

    process_id: int
    birth: float
    url: str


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

    @property
    def profile_names(self) -> tuple[str, str]:
        """Name the synthetic profile pair the stand-in can make keys for."""
        first, second = self.runtime.profiles
        return first.name, second.name

    def attach(self) -> None:
        """Make the desktop's sessionless application attach to the runtime."""
        raise DriverMissingError("the desktop's application attach")

    def spawn_door(self) -> StartedDoor:
        """Spawn the door in HTTP mode with its pipe, as the desktop host does."""
        self.attach()
        raise DriverMissingError("the door's start from the starter pipe")

    def register_door(self, door: StartedDoor) -> None:
        """Register the spawned door with the runtime as the desktop host does."""
        raise DriverMissingError("the door's registration")

    def set_switch(self, *, on: bool) -> None:
        """Turn the switch on or off from the stand-in's desktop person session."""
        raise DriverMissingError("the switch act")

    def add_key(self, profile: str, *, label: str) -> bytearray:
        """Add a key for the profile named ``profile`` by the real add act and return it from the real secret reply."""
        raise DriverMissingError("the key add act and its secret reply")

    def close(self) -> None:
        """End everything the stand-in started, the door first."""
        self._resources.close()
