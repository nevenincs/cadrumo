"""A sign-out signal reaches the hosted agent's gateway in order, and one it cannot take is dropped."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from threading import Thread
from typing import override
from uuid import uuid4

import pytest

from cadrumo.core.time.clock import now
from cadrumo.tests.hang_guard import HANG_GUARD_SECONDS
from cadrumo_client.contracts.sign_out_signal import SIGN_OUT_LEAD_SECONDS, SignOutReason, SignOutSignal

from ..agent_background_runs import HOST_ADMISSION_HEADER, BackgroundRunEndpoint
from ..agent_sign_out_signal import SIGN_OUT_SIGNAL_PATH, SignOutSignals

pytestmark = [pytest.mark.integration, pytest.mark.hex_outbound_adapter]


@contextmanager
def _gateway(status: int) -> Generator[tuple[int, Queue[tuple[str, dict[str, str], dict[str, object]]]]]:
    received: Queue[tuple[str, dict[str, str], dict[str, object]]] = Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.put((self.path, dict(self.headers), body))
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        @override
        def log_message(self, format: str, *args: object) -> None:
            """Keep the listener silent."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, received
    finally:
        server.shutdown()
        server.server_close()
        thread.join(HANG_GUARD_SECONDS)


def _signal() -> SignOutSignal:
    return SignOutSignal(
        signal_id=uuid4(),
        kind="approaching",
        reason=SignOutReason.ABSOLUTE_LIMIT,
        deadline=now(),
        seconds_left=SIGN_OUT_LEAD_SECONDS,
    )


@pytest.mark.parametrize("status", (204, 404), ids=("taken", "agent_without_the_route"))
def test_signals_reach_the_gateway_in_order_with_both_secrets_and_no_identity(status: int, tmp_path: Path) -> None:
    approaching = _signal()
    withdrawn = approaching.model_copy(update={"kind": "withdrawn"})
    with _gateway(status) as (port, received):
        signals = SignOutSignals(
            endpoint=lambda: BackgroundRunEndpoint(port=port, workspace_root=tmp_path),
            bearer=bytearray(b"synthetic-bearer"),
            host_token=bytearray(b"synthetic-host-token"),
        )
        signals.announce(approaching)
        signals.announce(withdrawn)
        posted = [received.get(timeout=HANG_GUARD_SECONDS) for _ in range(2)]
        signals.close()
        # Once the service closes, nothing more is handed over.
        signals.announce(approaching)
        assert received.empty()
    for (path, headers, body), signal in zip(posted, (approaching, withdrawn), strict=True):
        assert path == SIGN_OUT_SIGNAL_PATH
        assert headers["Authorization"] == "Bearer synthetic-bearer"
        assert headers[HOST_ADMISSION_HEADER] == "synthetic-host-token"
        assert set(body) == {"signal_id", "kind", "reason", "deadline", "seconds_left"}
        assert SignOutSignal.model_validate_json(json.dumps(body)) == signal


def test_without_a_ready_agent_or_a_listener_a_signal_is_dropped(tmp_path: Path) -> None:
    with _gateway(204) as (port, received):
        endpoints = iter((None, BackgroundRunEndpoint(port=1, workspace_root=tmp_path)))
        ready = BackgroundRunEndpoint(port=port, workspace_root=tmp_path)
        signals = SignOutSignals(
            endpoint=lambda: next(endpoints, ready), bearer=bytearray(b"b"), host_token=bytearray(b"t")
        )
        later = _signal()
        for signal in (_signal(), _signal(), later):
            signals.announce(signal)
        assert received.get(timeout=HANG_GUARD_SECONDS)[2]["signal_id"] == str(later.signal_id)
        signals.close()
