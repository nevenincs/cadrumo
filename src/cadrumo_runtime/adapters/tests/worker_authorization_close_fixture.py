"""Expendable native worker that leaves the runtime one reason to close a connection before any reply."""

from __future__ import annotations

import os
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo_client.contracts.contracts import RefusalError
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_client.transport.frame_io import read_document, write_document
from cadrumo_runtime.contracts.worker_authorization import WorkerAuthorizationReply, WorkerAuthorizationRequest

from ..worker_authorization import WORKER_AUTHORIZATION_CONNECTIONS, worker_authorization_namespace
from ..worker_authorization_connections import WorkerAuthorizationConnections
from ..worker_transport import WorkerChannel, worker_endpoint

type CloseStage = Literal["slot_wait", "handshake", "incarnation_check", "envelope_read"]


class CloseSeed(BaseModel):
    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    identity: ProfileWorkerIdentity
    request: WorkerAuthorizationRequest
    parent_pid: int
    stage: CloseStage


def _wait(root: Path, name: str) -> None:
    while not (root / name).exists():
        time.sleep(0.01)


def _mark(root: Path, name: str, text: str = "1") -> None:
    pending = root / f"{name}.pending"
    pending.write_text(text, encoding="ascii")
    pending.replace(root / name)


def _until_closed(channel: WorkerChannel) -> None:
    """Block until the runtime ends the channel; a closed pipe reads as an end of stream or a refusal."""
    with suppress(RefusalError):
        while channel.wait_readable():
            channel.read_exact(1, deadline=time.monotonic() + 60)


def _raw_channel(root: Path, seed: CloseSeed) -> WorkerChannel:
    """Connect as the exact worker without sending a hello."""
    endpoint = worker_endpoint(
        storage_root=root, worker_namespace=worker_authorization_namespace(seed.identity.worker_id)
    )
    try:
        return endpoint.connect(timeout=5)
    finally:
        endpoint.close()


def exercise(root: Path, seed: CloseSeed) -> int:
    _mark(root, "worker.pid", str(os.getpid()))
    _wait(root, "listening")
    connections = WorkerAuthorizationConnections(identity=seed.identity, root=root, parent_pid=seed.parent_pid)
    if seed.stage == "handshake":
        channel = _raw_channel(root, seed)
        _until_closed(channel)
    elif seed.stage == "slot_wait":
        # Every slot the runtime serves for this worker is held by a verified idle connection.
        held = [connections.checkout(time.monotonic() + 30) for _ in range(WORKER_AUTHORIZATION_CONNECTIONS)]
        # And the one it serves beside them for the retirement watch.
        held.append(connections.open_unpooled(time.monotonic() + 30))
        channel = _raw_channel(root, seed)
        _until_closed(channel)
        for connection in held:
            connection.close()
    elif seed.stage == "envelope_read":
        channel = connections.checkout(time.monotonic() + 30)
        # The first byte of a frame header, and nothing after it.
        channel.write_all(b"\x00", deadline=time.monotonic() + 5)
        _until_closed(channel)
    else:
        channel = connections.checkout(time.monotonic() + 30)
        _mark(root, "connected")
        _wait(root, "changed")
        write_document(channel, seed.request, deadline=time.monotonic() + 5)
        with suppress(RefusalError):
            read_document(channel, WorkerAuthorizationReply, deadline=time.monotonic() + 30)
    channel.close()
    connections.close()
    _mark(root, "closed")
    return 0


if __name__ == "__main__":
    fixture_root = Path(sys.argv[1])
    fixture_seed = CloseSeed.model_validate_json((fixture_root / "seed.json").read_bytes())
    raise SystemExit(exercise(fixture_root, fixture_seed))
