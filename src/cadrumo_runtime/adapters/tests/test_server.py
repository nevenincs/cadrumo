"""Concurrent real native connections through the production transport host."""

from __future__ import annotations

import logging
import struct
import sys
import tempfile
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from cadrumo.tests.log_records import delivered_records
from cadrumo.tests.process_support import runtime_namespace_base
from cadrumo_client.contracts.contracts import ClientHello, RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import exchange_deadline
from cadrumo_client.contracts.profile_access import Reply, SessionRequest
from cadrumo_client.contracts.service_access import (
    ApplicationAttach,
    DoorConnect,
    DoorRegistration,
    DoorTicketRequest,
    KeyVerification,
)
from cadrumo_client.transport.frame_io import read_document, write_document
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.posix_endpoint import PosixEndpoint
from cadrumo_client.transport.windows import WindowsEndpoint

from .retained_server import RetainedRuntimeTransportServer

pytestmark = [pytest.mark.integration, pytest.mark.hex_inbound_adapter]


@pytest.fixture
def server(
    tmp_path: Path,
) -> Iterator[tuple[RetainedRuntimeTransportServer, PosixEndpoint | WindowsEndpoint]]:
    with tempfile.TemporaryDirectory(prefix="s-", dir=runtime_namespace_base()) as folder:
        endpoint = (
            WindowsEndpoint(storage_root=tmp_path)
            if sys.platform == "win32"
            else PosixEndpoint(storage_root=tmp_path, namespace=Path(folder) / "ipc")
        )
        stop = Event()
        host = RetainedRuntimeTransportServer(endpoint, product_version="test-cohort", stop=stop)
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(host.serve)
            try:
                assert host.ready.wait(3)
                yield host, endpoint
            finally:
                stop.set()
                running.result(timeout=7)


def connect(endpoint: PosixEndpoint | WindowsEndpoint, *, version: str = "test-cohort"):
    # The handshake gets the budget every frontend gives it; none of these tests is about its speed.
    return VerifiedConnection(
        endpoint.connect(timeout=2),
        expected=ClientHello(product_version=version, storage_identity=endpoint.storage_identity),
        deadline=exchange_deadline(),
    )


def test_connection_identity_and_disconnect_are_independent(server) -> None:
    host, endpoint = server
    first, second = connect(endpoint), connect(endpoint)
    try:
        request = SessionRequest(action="session_status", request_id=uuid4(), profile_id=uuid4(), session_id=uuid4())
        a = first.session(request, deadline=time.monotonic() + 2)
        b = second.session(request, deadline=time.monotonic() + 2)
        assert a.connection_id != b.connection_id
        assert a.runtime_boot_id == b.runtime_boot_id == host.identity.boot_id
        first.close()
        again = second.session(
            SessionRequest(action="session_status", request_id=uuid4(), profile_id=uuid4(), session_id=uuid4()),
            deadline=time.monotonic() + 2,
        )
        assert again.connection_id == b.connection_id
        assert set(again.model_dump()) == {
            "kind",
            "request_id",
            "runtime_boot_id",
            "connection_id",
            "code",
            "sign_in",
            "request_faults",
            "holder_operation_id",
            "holder_started_at",
            "holder_releases_by",
            "recovery_remaining_seconds",
            "effect",
            "operation_id",
        }
        assert again.sign_in is None
        assert again.request_faults == ()
        assert again.holder_operation_id is None
        assert again.holder_started_at is None
        assert again.holder_releases_by is None
        assert again.recovery_remaining_seconds is None
        assert again.effect is None
        assert again.operation_id is None
    finally:
        first.close()
        second.close()


def test_wrong_cohort_ends_only_the_refused_connection(server) -> None:
    host, endpoint = server
    with pytest.raises(RefusalError) as refusal:
        connect(endpoint, version="other-cohort")
    assert refusal.value.reason is RefusalCode.VERSION_MISMATCH
    accepted = connect(endpoint)
    try:
        assert (
            accepted.session(
                SessionRequest(action="session_status", request_id=uuid4(), profile_id=uuid4(), session_id=uuid4()),
                deadline=time.monotonic() + 2,
            ).runtime_boot_id
            == host.identity.boot_id
        )
    finally:
        accepted.close()


def test_idle_connection_survives_frame_deadline_and_stop_does_not_wait_for_input(server) -> None:
    host, endpoint = server
    client = connect(endpoint)
    try:
        original = client.session(
            SessionRequest(action="session_status", request_id=uuid4(), profile_id=uuid4(), session_id=uuid4()),
            deadline=time.monotonic() + 2,
        )
        time.sleep(5.2)
        current = client.session(
            SessionRequest(action="session_status", request_id=uuid4(), profile_id=uuid4(), session_id=uuid4()),
            deadline=time.monotonic() + 2,
        )
        assert current.connection_id == original.connection_id
        stopped = time.monotonic()
        host.stop.set()
        with pytest.raises(RefusalError) as closed:
            client._channel.read_exact(1, deadline=stopped + 2)
        assert closed.value.reason is RefusalCode.CONNECTION_CLOSED
        assert time.monotonic() - stopped < 2
    finally:
        client.close()


def test_partial_post_handshake_frame_still_has_a_total_deadline(server) -> None:
    _host, endpoint = server
    client = connect(endpoint)
    try:
        client._channel.write_all(b"J", deadline=time.monotonic() + 2)
        began = time.monotonic()
        with pytest.raises(RefusalError) as closed:
            client._channel.read_exact(1, deadline=began + 7)
        assert closed.value.reason is RefusalCode.CONNECTION_CLOSED
        assert 4 < time.monotonic() - began < 7
    finally:
        client.close()


@pytest.mark.parametrize("malformed", [b"S\x00\x00\x00\x08sentinel", b"J\x00\x01\x00\x01", b"J\x00\x00\x00\x01{"])
def test_secret_oversized_or_malformed_first_frame_never_reaches_application(server, malformed: bytes) -> None:
    _host, endpoint = server
    raw = endpoint.connect(timeout=2)
    try:
        raw.write_all(malformed, deadline=time.monotonic() + 2)
        with pytest.raises(RefusalError) as refusal:
            raw.read_exact(1, deadline=time.monotonic() + 2)
        assert refusal.value.reason is RefusalCode.CONNECTION_CLOSED
    finally:
        raw.close()
    accepted = connect(endpoint)
    accepted.close()


def test_duplicate_hello_keys_refuse_before_credential_frames(server) -> None:
    _host, endpoint = server
    payload = b'{"kind":"client_hello","kind":"client_hello"}'
    raw = endpoint.connect(timeout=2)
    try:
        raw.write_all(b"J" + struct.pack("!I", len(payload)) + payload, deadline=time.monotonic() + 2)
        with pytest.raises(RefusalError):
            raw.read_exact(1, deadline=time.monotonic() + 2)
    finally:
        raw.close()


def test_accept_loop_tick_and_open_connections_are_observable(server) -> None:
    host, endpoint = server
    age = host.accept_tick_age()
    deadline = time.monotonic() + 2
    while age is None and time.monotonic() < deadline:
        time.sleep(0.005)
        age = host.accept_tick_age()
    assert age is not None and age < 2
    assert host.open_connection_count() == 0
    client = connect(endpoint)
    try:
        client.session(
            SessionRequest(action="session_status", request_id=uuid4(), profile_id=uuid4(), session_id=uuid4()),
            deadline=time.monotonic() + 2,
        )
        assert host.open_connection_count() == 1
    finally:
        client.close()
    deadline = time.monotonic() + 3
    while host.open_connection_count() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert host.open_connection_count() == 0
    age = host.accept_tick_age()
    assert age is not None and age < 2


def test_accept_tick_is_absent_before_serving(tmp_path: Path) -> None:
    endpoint = (
        WindowsEndpoint(storage_root=tmp_path) if sys.platform == "win32" else PosixEndpoint(storage_root=tmp_path)
    )
    host = RetainedRuntimeTransportServer(endpoint, product_version="test-cohort", stop=Event())
    assert host.accept_tick_age() is None
    assert host.open_connection_count() == 0


_UNSERVED_DOOR_FRAMES = (
    ApplicationAttach(request_id=uuid4()),
    DoorRegistration(request_id=uuid4(), process_id=4242, process_born=1),
    DoorConnect(request_id=uuid4(), credential="ticket"),
    DoorTicketRequest(request_id=uuid4()),
    KeyVerification(request_id=uuid4(), key_id=uuid4()),
)


@pytest.mark.parametrize("frame", _UNSERVED_DOOR_FRAMES, ids=lambda frame: frame.action)
def test_a_door_frame_this_runtime_does_not_serve_ends_only_its_connection(
    server, frame, caplog: pytest.LogCaptureFixture
) -> None:
    _host, endpoint = server
    channel = endpoint.connect(timeout=2)
    VerifiedConnection(
        channel,
        expected=ClientHello(product_version="test-cohort", storage_identity=endpoint.storage_identity),
        deadline=exchange_deadline(),
    )
    with caplog.at_level(logging.INFO, logger=_CONNECTION_LOGGER):
        try:
            write_document(channel, frame, deadline=time.monotonic() + 2)
            with pytest.raises(RefusalError):
                read_document(channel, Reply, deadline=time.monotonic() + 2)
        finally:
            channel.close()
        # The runtime writes no refusal frame, so its own diagnostic is where the code shows.
        deadline = time.monotonic() + 5
        while not (refusals := _door_frame_refusals(caplog)) and time.monotonic() < deadline:
            time.sleep(0.05)
    assert [(vars(record)["reason"], vars(record)["refusal_check"]) for record in refusals] == [
        (RefusalCode.INVALID_FRAME.value, "door_frame_not_served")
    ]
    accepted = connect(endpoint)
    accepted.close()


_CONNECTION_LOGGER = "cadrumo_runtime.adapters.server_connection_handling"


def _door_frame_refusals(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in delivered_records(caplog, _CONNECTION_LOGGER)
        if record.getMessage() == "runtime_connection_refused"
    ]
