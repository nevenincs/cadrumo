"""Single-use, bounded loopback receiver for a desktop authorization response."""

from __future__ import annotations

import secrets
import selectors
import socket
import sys
import time
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast
from urllib.parse import SplitResult, parse_qs, urlsplit

from cadrumo_client.contracts.contracts import RefusalError
from cadrumo_client.contracts.google_auth import GoogleAuthLoopbackBindError, GoogleAuthValidationError
from cadrumo_client.transport.windows_desktop_logon import current_windows_desktop_logon

from ....core.logging import get_logger

LOOPBACK_HOST = "127.0.0.1"
_MAX_REQUEST_BYTES = 16_384
# Browsers open several connections to one origin, some never used.
_MAX_OPEN_CONNECTIONS = 8
_LOGGER = get_logger(__name__)


class OAuthCallbackRefusedError(GoogleAuthValidationError):
    """A callback failed correlation; its contents must not enter diagnostics."""


class OAuthConsentDeclinedError(OAuthCallbackRefusedError):
    """The correlated authorization response reports denied consent."""


class OAuthCallbackBindError(GoogleAuthLoopbackBindError):
    """The loopback listener could not acquire its ephemeral address."""


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("OAuth callback expired")
    return remaining


@dataclass(frozen=True, slots=True, repr=False)
class _CallbackRequest:
    """One parsed response kept local until redirect and state correlation succeed."""

    method: str
    target: str
    version: str
    hosts: list[str]
    parsed: SplitResult
    query: dict[str, list[str]]


def _parse_callback(request: bytes) -> _CallbackRequest:
    """Decode the bounded HTTP request and preserve strict query/header parsing."""
    try:
        lines = request.decode("ascii").split("\r\n")
        method, target, version = lines[0].split(" ")
        headers = [line.split(":", 1) for line in lines[1:] if line]
        if any(len(header) != 2 for header in headers):
            raise ValueError
        hosts = [value.strip() for name, value in headers if name.lower() == "host"]
        parsed = urlsplit(target)
        query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
    except (ValueError, UnicodeError):
        raise OAuthCallbackRefusedError("Malformed OAuth callback") from None
    return _CallbackRequest(method, target, version, hosts, parsed, query)


def _expected_redirect_path(parsed: SplitResult) -> bool:
    """Admit only the relative redirect root without scheme, authority or fragment."""
    return not (parsed.scheme or parsed.netloc or parsed.path != "/" or parsed.fragment)


def _unambiguous_callback_fields(target: str, query: Mapping[str, list[str]]) -> bool:
    """Reject control/space characters and every repeated query field."""
    return not any(ord(character) <= 32 or ord(character) == 127 for character in target) and all(
        len(values) == 1 for values in query.values()
    )


def _require_callback_target(callback: _CallbackRequest, authority: str) -> None:
    """Require the exact GET redirect authority and a single value for every field."""
    if (
        callback.method != "GET"
        or callback.version not in {"HTTP/1.0", "HTTP/1.1"}
        or callback.hosts != [authority]
        or not _expected_redirect_path(callback.parsed)
        or not _unambiguous_callback_fields(callback.target, callback.query)
    ):
        raise OAuthCallbackRefusedError("Unexpected OAuth callback target")


def validate_callback(request: bytes, *, authority: str, state: str) -> str:
    """Accept one unambiguous GET response for the exact redirect and state."""
    callback = _parse_callback(request)
    _require_callback_target(callback, authority)
    query = callback.query
    received_state = query.get("state", [""])[0]
    if not received_state or not secrets.compare_digest(received_state.encode(), state.encode()):
        raise OAuthCallbackRefusedError("OAuth callback state mismatch")
    code = query.get("code", [""])[0]
    error = query.get("error", [""])[0]
    if "error" in query:
        if "code" not in query and error == "access_denied":
            raise OAuthConsentDeclinedError("Google consent declined")
        raise OAuthCallbackRefusedError("OAuth callback reported an error")
    if not code.strip():
        raise OAuthCallbackRefusedError("OAuth callback has no authorization code")
    return code


def _carries_state(head: bytes, state: str) -> bool:
    """Whether a request names this flow's state: only such a request is the browser's answer."""
    try:
        values = _parse_callback(head).query.get("state", [])
    except OAuthCallbackRefusedError:
        return False
    return any(secrets.compare_digest(value.encode(), state.encode()) for value in values)


def receive_authorization_code(authorization_url: Callable[[str], str], *, state: str, timeout_seconds: float) -> str:
    """Open the external browser and serve its connections until the answer arrives, without logging URLs.

    The redirect address is the one the socket actually bound, and the socket
    listens before the browser opens. A browser opens connections that carry
    no request (speculative preconnects, which it may later reset) and asks
    for other paths; none of them ends the flow. Only a request carrying this
    flow's state is the answer: it is accepted or refused, and the listener
    closes. One monotonic deadline covers the whole wait. Socket ownership
    ends before the caller exchanges the code.
    """
    require_browser_desktop()
    deadline = time.monotonic() + timeout_seconds
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((LOOPBACK_HOST, 0))
        except OSError:
            raise OAuthCallbackBindError("OAuth loopback bind failed") from None
        listener.listen(_MAX_OPEN_CONNECTIONS)
        port = listener.getsockname()[1]
        authority = f"{LOOPBACK_HOST}:{port}"
        url = authorization_url(f"http://{authority}/")
        _LOGGER.info("google sign-in loopback receiver listening host=%s port=%d", LOOPBACK_HOST, port)
        if not webbrowser.get().open(url, new=1, autoraise=True):
            raise webbrowser.Error("OS browser launcher refused")
        try:
            return _serve_until_answered(listener, authority=authority, state=state, deadline=deadline)
        except TimeoutError:
            _LOGGER.warning("google sign-in loopback receiver expired before the browser answered port=%d", port)
            raise
        finally:
            _LOGGER.info("google sign-in loopback receiver closed port=%d", port)


def _serve_until_answered(listener: socket.socket, *, authority: str, state: str, deadline: float) -> str:
    """Multiplex every browser connection until one carries this flow's state."""
    listener.setblocking(False)
    pending: dict[socket.socket, bytearray] = {}
    with selectors.DefaultSelector() as selector:
        selector.register(listener, selectors.EVENT_READ)
        try:
            while True:
                for key, _events in selector.select(timeout=_remaining(deadline)):
                    if key.fileobj is listener:
                        _accept(listener, selector, pending)
                        continue
                    connection = cast(socket.socket, key.fileobj)
                    head = _read_head(connection, pending)
                    if head is None:
                        if connection not in pending:
                            selector.unregister(connection)
                            connection.close()
                        continue
                    selector.unregister(connection)
                    del pending[connection]
                    with connection:
                        connection.setblocking(True)
                        if not _carries_state(head, state):
                            _LOGGER.info("google sign-in loopback receiver answered an unrelated request")
                            _respond(connection, accepted=False, deadline=deadline)
                            continue
                        try:
                            code = validate_callback(head, authority=authority, state=state)
                        except OAuthCallbackRefusedError as error:
                            _LOGGER.warning("google sign-in loopback answer refused cause=%s", type(error).__name__)
                            _respond(connection, accepted=False, deadline=deadline)
                            raise
                        _respond(connection, accepted=True, deadline=deadline)
                        _LOGGER.info("google sign-in loopback answer received")
                        return code
        finally:
            for connection in pending:
                connection.close()


def _accept(listener: socket.socket, selector: selectors.BaseSelector, pending: dict[socket.socket, bytearray]) -> None:
    """Take one waiting connection, making room by dropping the oldest when the bound is reached."""
    try:
        connection, _peer = listener.accept()
    except (BlockingIOError, InterruptedError):
        return
    if len(pending) >= _MAX_OPEN_CONNECTIONS:
        oldest = next(iter(pending))
        selector.unregister(oldest)
        del pending[oldest]
        oldest.close()
        _LOGGER.info("google sign-in loopback receiver dropped its oldest idle connection")
    connection.setblocking(False)
    pending[connection] = bytearray()
    selector.register(connection, selectors.EVENT_READ)


def _read_head(connection: socket.socket, pending: dict[socket.socket, bytearray]) -> bytes | None:
    """Read what is ready; return the complete header block, else ``None``.

    A connection that ends, fails or exceeds the bound is removed from
    ``pending`` and its cause logged; it never ends the flow.
    """
    request = pending[connection]
    try:
        chunk = connection.recv(min(4096, _MAX_REQUEST_BYTES - len(request)))
    except (BlockingIOError, InterruptedError):
        return None
    except OSError as error:
        del pending[connection]
        _LOGGER.info("google sign-in loopback connection failed before a request cause=%s", type(error).__name__)
        return None
    if not chunk:
        del pending[connection]
        _LOGGER.info("google sign-in loopback connection closed without a request")
        return None
    request.extend(chunk)
    if b"\r\n\r\n" in request:
        return bytes(request).split(b"\r\n\r\n", 1)[0]
    if len(request) >= _MAX_REQUEST_BYTES:
        del pending[connection]
        _LOGGER.info("google sign-in loopback connection sent an oversized request")
        return None
    return None


def require_browser_desktop() -> None:
    """Never start the default browser/profile from Windows Session 0 or an unverified desktop."""
    if sys.platform != "win32":
        return
    try:
        current_windows_desktop_logon()
    except RefusalError:
        raise webbrowser.Error("OS browser launcher requires the user's interactive desktop") from None


def _respond(connection: socket.socket, *, accepted: bool, deadline: float) -> None:
    status = "200 OK" if accepted else "400 Bad Request"
    body = b"Response received. Return to Cadrumo." if accepted else b"Authorization response refused."
    response = (
        f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
        "Referrer-Policy: no-referrer\r\nConnection: close\r\n\r\n"
    ).encode("ascii") + body
    try:
        connection.settimeout(_remaining(deadline))
        connection.sendall(response)
    except OSError:
        # A browser closing its tab cannot turn a validated response into a retry.
        pass
