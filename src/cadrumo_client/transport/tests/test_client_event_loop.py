"""Host socket exhaustion while a client event loop is set up is typed, retryable unavailability."""

from __future__ import annotations

import errno
import inspect
import socket
import sys
from uuid import uuid4

import pytest
import typer
from typer.core import TyperCommand

from cadrumo.core.errors.error_codes import ErrorCategory, build_error_envelope
from cadrumo.core.i18n.render import tr
from cadrumo_client.commands.profile_admission import activate_profile

from ..client_event_loop import HostConnectionsExhaustedError, run_client_coroutine

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

#: The Windows socket code for no buffer space, which the host reports when its loopback sockets run out.
_WSAENOBUFS = 10055
#: The Windows socket code for a refused connection: a socket failure that is not exhaustion.
_WSAECONNREFUSED = 10061


def _socket_error(posix_errno: int, winerror: int) -> OSError:
    """Build the error the operating system raises, as Windows or POSIX reports it."""
    if sys.platform == "win32":
        return OSError(None, "synthetic socket failure", None, winerror)
    return OSError(posix_errno, "synthetic socket failure")


def _fail_loop_setup(monkeypatch: pytest.MonkeyPatch, error: OSError) -> None:
    """Make the event loop's own wake-up socket pair fail the way an exhausted host fails it."""

    def socketpair(*_args: object, **_kwargs: object) -> tuple[socket.socket, socket.socket]:
        raise error

    monkeypatch.setattr(socket, "socketpair", socketpair)


async def _answer() -> int:
    return 7


def test_a_client_coroutine_runs_to_its_result() -> None:
    assert run_client_coroutine(_answer()) == 7


def test_exhaustion_during_loop_setup_is_retryable_unavailability_and_the_coroutine_never_ran(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fail_loop_setup(monkeypatch, _socket_error(errno.ENOBUFS, _WSAENOBUFS))
    coroutine = _answer()

    with pytest.raises(HostConnectionsExhaustedError) as raised:
        run_client_coroutine(coroutine)

    assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CLOSED
    envelope = build_error_envelope(raised.value)
    assert envelope.code == "REFUSED_HOST_CONNECTIONS_EXHAUSTED"
    assert envelope.category == ErrorCategory.REFUSED.value
    assert envelope.retryable is True
    assert envelope.message == tr("errors.refused.host_connections_exhausted")


def test_another_socket_failure_during_loop_setup_is_not_reported_as_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = _socket_error(errno.ECONNREFUSED, _WSAECONNREFUSED)
    _fail_loop_setup(monkeypatch, refused)
    coroutine = _answer()

    with pytest.raises(OSError, match="synthetic socket failure") as raised:
        run_client_coroutine(coroutine)

    assert raised.value is refused
    coroutine.close()


def test_exhaustion_after_the_coroutine_started_is_not_reported_as_nothing_sent() -> None:
    exhausted = _socket_error(errno.ENOBUFS, _WSAENOBUFS)

    async def exhausted_midway() -> None:
        raise exhausted

    with pytest.raises(OSError, match="synthetic socket failure") as raised:
        run_client_coroutine(exhausted_midway())

    assert raised.value is exhausted


def test_profile_admission_reports_an_exhausted_host_as_retryable_unavailability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fail_loop_setup(monkeypatch, _socket_error(errno.ENOBUFS, _WSAENOBUFS))
    ctx = typer.Context(TyperCommand("login"))

    with pytest.raises(HostConnectionsExhaustedError) as raised:
        activate_profile(ctx, target_bucket_id=str(uuid4()), target_profile_label="Synthetic", root_selection=None)

    assert build_error_envelope(raised.value).retryable is True
