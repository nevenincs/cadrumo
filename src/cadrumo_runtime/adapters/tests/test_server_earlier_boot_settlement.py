"""The transport settles an earlier boot's operations once it owns the endpoint and before it accepts anyone."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import cast, override

import pytest

from cadrumo_runtime.contracts.profile_host import ProfileDrainResult, ProfileHandler

from ..server import RuntimeListener, RuntimeTransportServer

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]


class _Listener:
    storage_identity = "0" * 64

    def __init__(self, steps: list[str]) -> None:
        self._steps = steps

    def listen(self) -> None:
        self._steps.append("listen")

    def close(self) -> None:
        self._steps.append("close")


class _Profiles:
    def __init__(self, steps: list[str]) -> None:
        self._steps = steps

    def settle_earlier_boot_operations(self) -> None:
        self._steps.append("settle")

    def drain(self, *, deadline: float) -> ProfileDrainResult:
        del deadline
        return ProfileDrainResult((), (), (), ())


class _OneTurnServer(RuntimeTransportServer):
    def __init__(self, listener: RuntimeListener, *, stop: Event, profiles: ProfileHandler, steps: list[str]) -> None:
        super().__init__(listener, product_version="earlier-boot-test", stop=stop, profiles=profiles)
        self._steps = steps

    @override
    def _accept_connections(self, workers: ThreadPoolExecutor) -> None:
        del workers
        self._steps.append("ready" if self.ready.is_set() else "accept-before-ready")
        self.stop.set()


def test_earlier_boot_operations_settle_after_the_endpoint_is_owned_and_before_any_connection() -> None:
    steps: list[str] = []
    server = _OneTurnServer(
        cast("RuntimeListener", _Listener(steps)),
        stop=Event(),
        profiles=cast("ProfileHandler", _Profiles(steps)),
        steps=steps,
    )

    server.serve()

    assert steps[:3] == ["listen", "settle", "ready"]
