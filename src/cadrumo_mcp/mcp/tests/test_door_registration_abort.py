"""A door's registration retries end when it is aborted, not when the registration window ends."""

from __future__ import annotations

import time
from pathlib import Path
from threading import Event, Thread

import pytest

from cadrumo_client.transport.framing import VerifiedConnection

from .. import runtime_admission
from ..runtime_admission import DOOR_REGISTRATION_SECONDS, DOOR_SECRET_BYTES, DoorAdmission

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_ATTEMPTS_SEEN_SECONDS = 60


def test_an_aborted_registration_stops_retrying_and_wipes_its_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempted = Event()
    original = runtime_admission.open_runtime_connection

    def counted(root: Path, *, deadline: float) -> VerifiedConnection:
        # Each presentation opens a real connection; no runtime owns this root, so each is refused.
        attempted.set()
        return original(root, deadline=deadline)

    monkeypatch.setattr(runtime_admission, "open_runtime_connection", counted)
    admission = DoorAdmission(tmp_path / "storage", on_switch=lambda _switch: None, on_revoked=lambda: None)
    secret = bytearray(b"\x01" * DOOR_SECRET_BYTES)
    outcome: list[bool] = []
    registering = Thread(target=lambda: outcome.append(admission.register(secret)), daemon=True)
    registering.start()

    assert attempted.wait(_ATTEMPTS_SEEN_SECONDS), "the registration presents its secret"
    assert registering.is_alive(), "with no runtime to admit it, the registration keeps retrying"
    aborted_at = time.monotonic()
    admission.abort()
    registering.join(DOOR_REGISTRATION_SECONDS)

    # The abort, not the window, ended it: an abort ends at the next retry or attempt, while the window
    # would have run on for nearly all of its length after this first attempt.
    assert not registering.is_alive()
    assert time.monotonic() - aborted_at < DOOR_REGISTRATION_SECONDS / 2
    assert outcome == [False]
    assert not admission.admitted
    assert secret == bytearray(DOOR_SECRET_BYTES)
