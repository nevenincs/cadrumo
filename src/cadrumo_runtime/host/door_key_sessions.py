"""Keys presented on the door's connections, and the key-admitted sessions they admit and keep admitting.

A door connection presents a key with ``KeyVerification`` and the key on the
secret frame that follows. With no session named, a key that verifies admits
a session for its own profile on that connection, with nobody signed in. With
a session named, the key is presented for one request of that session: the
runtime compares it with the stored verifier in constant time and admits the
operation frames that follow only when it matched. A key absent from the
store and a secret that does not match are refused alike, after the same
work. One connection holds one key's session, and one key is held by one
connection at a time, so two clients using one key are one principal.

A key-admitted session ends at once when the switch is turned off, when its
door connection closes or the door's class is revoked, and when its key is
removed or no longer verifies; its door hears a session event naming why.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Final
from uuid import UUID, uuid4

from pydantic import SecretBytes

from cadrumo.adapters.persistence.storage.custody.api_key_store import ApiKeyCustodyStore
from cadrumo.application.user_profile.access_contracts import AccessSession, ClockState, KeyStoreState
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.api_key_store_port import (
    ApiKeyStoreError,
    ApiKeyStorePort,
    ApiKeyStoreRefusal,
    ApiKeyVerification,
)
from cadrumo.core.diagnostic_log import diagnostic_event
from cadrumo.core.errors.failure_report import log_boundary_failure
from cadrumo.core.logging import get_logger
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo_client.contracts.access_refusals import AccessDenialCode, AccessDenied, DoorGateFacts
from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.contracts import ByteChannel, RefusalCode, RefusalError
from cadrumo_client.contracts.profile_access import AccessRefusal
from cadrumo_client.contracts.service_access import KeyVerification, KeyVerified, PeerClass
from cadrumo_client.contracts.session_policy import StoredKey
from cadrumo_client.contracts.transport import ConnectionContext
from cadrumo_client.transport.frame_io import read_secret, write_document

from .profile_connection import DOOR_KEY_METHOD, ProfileConnection

if TYPE_CHECKING:
    from .profile_connections import RuntimeProfileConnections
    from .profile_host import RuntimeProfileHost

_LOGGER = get_logger(__name__)

PRESENTED_KEY_MAXIMUM_BYTES: Final = 256
"""The longest key a door may present; a key of the stored form is much shorter."""
_FRAME_SECONDS: Final = 5.0


def _destination(key: StoredKey) -> UUID:
    """The destination the key's scope releases values to: whoever presents the key."""
    for grant in sorted(key.scope.disclosure_categories, key=lambda item: str(item.destination_id)):
        return grant.destination_id
    for permission in sorted(key.scope.disclosures, key=lambda item: str(item.destination_id)):
        return permission.destination_id
    return key.key_id


class ProfileConnectionDoorKeyMixin:
    """Serve key verification on the door's connections and hold the switch the key sessions depend on."""

    _key_store: ApiKeyStorePort | None

    def door_switched_off(self: RuntimeProfileConnections) -> None:
        """End every key-admitted session of every hosted profile at once: the switch was turned off."""
        self._retire_key_sessions(AccessDenialCode.DOOR_SWITCHED_OFF)

    def _retire_key_sessions(self: RuntimeProfileConnections, reason: AccessDenialCode) -> None:
        with self._guard:
            hosts = tuple(self._profiles.values())
        for host in hosts:
            self._retired(host.authority.retire_key_sessions(reason))

    def door_key_session(self: RuntimeProfileConnections, connection_id: UUID) -> bool:
        """Whether the door connection holds a key-admitted session, so it may carry that session's operation frames."""
        with self._guard:
            connection = self._connections.get(connection_id)
            return (
                connection is not None
                and connection.method == DOOR_KEY_METHOD
                and connection.session_id is not None
                and self._doors.is_door(connection_id)
            )

    def _api_keys(self: RuntimeProfileConnections) -> ApiKeyStorePort:
        with self._guard:
            if self._key_store is None:
                self._key_store = ApiKeyCustodyStore(root=self.root, wrap_store=self._secret_store)
            return self._key_store

    def _key_gate(
        self: RuntimeProfileConnections, connection_id: UUID, key_id: UUID
    ) -> tuple[StoredKey | None, DoorGateFacts]:
        """Read the stored key and the door's gate for one key-admitted session, as they stand now."""
        with self._guard:
            connection = self._connections.get(connection_id)
        state, key = KeyStoreState.AVAILABLE, None
        if connection is not None:
            try:
                key = next(
                    (entry.key for entry in self._api_keys().keys(connection.profile_id) if entry.key.key_id == key_id),
                    None,
                )
            except ApiKeyStoreError as error:
                if error.reason is ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE:
                    state = KeyStoreState.KEY_STORE_UNAVAILABLE
        gate = DoorGateFacts(
            door_live=connection is not None and self._doors.is_door(connection_id),
            switch_on=self._door_switch_store.read().on,
            # No record of the latest instant this root has seen exists yet, so the clock is taken as it reads.
            clock=ClockState.TRUSTED,
            key_store=state,
        )
        return key, gate

    def key_verification(
        self: RuntimeProfileConnections, context: ConnectionContext, channel: ByteChannel, request: KeyVerification
    ) -> None:
        """Verify a key presented on a door connection and write ``KeyVerified`` or the refusal."""
        if context.runtime_boot_id != self.boot or context.peer != channel.peer:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="key_verification_context_rebound")
        if not self._doors.is_door(context.connection_id):
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="key_verification_not_on_door")
        with read_secret(channel, deadline=time.monotonic() + _FRAME_SECONDS) as lent:
            if not 0 < len(lent) <= PRESENTED_KEY_MAXIMUM_BYTES:
                raise RefusalError(RefusalCode.INVALID_FRAME, check="presented_key_malformed")
            presented = SecretBytes(bytes(lent))
        try:
            reply = self._answer_key(context, channel, request, presented)
        except (AutomationCustodyError, ProfileAccessRefusedError) as error:
            reply = AccessDenied(
                code=error.reason if isinstance(error, ProfileAccessRefusedError) else AccessDenialCode.KEY_INACTIVE
            )
            log_boundary_failure(_LOGGER, "key_verification_refused", error, level=logging.INFO)
        if isinstance(reply, AccessDenied):
            answer: KeyVerified | AccessRefusal = AccessRefusal(
                request_id=request.request_id,
                runtime_boot_id=self.boot,
                connection_id=context.connection_id,
                code=reply.code,
            )
        else:
            answer = reply
        write_document(channel, answer, deadline=time.monotonic() + _FRAME_SECONDS)

    def _answer_key(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: KeyVerification,
        presented: SecretBytes,
    ) -> KeyVerified | AccessDenied:
        store = self._api_keys()
        try:
            verification = store.verify(presented)
        except ApiKeyStoreError as error:
            if error.reason is ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE:
                return AccessDenied(code=AccessDenialCode.KEY_STORE_UNAVAILABLE)
            return AccessDenied(code=AccessDenialCode.KEY_INACTIVE)
        if request.session_id is not None:
            return self._present_key(context, request, request.session_id, verification)
        key = verification.key
        # An absent key and a secret that does not match answer alike.
        if key is None or not verification.secret_matches or key.key_id != request.key_id:
            return AccessDenied(code=AccessDenialCode.KEY_INACTIVE)
        with self._guard:
            existing = self._connections.get(context.connection_id)
        if existing is not None:
            if existing.method != DOOR_KEY_METHOD or existing.session_id is None:
                return AccessDenied(code=AccessDenialCode.CONNECTION_MISMATCH)
            # The connection already holds a session: presenting its key again is a request of that session.
            return self._present_key(context, request, existing.session_id, verification)
        return self._admit_key(context, channel, request, key, presented)

    def _present_key(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        request: KeyVerification,
        session_id: UUID,
        verification: ApiKeyVerification,
    ) -> KeyVerified | AccessDenied:
        with self._guard:
            connection = self._connections.get(context.connection_id)
            host = None if connection is None else self._profiles.get(connection.profile_id)
        if (
            connection is None
            or host is None
            or connection.context != context
            or connection.method != DOOR_KEY_METHOD
            or connection.session_id != session_id
        ):
            return AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)
        matched = host.key_sessions.present(session_id, verification)
        if not matched or verification.key is None or verification.key.key_id != request.key_id:
            return AccessDenied(code=AccessDenialCode.KEY_INACTIVE)
        refused = host.authority.key_session(connection_id=context.connection_id, session_id=session_id)
        if refused is not None:
            return refused
        return KeyVerified(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            profile_id=connection.profile_id,
            session_id=session_id,
            key_expires_at=verification.key.expires_at,
        )

    def _admit_key(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: KeyVerification,
        key: StoredKey,
        presented: SecretBytes,
    ) -> KeyVerified | AccessDenied:
        profile_id = key.binding.profile_id
        host = self._host(profile_id, context)
        if host.key_sessions.holder(key.key_id) is not None:
            # One runtime connection serves a key in use; the door routes every client of it there.
            return AccessDenied(code=AccessDenialCode.SUBJECT_BUSY)
        connection = self._door_key_connection(context, channel, key)
        session_id = uuid4()
        host.key_sessions.hold(
            session_id=session_id,
            key=key,
            binding=host.store.binding,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            issued_at=self._wall_clock(),
        )
        admitted: AccessSession | AccessDenied | None = None
        try:
            admitted = host.authority.admit_key(
                connection_id=context.connection_id,
                session_id=session_id,
                key=key,
                lend_data_key=lambda: self._api_keys().unwrap(presented),
            )
        except ApiKeyStoreError as error:
            admitted = AccessDenied(
                code=AccessDenialCode.KEY_STORE_UNAVAILABLE
                if error.reason is ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE
                else AccessDenialCode.KEY_INACTIVE
            )
        finally:
            if not isinstance(admitted, AccessSession):
                self._forget_key_connection(host, connection, session_id)
        if isinstance(admitted, AccessDenied):
            return admitted
        with self._guard:
            connection.session_id = admitted.session_id
        diagnostic_event(_LOGGER, "key_session_admitted", level=logging.INFO)
        return KeyVerified(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            profile_id=profile_id,
            session_id=admitted.session_id,
            key_expires_at=key.expires_at,
        )

    def _door_key_connection(
        self: RuntimeProfileConnections, context: ConnectionContext, channel: ByteChannel, key: StoredKey
    ) -> ProfileConnection:
        login = self._capture(channel)
        connection = ProfileConnection(
            context,
            login,
            _destination(key),
            key.binding.profile_id,
            OperationFrontendProjection.EXTERNAL_CLIENT,
            method=DOOR_KEY_METHOD,
            requested_scope=key.scope,
            peer_class=PeerClass.DOOR,
        )
        with self._guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            if context.connection_id in self._connections:
                raise ProfileAccessRefusedError(AccessDenialCode.CONNECTION_MISMATCH)
            self._connections[context.connection_id] = connection
            self._logins[login.login_id] = login
        return connection

    def _forget_key_connection(
        self: RuntimeProfileConnections, host: RuntimeProfileHost, connection: ProfileConnection, session_id: UUID
    ) -> None:
        host.key_sessions.release(session_id)
        with self._guard:
            if self._connections.get(connection.context.connection_id) is connection:
                del self._connections[connection.context.connection_id]
