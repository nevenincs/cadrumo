"""The door the desktop application registers on its attach, and the connections that door is admitted on.

The desktop application registers the door it started on its attach: the
child's process id, its platform creation stamp and a one-time 32-byte
registration secret on the secret frame. The door's first connection becomes
its control connection by presenting that secret; every later connection of
the door presents a one-time ticket minted on the open control connection.
Every door connection must also be the registered process, run the door's
image and invocation, and be a child of the registering desktop. The class is
revoked, and every door connection ended, when the attach closes, when the
held desktop process is no longer live, when the control connection closes, or
when a new registration replaces it.
"""

from __future__ import annotations

import hmac
import os
import secrets
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Final
from uuid import UUID, uuid4

from cadrumo_client.contracts.contracts import ByteChannel, RefusalCode, RefusalError
from cadrumo_client.contracts.service_access import (
    DoorConnect,
    DoorConnected,
    DoorRegistered,
    DoorRegistration,
    DoorSwitch,
    DoorSwitchOff,
    DoorSwitchState,
    DoorTicketIssued,
    DoorTicketRequest,
)
from cadrumo_client.contracts.session_events import DoorSwitchChanged
from cadrumo_client.contracts.transport import ConnectionContext
from cadrumo_client.transport.frame_io import read_secret, write_document, write_secret

from ..adapters.native_peer import require_live_native_peer
from ..application.development_root import require_development_form
from .desktop_holder_identity import ApplicationAttachment, descends_from_this_runtime

if TYPE_CHECKING:
    from ..adapters.service_verification import NativeProcessIdentity
    from .profile_connections import RuntimeProfileConnections

DOOR_SERVICE_ID: Final = "cadrumo-mcp-door"
"""The installed service descriptor that names the door's image and invocation."""
DOOR_MODULE: Final = "cadrumo_mcp.mcp.main"
"""The module a development door runs under the runtime's own interpreter: ``<interpreter> -m DOOR_MODULE``."""
DOOR_SECRET_BYTES: Final = 32
"""The length of the registration secret and of each ticket."""
DOOR_CREDENTIAL_SECONDS: Final = 30.0
"""How long a registration secret or a ticket may be presented after it was made."""
_FRAME_SECONDS: Final = 5.0


@dataclass(slots=True)
class _Ticket:
    ticket_id: UUID
    secret: bytearray
    expires: float


@dataclass(slots=True)
class DoorRecord:
    """One registered door: who registered it, what it is, and the connections it holds."""

    registration_id: UUID
    attach_connection_id: UUID
    attachment: ApplicationAttachment
    process_id: int
    process_born: int
    secret: bytearray
    expires: float
    control: UUID | None = None
    tickets: list[_Ticket] = field(default_factory=list)
    connections: set[UUID] = field(default_factory=set)

    def wipe(self) -> None:
        """Destroy every credential the record still holds."""
        self.secret[:] = bytes(len(self.secret))
        for ticket in self.tickets:
            ticket.secret[:] = bytes(len(ticket.secret))
        self.tickets.clear()


def _matches(presented: bytearray, held: bytearray) -> bool:
    return len(held) == DOOR_SECRET_BYTES and hmac.compare_digest(presented, held)


class RuntimeDoorAdmission:
    """Hold registered doors and their connections; ``end_connection`` ends a connection at its next turn."""

    def __init__(self, end_connection: Callable[[UUID], None], clock: Callable[[], float] = time.monotonic) -> None:
        """Start with no door registered."""
        self._end_connection, self._clock = end_connection, clock
        self._guard = Lock()
        self._registrations: dict[UUID, DoorRecord] = {}
        self._doors: dict[UUID, DoorRecord] = {}
        self._switch: DoorSwitch | None = None

    def controls(self) -> tuple[UUID, ...]:
        """The control connections of every admitted door, which hear the switch."""
        with self._guard:
            return tuple(record.control for record in self._registrations.values() if record.control is not None)

    def switch_seen(self, switch: DoorSwitch) -> tuple[bool, bool]:
        """Note the switch as read now; return whether it changed and whether it went off."""
        with self._guard:
            previous, self._switch = self._switch, switch
        changed = previous is None or previous != switch
        return changed, previous is not None and previous.on and not switch.on

    def retire_key_sessions(self) -> None:
        """End every key-admitted session the doors carry, because the switch went off.

        No session is admitted by a key yet; key verification adds them and
        retires them here.
        """

    def register(
        self,
        attach_connection_id: UUID,
        attachment: ApplicationAttachment,
        request: DoorRegistration,
        secret: bytearray,
    ) -> UUID:
        """Hold a new registration for the attach, revoking the one it replaces; take ownership of ``secret``."""
        record = DoorRecord(
            uuid4(),
            attach_connection_id,
            attachment,
            request.process_id,
            request.process_born,
            secret,
            self._clock() + DOOR_CREDENTIAL_SECONDS,
        )
        with self._guard:
            replaced = self._registrations.get(attach_connection_id)
            self._registrations[attach_connection_id] = record
        if replaced is not None:
            self._revoke(replaced)
        return record.registration_id

    def registered(self, identity: NativeProcessIdentity) -> DoorRecord | None:
        """Return the live registration of exactly this process incarnation."""
        with self._guard:
            for record in self._registrations.values():
                if record.process_id == identity.pid and record.process_born == identity.born:
                    return record
        return None

    def admit(self, record: DoorRecord, connection_id: UUID, request: DoorConnect, presented: bytearray) -> bool:
        """Admit one door connection on its one-time credential; return whether it is the control connection."""
        now = self._clock()
        with self._guard:
            if self._registrations.get(record.attach_connection_id) is not record:
                raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_registration_revoked")
            if request.credential == "registration":
                if record.control is not None or now > record.expires or not _matches(presented, record.secret):
                    raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_registration_secret_refused")
                record.secret[:] = bytes(len(record.secret))
                record.control = connection_id
            else:
                if record.control is None:
                    raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_control_connection_absent")
                record.tickets = [ticket for ticket in record.tickets if ticket.expires >= now]
                matched = [ticket for ticket in record.tickets if _matches(presented, ticket.secret)]
                if not matched:
                    raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_ticket_refused")
                ticket = matched[0]
                ticket.secret[:] = bytes(len(ticket.secret))
                record.tickets.remove(ticket)
            record.connections.add(connection_id)
            self._doors[connection_id] = record
            return record.control == connection_id

    def mint_ticket(self, connection_id: UUID) -> tuple[UUID, bytearray]:
        """Mint a ticket on the door's open control connection; return its id and a copy of its secret."""
        with self._guard:
            record = self._doors.get(connection_id)
            if record is None or record.control != connection_id:
                raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_ticket_not_on_control")
            ticket = _Ticket(
                uuid4(), bytearray(secrets.token_bytes(DOOR_SECRET_BYTES)), self._clock() + DOOR_CREDENTIAL_SECONDS
            )
            record.tickets.append(ticket)
            return ticket.ticket_id, bytearray(ticket.secret)

    def is_door(self, connection_id: UUID) -> bool:
        """Whether the connection holds the door class now."""
        with self._guard:
            return connection_id in self._doors

    def disconnected(self, connection_id: UUID) -> None:
        """End what the closed connection carried: its attach's door, its door's class, or its own door slot."""
        with self._guard:
            registration = self._registrations.get(connection_id)
            door = self._doors.pop(connection_id, None)
            if door is not None:
                door.connections.discard(connection_id)
        if registration is not None:
            self._revoke(registration)
        elif door is not None and door.control == connection_id:
            # Tickets depend on the control connection; without it the door is not admitted any more.
            self._revoke(door)

    def sweep(self) -> None:
        """Revoke every door whose registering desktop process is no longer the one that attached."""
        with self._guard:
            records = tuple(self._registrations.values())
        for record in records:
            if not record.attachment.live():
                self._revoke(record)

    def _revoke(self, record: DoorRecord) -> None:
        """Drop the class and end every door connection.

        A key-admitted session lives on a door connection, so ending the
        connection retires it through the ordinary disconnect.
        """
        with self._guard:
            if self._registrations.get(record.attach_connection_id) is record:
                del self._registrations[record.attach_connection_id]
            connections = tuple(record.connections)
            for connection_id in connections:
                if self._doors.get(connection_id) is record:
                    del self._doors[connection_id]
            record.connections.clear()
            record.wipe()
        for connection_id in connections:
            self._end_connection(connection_id)


def _pinned_identity(context: ConnectionContext, channel: ByteChannel) -> NativeProcessIdentity:
    """Read the peer's process identity while the peer is pinned, and only when two readings agree.

    The pin is the pidfd on Linux, the audit token on macOS, and the retained
    pipe client process and token on Windows.
    """
    from ..adapters.service_verification import native_process_identity

    pid, owner = context.peer.process_id, context.peer.os_owner_id
    if pid is None or context.peer != channel.peer:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_peer_unidentified")
    try:
        require_live_native_peer(channel)
        identity = _read_while_pinned(channel, pid, owner, native_process_identity)
        require_live_native_peer(channel)
        if native_process_identity(pid, owner) != identity:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_peer_identity_changed")
    except OSError:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_peer_unidentified") from None
    return identity


def _read_while_pinned(
    channel: ByteChannel, pid: int, owner: str, read: Callable[[int, str], NativeProcessIdentity]
) -> NativeProcessIdentity:
    if sys.platform == "linux":
        from cadrumo_client.transport.posix_channel import PosixChannel

        if isinstance(channel, PosixChannel):
            # The held pidfd keeps the peer's process id from naming another process while it is read.
            with channel.capture_peer_pidfd():
                return read(pid, owner)
    return read(pid, owner)


def _read_credential(channel: ByteChannel) -> bytearray:
    with read_secret(channel, deadline=time.monotonic() + _FRAME_SECONDS) as presented:
        if len(presented) != DOOR_SECRET_BYTES:
            raise RefusalError(RefusalCode.INVALID_FRAME, check="door_secret_malformed")
        return bytearray(presented)


class ProfileConnectionDoorMixin:
    """Serve the door's registration, connection and ticket frames for the runtime's profile connections."""

    def door(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: DoorRegistration | DoorConnect | DoorTicketRequest,
    ) -> None:
        """Serve one door frame and write its reply; a refusal ends the connection."""
        if context.runtime_boot_id != self.boot or context.peer != channel.peer:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_context_rebound")
        if isinstance(request, DoorTicketRequest):
            self._door_ticket(context, channel, request)
            return
        credential = _read_credential(channel)
        try:
            if isinstance(request, DoorRegistration):
                reply: DoorRegistered | DoorConnected = self._door_register(context, request, credential)
            else:
                reply = self._door_connect(context, channel, request, credential)
        except BaseException:
            credential[:] = bytes(len(credential))
            raise
        write_document(channel, reply, deadline=time.monotonic() + _FRAME_SECONDS)

    def door_switch_off(
        self: RuntimeProfileConnections, context: ConnectionContext, channel: ByteChannel, request: DoorSwitchOff
    ) -> DoorSwitchState:
        """Turn the switch off from the verified desktop application's attach, whoever is signed in."""
        if context.runtime_boot_id != self.boot or context.peer != channel.peer:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_context_rebound")
        attachment = self.application_attachment(context.connection_id)
        if attachment is None or not attachment.live():
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_switch_off_without_attach")
        switch = self._door_switch_store.change(
            lambda current: current.model_copy(update={"on": False}), expected_revision=None
        )
        self.observe_door_switch()
        return DoorSwitchState(
            request_id=request.request_id, runtime_boot_id=self.boot, connection_id=context.connection_id, switch=switch
        )

    def observe_door_switch(self: RuntimeProfileConnections) -> None:
        """Push a changed switch to every door's control connection; retire key sessions when it went off."""
        switch = self._door_switch_store.read()
        changed, went_off = self._doors.switch_seen(switch)
        if not changed:
            return
        for connection_id in self._doors.controls():
            self._push_door_switch(connection_id, switch)
        if went_off:
            self._doors.retire_key_sessions()

    def _push_door_switch(self: RuntimeProfileConnections, connection_id: UUID, switch: DoorSwitch) -> None:
        self._events.publish(DoorSwitchChanged(runtime_boot_id=self.boot, connection_id=connection_id, switch=switch))

    def door_connection(self: RuntimeProfileConnections, connection_id: UUID) -> bool:
        """Whether the connection holds the door class: it may then carry nothing but the door's own frames."""
        return self._doors.is_door(connection_id)

    def _door_register(
        self: RuntimeProfileConnections, context: ConnectionContext, request: DoorRegistration, secret: bytearray
    ) -> DoorRegistered:
        from ..adapters.service_verification import native_process_identity

        attachment = self.application_attachment(context.connection_id)
        if attachment is None or not attachment.live():
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_registration_without_attach")
        try:
            child = native_process_identity(request.process_id, context.peer.os_owner_id)
        except (RefusalError, OSError):
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_registration_process_mismatch") from None
        if child.born != request.process_born or child.parent_pid != attachment.identity.pid:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_registration_process_mismatch")
        registration_id = self._doors.register(context.connection_id, attachment, request, secret)
        return DoorRegistered(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            registration_id=registration_id,
        )

    def _door_connect(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: DoorConnect,
        credential: bytearray,
    ) -> DoorConnected:
        identity = _pinned_identity(context, channel)
        record = self._doors.registered(identity)
        if record is None:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_peer_unregistered")
        if not record.attachment.live():
            self._doors.sweep()
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_registration_revoked")
        self._require_door_image(context, channel, identity)
        self._require_door_parent(identity, record)
        control = self._doors.admit(record, context.connection_id, request, credential)
        if control:
            # The door's listener follows the switch; it hears the switch first right after its reply.
            self._push_door_switch(context.connection_id, self._door_switch_store.read())
        return DoorConnected(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            control=control,
        )

    def _require_door_image(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        identity: NativeProcessIdentity,
    ) -> None:
        """Require the door's installed image and invocation, or the development door's module invocation."""
        from ..adapters.service_verification import native_process_arguments, native_process_identity

        descriptor = self._service_descriptors.get(DOOR_SERVICE_ID)
        if descriptor is not None:
            if self._service_verifier.verify_service(context, channel, descriptor) is None:
                raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_image_unverified")
            return
        if self._service_descriptors:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_descriptor_absent")
        require_development_form(self.root, self.storage_identity, check="door_development_form_refused")
        owner = context.peer.os_owner_id
        try:
            interpreter = native_process_identity(os.getpid(), owner).image
            arguments = native_process_arguments(identity.pid, owner)
        except (RefusalError, OSError):
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_development_invocation_unverified") from None
        if Path(identity.image).resolve() != Path(interpreter).resolve() or arguments[:2] != ("-m", DOOR_MODULE):
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_development_invocation_unverified")

    def _require_door_parent(
        self: RuntimeProfileConnections, identity: NativeProcessIdentity, record: DoorRecord
    ) -> None:
        """Require that the registering desktop process, by identity and birth, is the door's parent."""
        desktop = record.attachment.identity
        owner = record.attachment.context.peer.os_owner_id
        if (
            identity.parent_pid != desktop.pid
            or desktop.born > identity.born
            or not record.attachment.live()
            or descends_from_this_runtime(identity, owner)
        ):
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="door_parent_not_registering_desktop")

    def _door_ticket(
        self: RuntimeProfileConnections, context: ConnectionContext, channel: ByteChannel, request: DoorTicketRequest
    ) -> None:
        self._doors.sweep()
        ticket_id, secret = self._doors.mint_ticket(context.connection_id)
        try:
            issued = DoorTicketIssued(
                request_id=request.request_id,
                runtime_boot_id=self.boot,
                connection_id=context.connection_id,
                ticket_id=ticket_id,
                expires_at=self._wall_clock() + timedelta(seconds=DOOR_CREDENTIAL_SECONDS),
            )
            write_document(channel, issued, deadline=time.monotonic() + _FRAME_SECONDS)
            write_secret(channel, secret, deadline=time.monotonic() + _FRAME_SECONDS)
        finally:
            secret[:] = bytes(len(secret))
