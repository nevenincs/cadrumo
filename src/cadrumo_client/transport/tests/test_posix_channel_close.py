"""Closing a POSIX channel ends the stream for its peer even while another thread waits on it."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

from cadrumo_client.contracts.contracts import RefusalCode, RefusalError

from ..posix_endpoint import PosixEndpoint

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]


def _wait_until_blocked_in_wait_readable(thread: threading.Thread) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        frame = sys._current_frames().get(thread.ident or -1)
        if frame is not None and frame.f_code.co_name == "wait_readable":
            return
        time.sleep(0.01)
    raise AssertionError("the waiting thread never reached its readiness wait")


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX socket channel exists only off Windows")
def test_closing_a_channel_another_thread_waits_on_ends_that_wait_and_the_peer_sees_the_end(tmp_path: Path) -> None:
    namespace = tmp_path / "namespace"
    owner = PosixEndpoint(storage_root=tmp_path, namespace=namespace)
    client = PosixEndpoint(storage_root=tmp_path, namespace=namespace, create_namespace=False)
    try:
        owner.listen()
        channel = client.connect(timeout=2.0)
        accepted = owner.accept(timeout=2.0)
        outcome: list[BaseException | bool] = []

        def wait() -> None:
            try:
                outcome.append(channel.wait_readable())
            except BaseException as error:
                outcome.append(error)

        waiter = threading.Thread(target=wait, name="channel-idle-reader", daemon=True)
        waiter.start()
        _wait_until_blocked_in_wait_readable(waiter)

        channel.close()

        waiter.join(timeout=5)
        assert not waiter.is_alive()
        assert len(outcome) == 1
        # The peer reads the end of the stream rather than waiting on a connection nobody holds.
        with pytest.raises(RefusalError) as ended:
            accepted.read_exact(1, deadline=time.monotonic() + 5)
        assert ended.value.reason is RefusalCode.CONNECTION_CLOSED
        accepted.close()
    finally:
        client.close()
        owner.close()
