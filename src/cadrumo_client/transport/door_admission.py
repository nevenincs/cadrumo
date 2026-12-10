"""The frames a desktop and its door send to be admitted as the door, over a verified runtime connection.

The desktop registers the door it started on its attached connection with
:func:`register_door`, sending the door's process id, its platform creation
stamp and a 32-byte registration secret it also hands the door. The door then
opens its control connection with :func:`connect_door` and the ``registration``
credential, mints a ticket there for each further connection with
:func:`request_door_ticket`, and opens each further connection with
:func:`connect_door` and the ``ticket`` credential. On a ticketed connection
the door presents a key with :func:`verify_key`: first with no session, which
admits the key's session on that connection, then before each request of that
session with its id, after which the request's operation frames follow on the
same connection. Every secret is a borrowed buffer, consumed and wiped by the
exchange that sends it.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID, uuid4

from ..contracts.contracts import RefusalCode, RefusalError
from ..contracts.profile_access import AccessRefusal
from ..contracts.service_access import (
    DoorConnect,
    DoorConnected,
    DoorCredential,
    DoorRegistered,
    DoorRegistration,
    DoorSwitch,
    DoorSwitchOff,
    DoorSwitchState,
    DoorTicketIssued,
    DoorTicketRequest,
    KeyVerification,
    KeyVerified,
)
from ..contracts.session_events import ConnectionEvent, DoorSwitchChanged
from .frame_io import read_secret
from .frontend_client_contracts import FrontendRefusedError
from .verified_transport import VerifiedTransport


def _refused(reply: object) -> RefusalError | FrontendRefusedError:
    """Keep a runtime refusal distinct from an access denial, as the other clients do."""
    if isinstance(reply, AccessRefusal):
        if isinstance(reply.code, RefusalCode):
            return RefusalError(reply.code)
        return FrontendRefusedError(reply.code.value, sign_in=reply.sign_in)
    return RefusalError(RefusalCode.INVALID_FRAME)


def register_door(
    connection: VerifiedTransport, process_id: int, process_born: int, secret: bytearray, *, deadline: float
) -> DoorRegistered:
    """Register the door this desktop started, on the desktop's attached connection."""
    request = DoorRegistration(request_id=uuid4(), process_id=process_id, process_born=process_born)
    with connection.held_exchange(request, request.request_id, deadline=deadline, secret=secret) as held:
        held.send_secret(secret)
        reply = held.reply().root
    if not isinstance(reply, DoorRegistered):
        raise _refused(reply)
    return reply


def connect_door(
    connection: VerifiedTransport, credential: DoorCredential, secret: bytearray, *, deadline: float
) -> DoorConnected:
    """Admit this connection as the door's, by the registration secret or by a ticket."""
    request = DoorConnect(request_id=uuid4(), credential=credential)
    with connection.held_exchange(request, request.request_id, deadline=deadline, secret=secret) as held:
        held.send_secret(secret)
        reply = held.reply().root
    if not isinstance(reply, DoorConnected):
        raise _refused(reply)
    return reply


def request_door_ticket(connection: VerifiedTransport, *, deadline: float) -> tuple[DoorTicketIssued, bytearray]:
    """Mint a one-time ticket on the door's control connection; the caller owns and wipes the returned secret."""
    request = DoorTicketRequest(request_id=uuid4())
    with connection.held_exchange(request, request.request_id, deadline=deadline) as held:
        reply = held.reply().root
        if not isinstance(reply, DoorTicketIssued):
            raise _refused(reply)
        with read_secret(held.channel, deadline=deadline) as lent:
            return reply, bytearray(lent)


def verify_key(
    connection: VerifiedTransport,
    key_id: UUID,
    presented: bytearray,
    *,
    session_id: UUID | None = None,
    deadline: float,
) -> KeyVerified:
    """Present a key on a door connection: with no ``session_id`` to admit its session, with one for one request.

    ``presented`` is the whole key as the client sent it; it is consumed and
    wiped. An absent key and a secret that does not match are refused alike.
    """
    request = KeyVerification(request_id=uuid4(), key_id=key_id, session_id=session_id)
    with connection.held_exchange(request, request.request_id, deadline=deadline, secret=presented) as held:
        held.send_secret(presented)
        reply = held.reply().root
    if not isinstance(reply, KeyVerified):
        raise _refused(reply)
    return reply


def follow_door_switch(
    connection: VerifiedTransport,
    receive: Callable[[DoorSwitch], None],
    *,
    disconnected: Callable[[], None] | None = None,
) -> Callable[[], None]:
    """Hear the switch on the door's control connection: once right after admission, then on every change.

    ``receive`` gets each switch record as the runtime pushes it, from the
    connection's event reader; the listener opens, rebinds or closes from it.
    ``disconnected`` is called once when the control connection ends, which
    revokes the door. Return the call that stops following.
    """

    def heard(event: ConnectionEvent) -> None:
        if isinstance(event, DoorSwitchChanged):
            receive(event.switch)

    return connection.subscribe_session_events(heard, disconnected=disconnected)


def switch_door_off(connection: VerifiedTransport, *, deadline: float) -> DoorSwitch:
    """Turn the door's switch off on the desktop application's attached connection, signed in or not."""
    request = DoorSwitchOff(request_id=uuid4())
    with connection.held_exchange(request, request.request_id, deadline=deadline) as held:
        reply = held.reply().root
    if not isinstance(reply, DoorSwitchState):
        raise _refused(reply)
    return reply.switch
