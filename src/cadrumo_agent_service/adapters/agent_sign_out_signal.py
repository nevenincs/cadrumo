"""Hand the runtime's sign-out signals to the hosted agent, so it can end its turn in order.

The runtime ends the sign-in by its own clock whether or not the agent hears,
answers or refuses, so a signal that could not be handed over is dropped.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
from threading import Lock
from typing import Final

from cadrumo.core.diagnostic_log import diagnostic_event
from cadrumo.core.logging import get_logger
from cadrumo_client.contracts.sign_out_signal import SignOutSignal

from .agent_background_runs import HOST_ADMISSION_HEADER, BackgroundRunEndpoint

_LOGGER = get_logger(__name__)

SIGN_OUT_SIGNAL_PATH: Final = "/v1/host/sign-out-signal"
_SECONDS: Final = 3.0
"""One hand-over's bound: a signal is worth nothing once the time it names is spent waiting."""


class SignOutSignals:
    """Post each signal to the ready agent's gateway, in the order the runtime sent them."""

    def __init__(
        self,
        *,
        endpoint: Callable[[], BackgroundRunEndpoint | None],
        bearer: bytearray,
        host_token: bytearray,
    ) -> None:
        """Bind the ready agent's endpoint and the two secrets the service owns."""
        self._endpoint = endpoint
        self._bearer = bearer
        self._host_token = host_token
        # One thread keeps a withdrawal behind the announcement it withdraws.
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agent-service-sign-out-signal")
        self._guard = Lock()
        self._closed = False

    def announce(self, signal: SignOutSignal) -> None:
        """Hand one signal to the worker thread; called on the connection's event reader."""
        with self._guard:
            if not self._closed:
                self._pool.submit(self._post, signal)

    def close(self) -> None:
        """Stop taking signals and drop those not yet handed over."""
        with self._guard:
            self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _post(self, signal: SignOutSignal) -> None:
        endpoint = self._endpoint()
        if endpoint is None or not self._bearer or not self._host_token:
            return
        connection = HTTPConnection("127.0.0.1", endpoint.port, timeout=_SECONDS)
        try:
            connection.request(
                "POST",
                SIGN_OUT_SIGNAL_PATH,
                body=signal.model_dump_json().encode("utf-8"),
                headers={
                    "Authorization": "Bearer " + self._bearer.decode("ascii"),
                    HOST_ADMISSION_HEADER: self._host_token.decode("ascii"),
                    "Content-Type": "application/json",
                },
            )
            status = connection.getresponse().status
        except (HTTPException, OSError):
            status = 0
        finally:
            connection.close()
        diagnostic_event(
            _LOGGER,
            "agent_sign_out_signalled",
            fields={"kind": signal.kind, "reason": signal.reason.value, "status": status},
            level=logging.INFO,
        )
