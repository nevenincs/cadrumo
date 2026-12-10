"""Ask a real runtime which door frames it serves, by sending each one and reading what it does.

A frame of the contracts is part of the protocol before any runtime serves it:
until then the runtime's dispatch guard ends the connection with the refusal
check :data:`NOT_SERVED_CHECK` and writes no reply. A frame counts as served
when the runtime answers it with anything else: a reply of any kind, a typed
refusal, a different refusal check, or no answer within the bound while the
connection stays open. The guard's check is read from the runtime's own
diagnostic stream, the one place it shows.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Final, Protocol
from uuid import uuid4

import psutil
from pydantic import BaseModel, ConfigDict

from cadrumo_client.contracts.contracts import ClientHello, RefusalError
from cadrumo_client.contracts.service_access import DoorRegistration, DoorTicketRequest, KeyVerification
from cadrumo_client.transport.frame_io import read_document, write_document
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.posix_endpoint import PosixEndpoint
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_runtime.application.development_root import mark_development_root
from dev.runtime_lifecycle.caller_owned_root import Programs, caller_owned_runtime, require

from .harness import product_environment

NOT_SERVED_CHECK: Final = "door_frame_not_served"
"""The refusal check of the runtime's dispatch guard for a door frame it does not serve yet."""
_ANSWER_SECONDS: Final = 5.0
_LOG_SECONDS: Final = 5.0


class _AnyReply(BaseModel):
    """Any document the runtime writes back; its shape does not matter, only that it came."""

    model_config = ConfigDict(extra="allow", frozen=True)


def door_frames() -> tuple[BaseModel, ...]:
    """Return one instance of each door frame the ladder's parts are detected from, with synthetic values."""
    born = int(psutil.Process().create_time() * 1_000_000)
    return (
        DoorRegistration(request_id=uuid4(), process_id=os.getpid(), process_born=born),
        DoorTicketRequest(request_id=uuid4()),
        KeyVerification(request_id=uuid4(), key_id=uuid4()),
    )


def frame_action(frame: BaseModel) -> str:
    """Return a frame's ``action`` value."""
    action = getattr(frame, "action", None)
    if not isinstance(action, str):
        raise TypeError("a door frame without an action")
    return action


def is_served(*, answered: bool, guard_refused: bool) -> bool:
    """Judge one frame: served unless the runtime wrote no answer and its guard named the frame not served."""
    return answered or not guard_refused


class FrameExchange(Protocol):
    """Send one frame on a fresh connection; say whether any document came back."""

    def __call__(self, frame: BaseModel) -> bool:
        """Return whether the runtime answered ``frame`` with a document."""
        ...


def served_actions(
    frames: tuple[BaseModel, ...], exchange: FrameExchange, refusals: Callable[[], int]
) -> frozenset[str]:
    """Return the actions of ``frames`` the runtime served; ``refusals`` counts the guard's refusals so far."""
    served: set[str] = set()
    for frame in frames:
        before = refusals()
        answered = exchange(frame)
        deadline = time.monotonic() + _LOG_SECONDS
        while not answered and refusals() == before and time.monotonic() < deadline:
            time.sleep(0.05)
        if is_served(answered=answered, guard_refused=refusals() > before):
            served.add(frame_action(frame))
    return frozenset(served)


type _Endpoint = WindowsEndpoint | PosixEndpoint


def _endpoint(root: Path) -> _Endpoint:
    if sys.platform == "win32":
        return WindowsEndpoint(storage_root=root)
    return PosixEndpoint(storage_root=root, create_namespace=False)


def _exchange(endpoint: _Endpoint, product_version: str) -> FrameExchange:
    def exchange(frame: BaseModel) -> bool:
        channel = endpoint.connect(timeout=_ANSWER_SECONDS)
        try:
            VerifiedConnection(
                channel,
                expected=ClientHello(product_version=product_version, storage_identity=endpoint.storage_identity),
                deadline=time.monotonic() + _ANSWER_SECONDS,
            )
            write_document(channel, frame, deadline=time.monotonic() + _ANSWER_SECONDS)
            read_document(channel, _AnyReply, deadline=time.monotonic() + _ANSWER_SECONDS)
        except RefusalError:
            return False
        finally:
            channel.close()
        return True

    return exchange


@contextmanager
def _probe_runtime(programs: Programs, directory: Path) -> Generator[tuple[Path, Mapping[str, object], Path]]:
    root = directory / "storage"
    root.mkdir(parents=True)
    mark_development_root(root)
    environment = product_environment(root)
    environment["CADRUMO_LOG_STDERR_LEVEL"] = "INFO"
    log = directory / "runtime.log"
    with caller_owned_runtime(programs, environment, log) as runtime:
        ready = runtime.ready()
        require(ready.get("kind") == "runtime_ready", "the probe runtime did not announce readiness")
        yield root.resolve(strict=True), ready, log


def runtime_served_frames(programs: Programs, directory: Path) -> frozenset[str]:
    """Start a runtime on a fresh marked root under ``directory`` and return the door frame actions it serves."""
    with _probe_runtime(programs, directory) as (root, ready, log):
        endpoint = _endpoint(root)
        try:
            version = ready.get("product_version")
            require(isinstance(version, str) and bool(version), "the probe runtime named no product version")
            return served_actions(
                door_frames(),
                _exchange(endpoint, str(version)),
                lambda: log.read_bytes().count(NOT_SERVED_CHECK.encode("ascii")),
            )
        finally:
            endpoint.close()
