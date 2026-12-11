"""Exact-profile and exact-lease admission checks for MCP runtime calls, and the door's admission at the runtime."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from threading import Event, Lock
from time import monotonic
from typing import Any, Final
from uuid import UUID

from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.time.clock import now
from cadrumo.domain.calculations.registry.authority_location import published_authority_generation
from cadrumo_client.commands.profile_selection import runtime_active_profile
from cadrumo_client.contracts.access_refusals import AccessDenialCode, ProfileAccessStatus
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.attendance import AttendancePending
from cadrumo_client.contracts.contracts import ClientHello, RefusalCode, RefusalError
from cadrumo_client.contracts.profile_access import status_admits_session
from cadrumo_client.contracts.service_access import DoorCredential, DoorSwitch
from cadrumo_client.contracts.sign_in import SignInPresence
from cadrumo_client.contracts.sign_in_outcomes import SignInRefusal
from cadrumo_client.transport.door_admission import connect_door, follow_door_switch, request_door_ticket
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError
from cadrumo_client.transport.posix_endpoint import PosixEndpoint
from cadrumo_client.transport.product_version import installed_product_version
from cadrumo_client.transport.windows import WindowsEndpoint

from .protocol_contract import refusal_code, sign_in_refusal_facts
from .surfaces import McpSurface


class McpAdmission(StrEnum):
    """How the session one MCP connection holds was admitted."""

    KEY = "key"
    """Authenticated by an enrolled key the person configured at launch, under the grant approved for it."""
    ATTENDED = "attended"
    """Admitted by the person's own decision under the sign-in they hold; it ends when that sign-in ends."""
    DOOR = "door"
    """Admitted by a key the outside agent presents to the door on every request, with nobody signed in."""


NO_SESSION: Final = "none"
"""What a reply's ``session`` says when the connection holds no session."""


@dataclass(frozen=True, slots=True)
class AdmissionDenial:
    """Why the runtime last refused to admit a connection: its code and the sign-in facts it gave.

    It is kept instead of the refusal itself, so a later call answers with
    the same code and facts and holds no frame of the call that was refused.
    """

    code: str
    sign_in: SignInRefusal | None = None

    @classmethod
    def of(cls, error: Exception) -> AdmissionDenial:
        """Keep the public code and sign-in facts of one refused admission."""
        sign_in = error.sign_in if isinstance(error, FrontendRefusedError) else None
        return cls(refusal_code(error), sign_in)

    def facts(self) -> dict[str, Any]:
        """Return the sign-in facts a reply carries beside the code."""
        return sign_in_refusal_facts(self.sign_in)

    def refusal(self) -> FrontendRefusedError:
        """Return a fresh refusal with the code and facts the runtime gave."""
        return FrontendRefusedError(self.code, sign_in=self.sign_in)


def selected_profile_id(*, expected: UUID | None) -> UUID:
    """Return the installation's selected profile, as the runtime answers it to every frontend.

    ``expected`` selects nothing. It refuses a selection that differs from it,
    so a connection started for one profile is never moved to another one's
    sign-in by a later selection. A selection the runtime could not read is
    refused as storage unavailable, never as nothing selected.
    """
    answer = runtime_active_profile()
    profile_id = answer.selected_profile_id
    if profile_id is None:
        if answer.presence is SignInPresence.UNKNOWN:
            raise FrontendRefusedError(AccessDenialCode.STORAGE_UNAVAILABLE.value)
        # No selected profile can have an attendance request from this connection.
        raise FrontendRefusedError(AccessDenialCode.AUTHENTICATION_REQUIRED.value)
    if expected is not None and profile_id != expected:
        raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
    return profile_id


def _require_client_binding(client: FrontendClient, profile_id: UUID) -> UUID:
    if client.profile_id != profile_id or client.frontend is not OperationFrontendProjection.EXTERNAL_CLIENT:
        raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
    return client.session_id


def _require_live_session(status: ProfileAccessStatus, *, at: datetime) -> None:
    if status.denial is not None:
        raise FrontendRefusedError(status.denial.value)
    if status.session_expires_at is None or status.session_expires_at <= at:
        raise FrontendRefusedError(AccessDenialCode.SESSION_EXPIRED.value)


def _require_status_binding(status: ProfileAccessStatus, profile_id: UUID, session_id: UUID) -> None:
    if (
        not status.connected
        or not status.credential_authenticated
        or not status.profile_bound
        or status.profile_id != profile_id
        or status.session_id != session_id
    ):
        raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)


def require_exact_admitted_status(
    client: FrontendClient, *, profile_id: UUID, admission: McpAdmission = McpAdmission.KEY
) -> ProfileAccessStatus:
    """Treat a live, exact MCP lease as the only successful admission witness.

    A key lease must also show its automation grant live. An attended lease
    has no grant, and the runtime bounds it by the held human parent's deadlines.
    """
    session_id = _require_client_binding(client, profile_id)
    status = client.status().status
    at = now()
    _require_live_session(status, at=at)
    keyed = admission is McpAdmission.KEY
    if keyed and not status.grant_valid:
        raise FrontendRefusedError(AccessDenialCode.GRANT_INACTIVE.value)
    _require_status_binding(status, profile_id, session_id)
    if not status_admits_session(
        status, profile_id=profile_id, session_id=session_id, at=at, requires_automation_grant=keyed
    ):
        refusal = AccessDenialCode.GRANT_INACTIVE if keyed else AccessDenialCode.SESSION_INACTIVE
        raise FrontendRefusedError(refusal.value)
    if _require_client_binding(client, profile_id) != session_id:
        raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
    return status


ATTENDANCE_WAIT_SECONDS: Final = 90.0
"""How long one call waits for the person to decide an ask before it is answered as refused."""


def attend_held_sign_in(client: FrontendClient, *, profile_id: UUID) -> ProfileAccessStatus:
    """Ask the person holding the sign-in to admit this connection, and wait for their decision.

    The ask carries no secret and the agent names no credential: the runtime
    shows the person this process as the kernel names it, and only their
    approval of this exact ask admits the connection. A decline, a lapsed ask,
    or no held sign-in at all is the runtime's refusal, raised with its code.
    """
    deadline = monotonic() + ATTENDANCE_WAIT_SECONDS
    answered = Event()
    # Subscribed before asking, so an answer given at once still wakes the wait.
    unsubscribe = client.subscribe_attendance_answers(answered.set)
    try:
        reply = client.request_attendance()
        while isinstance(reply, AttendancePending):
            if not answered.wait(max(0.0, deadline - monotonic())):
                raise FrontendRefusedError(AccessDenialCode.AUTHENTICATION_REQUIRED.value)
            answered.clear()
            reply = client.attendance_status(reply.attendance_id)
    finally:
        unsubscribe()
    return require_exact_admitted_status(client, profile_id=profile_id, admission=McpAdmission.ATTENDED)


def status_on_surface(status: ProfileAccessStatus, surface: McpSurface) -> ProfileAccessStatus:
    """Report the scope a status carries as the connection's surface leaves it.

    The runtime holds the connection to its surface at every access, so a
    scope reported whole would name operations and a commit door the
    connection is refused. Reporting less grants and enforces nothing.
    """
    if not surface.narrows:
        return status
    scope = status.effective_scope
    narrowed = scope.model_copy(
        update={
            "operations": frozenset(item for item in scope.operations if surface.admits(item)),
            "actions": scope.actions if surface.changes_records else scope.actions - {AccessAction.COMMIT},
        }
    )
    return status.model_copy(update={"effective_scope": narrowed})


DOOR_MODULE: Final = "cadrumo_mcp.mcp.main"
"""The module a development door runs under the runtime's interpreter, as a marked development root declares it."""
DOOR_SECRET_BYTES: Final = 32
"""The length of a registration secret, and of each record on the door's starter pipe."""
DOOR_REGISTRATION_SECONDS: Final = 30.0
"""How long a registration secret admits the door's control connection after the desktop registers it."""
_DOOR_FRAME_SECONDS: Final = 5.0
_DOOR_RETRY_SECONDS: Final = 0.25


def open_runtime_connection(root: Path, *, deadline: float) -> VerifiedConnection:
    """Open one peer-verified connection to the runtime that owns ``root``, as a client of this installed cohort."""
    endpoint = (
        WindowsEndpoint(storage_root=root)
        if sys.platform == "win32"
        else PosixEndpoint(storage_root=root, create_namespace=False)
    )
    try:
        channel = endpoint.connect(timeout=max(0.0, deadline - monotonic()))
        return VerifiedConnection(
            channel,
            expected=ClientHello(
                product_version=installed_product_version(),
                storage_identity=endpoint.storage_identity,
                authority_generation=published_authority_generation(),
            ),
            deadline=deadline,
        )
    finally:
        endpoint.close()


class DoorAdmission:
    """The door's standing at the runtime: the control connection its registration opened, and its tickets.

    The runtime owns the door class: it ends the control connection, and with it
    every ticketed connection, when the desktop's attach closes, the desktop is
    gone or a new registration replaces this one. The door learns of it as the
    control connection's loss and reports it through ``on_revoked``. The runtime
    pushes the switch record on the control connection at admission and on
    every change; ``on_switch`` hears each. Both are called from the
    connection's event reader. Blocking methods run off the event loop.
    """

    def __init__(self, root: Path, *, on_switch: Callable[[DoorSwitch], None], on_revoked: Callable[[], None]) -> None:
        """Admit against the runtime that owns ``root``; the callbacks hear the switch and the control's loss."""
        self._root = root
        self._on_switch = on_switch
        self._on_revoked = on_revoked
        self._lock = Lock()
        self._control: VerifiedConnection | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._aborted = Event()

    @property
    def admitted(self) -> bool:
        """Whether the door holds a live control connection."""
        control = self._control
        return control is not None and not control.closed

    def _connect(self, credential: DoorCredential, secret: bytearray, deadline: float) -> VerifiedConnection:
        """Open one connection and present ``secret`` on it; ``secret`` is left for the caller to wipe."""
        connection = open_runtime_connection(self._root, deadline=min(deadline, monotonic() + _DOOR_FRAME_SECONDS))
        try:
            connected = connect_door(
                connection, credential, bytearray(secret), deadline=monotonic() + _DOOR_FRAME_SECONDS
            )
            if connected.control != (credential == "registration"):
                raise RefusalError(RefusalCode.INVALID_FRAME)
        except BaseException:
            connection.close()
            raise
        return connection

    def register(self, secret: bytearray) -> bool:
        """Open the control connection by ``secret``, retrying until the desktop's registration admits it.

        The desktop hands the secret over before it registers the door, so the
        first presentations may be refused; each is retried until the
        registration window ends or :meth:`abort` is called. ``secret`` is
        wiped before this returns.
        """
        self.revoke()
        self._aborted.clear()
        deadline = monotonic() + DOOR_REGISTRATION_SECONDS
        try:
            while True:
                try:
                    control = self._connect("registration", secret, deadline)
                    break
                except (RefusalError, FrontendRefusedError, OSError):
                    if monotonic() + _DOOR_RETRY_SECONDS >= deadline or self._aborted.wait(_DOOR_RETRY_SECONDS):
                        return False
        finally:
            secret[:] = bytes(len(secret))

        def lost() -> None:
            with self._lock:
                if self._control is not control:
                    return
                self._control, self._unsubscribe = None, None
            control.close()
            self._on_revoked()

        with self._lock:
            self._control = control
        try:
            unsubscribe = follow_door_switch(control, self._on_switch, disconnected=lost)
        except RefusalError:
            lost()
            return False
        with self._lock:
            if self._control is control:
                self._unsubscribe = unsubscribe
                return True
        unsubscribe()
        return False

    def connect(self) -> VerifiedConnection:
        """Open one further door connection by a ticket minted on the control connection."""
        control = self._control
        if control is None:
            raise RefusalError(RefusalCode.CONNECTION_CLOSED)
        deadline = monotonic() + _DOOR_FRAME_SECONDS
        _, secret = request_door_ticket(control, deadline=deadline)
        try:
            return self._connect("ticket", secret, deadline)
        finally:
            secret[:] = bytes(len(secret))

    def abort(self) -> None:
        """End a registration still retrying; it returns unregistered."""
        self._aborted.set()

    def revoke(self) -> None:
        """Close the control connection from the door's side; the runtime then ends the door's other connections."""
        with self._lock:
            control, unsubscribe = self._control, self._unsubscribe
            self._control, self._unsubscribe = None, None
        if unsubscribe is not None:
            unsubscribe()
        if control is not None:
            control.close()
