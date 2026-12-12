"""The stand-in starts the real door against a real runtime exactly as the desktop host does.

A real runtime serves a marked development root; the stand-in attaches, starts
the door as its own child with a registration secret on the starter pipe and
registers it. The door's control connection is admitted and hears the switch,
which starts on, so the listener binds every interface at the default port; it is revoked when the attach
closes, a fresh secret on the same pipe after a new attach registers it again,
and the door exits when the pipe closes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo_client.contracts.service_access import DOOR_PORT_DEFAULT
from dev.mcp_eval.door_ladder.harness import DesktopStandIn, development_runtime

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_REVOKED_SECONDS = 30.0


def test_the_door_registers_is_revoked_with_the_attach_registers_again_and_exits_with_its_pipe(
    tmp_path: Path,
) -> None:
    with development_runtime(tmp_path) as runtime:
        stand_in = DesktopStandIn(runtime)
        try:
            started = stand_in.spawn_door()
            assert started.url.startswith("http://127.0.0.1:")
            stand_in.register_door(started)
            listening = stand_in.door.await_state("state", "listening", seconds=_REVOKED_SECONDS)
            assert listening["port"] == DOOR_PORT_DEFAULT
            assert listening["listening"]
            assert listening["cause"] is None
            stand_in.detach()
            stand_in.door.await_state("admission", "revoked", seconds=_REVOKED_SECONDS)
            stand_in.attach()
            stand_in.hand_secret()
            stand_in.register_door(started)
        finally:
            stand_in.close()
        assert stand_in.door.process.returncode == 0
