"""Runtime session behavior for profile connections."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import SecretBytes

from cadrumo.adapters.persistence.storage.custody.acceleration_receipt import ReceiptDeletion
from cadrumo.adapters.persistence.storage.profile_persistence_composition import composed_profile_persistence_ports
from cadrumo.application.user_profile.access_contracts import AccessSession
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.access_policy import intersect_scopes
from cadrumo.application.user_profile.profile_pointer import (
    ActiveProfilePointerTransactionError,
    active_profile_pointer_transaction,
)
from cadrumo.application.user_profile.session_retirement import SessionRetirementKind
from cadrumo.core.config import load_settings
from cadrumo.core.diagnostic_log import diagnostic_event
from cadrumo.core.errors.failure_report import log_boundary_failure
from cadrumo.core.errors.hierarchy import ActiveProfilePointerError
from cadrumo.core.locks_errors import LockAcquisitionError
from cadrumo.core.logging import get_logger
from cadrumo.core.time.clock import wall_now
from cadrumo_client.contracts.access_refusals import AccessDenialCode, AccessDenied
from cadrumo_client.contracts.access_vocabulary import AccessScope, Availability
from cadrumo_client.contracts.attendance import (
    AttendanceAsk,
    AttendanceDecide,
    AttendanceDecided,
    AttendanceInventory,
    AttendancePending,
)
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.contracts import ByteChannel, RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import TimeoutDeadline
from cadrumo_client.contracts.profile_access import (
    AccessRefusal,
    HeldWorkReport,
    ProfileDisclosurePage,
    ProfileDisclosurePageRequest,
    ProfileLogin,
    ProfileLoginPending,
    ProfileLoginStatusQuery,
    ProfileStatus,
    SessionRequest,
    SessionsLocked,
)
from cadrumo_client.contracts.profile_selection import (
    ActiveProfileReply,
    ActiveProfileRequest,
    LoginTargetReply,
    LoginTargetRequest,
    ProfileListingEntry,
    ProfileListingReply,
    ProfileListingRequest,
)
from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_client.contracts.sign_in import (
    HumanSignedOut,
    SignInPresence,
    SignInStatus,
    SignInStatusReply,
    SignInStatusRequest,
)
from cadrumo_client.contracts.sign_out_signal import SignInExpiry, SignOutReason
from cadrumo_client.contracts.transport import ConnectionContext

from ..application.session_authority_contracts import HumanAdmissionControl
from .profile_connection import ProfileConnection
from .profile_host import RuntimeProfileHost
from .profile_session_reading import issued_key_can_admit, login_completed
from .sign_in_status import observe_active_profile, observe_profile_listing, observe_sign_in, resolve_login_target
from .sign_in_sweep import revoke_other_saved_sign_ins

if TYPE_CHECKING:
    from .profile_connections import RuntimeProfileConnections

_LOGGER = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _ApiKeyLogin:
    credential: SecretBytes
    scope: AccessScope


def _human_admission_cancelled(
    host: RuntimeProfileHost, connection: ProfileConnection, control: HumanAdmissionControl
) -> bool:
    with host.guard:
        return control.cancelled or connection.disconnecting


def _log_person_activity(outcome: AccessSession | AccessDenied) -> None:
    """Record whether the person's input report renewed their session, and how long it now has.

    A denial is logged at INFO, because why a person's session did not outlive their input is a
    question a field log must answer. A renewal arrives every few seconds of ordinary use, so it
    is logged at DEBUG, where it answers the same question without flooding the field log.
    """
    if isinstance(outcome, AccessDenied):
        diagnostic_event(
            _LOGGER, "person_activity_denied", fields={"denial_code": outcome.code.value}, level=logging.INFO
        )
        return
    diagnostic_event(
        _LOGGER,
        "person_activity_noted",
        fields={
            "session_ref": outcome.session_id.hex[:8],
            "idle_seconds_left": round((outcome.expires_at - wall_now()).total_seconds()),
        },
        level=logging.DEBUG,
    )


def _log_human_issuance(request: ProfileLogin, admitted: AccessSession | AccessDenied) -> None:
    """Record every person's session the runtime issues, and what proved it, at INFO."""
    if isinstance(admitted, AccessDenied):
        return
    diagnostic_event(
        _LOGGER,
        "human_session_issued",
        fields={
            "cause": "password" if request.method == "password" else "stored_sign_in",
            "frontend": request.frontend.value,
            "session_ref": admitted.session_id.hex[:8],
            "idle_seconds_left": round((admitted.expires_at - wall_now()).total_seconds()),
        },
        level=logging.INFO,
    )


def _without_handover(request: ProfileLogin) -> bool:
    return request.method == "api_key" or (request.method == "receipt" and not request.hand_over)


class ProfileConnectionSessionMixin:
    """Own the session behavior of the profile connection service."""

    def _status(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        request_id: UUID,
        session_id: UUID,
    ) -> ProfileStatus | AccessDenied:
        status = host.authority.status(
            connection_id=connection.context.connection_id,
            session_id=session_id,
            # Reading connection status requires neither tax authority data
            # nor an external provider. Operations assess their own needs.
            published_authority=Availability.NOT_REQUIRED,
            provider=Availability.NOT_REQUIRED,
            eligible=host.outside_agent_operations(),
        )
        if isinstance(status, AccessDenied):
            return status
        # An uncertain native observation denies work but preserves the live
        # lease. Keep its wire identity so a fresh observation can recover;
        # every later request still reauthorizes against the runtime authority.
        if status.denial not in {
            None,
            AccessDenialCode.OS_SESSION_UNAVAILABLE,
            AccessDenialCode.CUSTODY_RECOVERING,
        }:
            connection.session_id = None
        return ProfileStatus(
            request_id=request_id,
            runtime_boot_id=self.boot,
            connection_id=connection.context.connection_id,
            status=status,
        )

    def _admit_api_login(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: ProfileLogin,
        secret: bytearray,
        control: HumanAdmissionControl,
    ) -> AccessSession | AccessDenied:
        api_login = self._prepare_api_key_login(connection, host, secret, request)
        if isinstance(api_login, AccessDenied):
            return api_login
        with host.guard:
            if control.cancelled:
                return AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)
        return host.authority.admit_api_key(
            connection_id=context.connection_id,
            target=host.store.binding,
            credential=api_login.credential,
            scope=api_login.scope,
        )

    def _login_proof(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: ProfileLogin,
        secret: bytearray,
        control: HumanAdmissionControl,
        deadline: TimeoutDeadline,
    ) -> ProfileStatus | AccessDenied:
        if _human_admission_cancelled(host, connection, control):
            return AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)
        if request.method in {"password", "receipt"}:
            admitted = self.admit_human_login(connection, host, context, secret, control, deadline)
            _log_human_issuance(request, admitted)
        else:
            admitted = self._admit_api_login(connection, host, context, request, secret, control)
            if isinstance(admitted, AccessDenied):
                return admitted
        if _without_handover(request):
            # Only a person's sign-in hands the profile over: a password, or a
            # saved sign-in the person logs in with. A command, a terminal start
            # or a hold resuming continues the sign-in, and sweeping there would
            # sign out a sign-in to another profile completing now.
            return self.finish_login(connection, host, context, request, admitted)
        # Publish the ordinary handover and retire other profiles as one ordered
        # effect. Proof/KDF stays outside this lock and the profile-map lock is
        # never held across worker I/O. A concurrently admitted loser rechecks
        # its revoked lease before it can perform another cross-profile sweep.
        with self._human_handover_guard:
            finished = self.finish_login(connection, host, context, request, admitted)
            if login_completed(finished):
                signed_out = self._sign_out_other_profiles(keep=request.profile_id)
                if request.persist_receipt or request.hand_over:
                    # The person's own sign-in, which keeps a stored sign-in for later commands,
                    # moves the selection; authentication supplied to one command does not.
                    self._select_signed_in_profile(request.profile_id)
                if signed_out:
                    return finished.model_copy(update={"signed_out_profile_ids": signed_out})
            return finished

    def selection_changed(self: RuntimeProfileConnections) -> None:
        """Cue sign-in watchers after an act that may have moved the selection, such as a creation."""
        self._sign_in_changed()

    def _select_signed_in_profile(self: RuntimeProfileConnections, profile_id: UUID) -> None:
        """Select the profile the person just signed in to; the runtime is the selection's only writer.

        The selection names which profile a frontend means when it names none,
        and every frontend reads it from the runtime. One that cannot be written
        leaves the sign-in standing: the selection grants nothing, and the
        active-profile answer reads what was written.
        """
        try:
            with composed_profile_persistence_ports(), active_profile_pointer_transaction(self.root) as selection:
                if selection.read().bucket_id != str(profile_id):
                    selection.select(str(profile_id))
        except (
            OSError,
            LockAcquisitionError,
            ActiveProfilePointerError,
            ActiveProfilePointerTransactionError,
        ) as error:
            log_boundary_failure(_LOGGER, "profile_selection_not_written", error, level=logging.WARNING)

    def _sign_out_other_profiles(self: RuntimeProfileConnections, *, keep: UUID) -> tuple[UUID, ...]:
        """Keep one profile signed in: a person's sign-in to ``keep`` signs every other profile out everywhere.

        Each other hosted profile is signed out as the person's sign-out does
        it: its generation advances, its stored sign-in is deleted and every
        human session it holds ends, on every frontend, an automation's resumed
        session included. A key session needs no sign-in and stays. A profile
        that is not hosted has no live session, so only its stored sign-in is
        revoked. Returns the profiles that had a sign-in to end.
        """
        with self._guard:
            hosts = {profile_id: host for profile_id, host in self._profiles.items() if profile_id != keep}
            installation = self._installation
        signed_out: list[UUID] = []
        for profile_id, host in hosts.items():
            deletion, retired = host.revoke_human_sign_in(kind=SessionRetirementKind.SIGNED_OUT)
            self._retired(retired)
            if retired or deletion is not ReceiptDeletion.NOT_REQUIRED:
                signed_out.append(profile_id)
        # Their automation trees are gone before this sign-in is answered and its profile is usable.
        if installation is not None:
            signed_out.extend(
                revoke_other_saved_sign_ins(
                    root=self.root, installation=installation, keep=keep, hosted_profiles=frozenset(hosts)
                )
            )
        # The kept profile's fresh session stays through its receipt; the sign-outs above left keys no record names.
        self.prune_credentials()
        if signed_out:
            self.lifecycle_changed()
        return tuple(signed_out)

    def admit_human_login(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        secret: bytearray,
        control: HumanAdmissionControl,
        deadline: TimeoutDeadline,
    ) -> AccessSession | AccessDenied:
        """Admit a human login on the connection by proving its secret before the deadline."""
        with host.guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            connection.human_secret = secret
            connection.human_admission_deadline = deadline.instant
            connection.human_proof_attempt_id = control.attempt_id
            connection.human_proof_cancellation = control.cancellation
        try:
            return host.authority.admit_human(connection_id=context.connection_id, control=control)
        finally:
            with host.guard:
                connection.human_secret = None
                connection.human_admission_deadline = None
                connection.human_proof_attempt_id = None
                connection.human_proof_cancellation = None

    def _prepare_api_key_login(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        secret: bytearray,
        request: ProfileLogin,
    ) -> _ApiKeyLogin | AccessDenied:
        with host.guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            credential = SecretBytes(bytes(secret))
            key_id, _ = host.issuer.verifier(credential)
            snapshot = host.store.snapshot()
            key = next((item for item in snapshot.keys if item.key_id == key_id), None)
            grant = next((item for item in snapshot.grants if key is not None and item.grant_id == key.grant_id), None)
            if grant is None:
                return AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)
            # This is routing from protected state, not proof. No lease is
            # published until the existing authority verifies and unwraps it.
            connection.client_id = grant.client_id
            requested_scope = request.scope or grant.scope
            operation_ceiling = requested_scope.model_copy(
                update={
                    "disclosures": grant.scope.disclosures,
                    "disclosure_categories": grant.scope.disclosure_categories,
                }
            )
            return _ApiKeyLogin(credential, intersect_scopes((operation_ceiling, grant.scope)))

    def finish_login(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: ProfileLogin,
        admitted: AccessSession | AccessDenied,
    ) -> ProfileStatus | AccessDenied:
        """Bind an admitted session to the connection and return its profile status, or the denial."""
        with host.guard:
            if isinstance(admitted, AccessDenied):
                return admitted
            if not self._admitting():
                host.authority.disconnect(context.connection_id)
                raise RefusalError(RefusalCode.DRAINING)
            connection.session_id = admitted.session_id
            receipt = host.owner.take_human_login_receipt(admitted.session_id)
            result = self._status(connection, host, request.request_id, admitted.session_id)
            if isinstance(result, ProfileStatus):
                return result.model_copy(update={"human_login": receipt})
            return result

    def _session(
        self: RuntimeProfileConnections, context: ConnectionContext, request: SessionRequest
    ) -> ProfileStatus | SessionsLocked | HumanSignedOut | AccessDenied:
        connection = self._connected(context.connection_id)
        if connection.context != context or connection.profile_id != request.profile_id:
            return AccessDenied(code=AccessDenialCode.PROFILE_MISMATCH)
        if connection.session_id != request.session_id:
            return AccessDenied(code=AccessDenialCode.CONNECTION_MISMATCH)
        with self._guard:
            host = self._profiles[connection.profile_id]
        return self._handle_session_action(connection, host, context, request)

    def _handle_session_action(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: SessionRequest,
    ) -> ProfileStatus | SessionsLocked | HumanSignedOut | AccessDenied:
        with host.guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            if request.action in {"session_lock", "human_sign_out", "session_activity"}:
                # Locking a session and signing the person out are the person's acts, never an automation's.
                self._require_persons_frontend(connection.frontend)
            if request.action == "session_lock":
                return self._lock_session(connection, host, context, request)
            if request.target_session_id is not None:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            if request.action == "human_sign_out":
                return self._human_sign_out(host, context, request)
            if request.action == "session_refresh":
                return self._refresh_session(connection, host, context, request)
            if request.action == "session_activity":
                renewed = self._note_person_activity(host, context.connection_id, request.session_id)
                _log_person_activity(renewed)
                if isinstance(renewed, AccessDenied):
                    return renewed
                # The accepted report attends this connection, so the changes it saves are the person's input too.
                with self._guard:
                    connection.attended_session_id = request.session_id
            return self._status(connection, host, request.request_id, request.session_id)

    def _report_held_work(
        self: RuntimeProfileConnections, context: ConnectionContext, request: HeldWorkReport
    ) -> ProfileStatus | AccessDenied:
        """Hold the person's sign-in for work they started in the signed-in application.

        Only the connection the runtime proved to be that application's may say
        so: a service, an agent or a frontend that names itself never can.
        """
        connection = self._connected(context.connection_id)
        if connection.context != context or connection.profile_id != request.profile_id:
            return AccessDenied(code=AccessDenialCode.PROFILE_MISMATCH)
        if connection.session_id != request.session_id:
            return AccessDenied(code=AccessDenialCode.CONNECTION_MISMATCH)
        if connection.peer_class is not PeerClass.DESKTOP_APPLICATION:
            return AccessDenied(code=AccessDenialCode.PERSON_ACT_REQUIRED)
        with self._guard:
            host = self._profiles[connection.profile_id]
        with host.guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            held = host.authority.note_held_work(
                connection_id=context.connection_id,
                session_id=request.session_id,
                work=request.work,
                work_id=request.work_id,
                phase=request.phase,
                idle_window=timedelta(minutes=load_settings().cadrumo_bucket_default_idle_lock_minutes),
            )
            if isinstance(held, AccessDenied):
                return held
            return self._status(connection, host, request.request_id, request.session_id)

    def _note_person_activity(
        self: RuntimeProfileConnections, host: RuntimeProfileHost, connection_id: UUID, session_id: UUID
    ) -> AccessSession | AccessDenied:
        """Renew one live human session by the idle window for the person's input, under the caller's profile guard."""
        return host.authority.note_human_activity(
            connection_id=connection_id,
            session_id=session_id,
            idle_window=timedelta(minutes=load_settings().cadrumo_bucket_default_idle_lock_minutes),
        )

    def _disclosure_page(
        self: RuntimeProfileConnections, context: ConnectionContext, request: ProfileDisclosurePageRequest
    ) -> ProfileDisclosurePage | AccessDenied:
        """Page the disclosures the caller's own status counts, under the same connection checks as a status."""
        connection = self._connected(context.connection_id)
        if connection.context != context or connection.profile_id != request.profile_id:
            return AccessDenied(code=AccessDenialCode.PROFILE_MISMATCH)
        if connection.session_id != request.session_id:
            return AccessDenied(code=AccessDenialCode.CONNECTION_MISMATCH)
        with self._guard:
            host = self._profiles[connection.profile_id]
        with host.guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            page = host.authority.disclosure_page(
                connection_id=context.connection_id, session_id=request.session_id, request=request.page
            )
        if isinstance(page, AccessDenied):
            return page
        return ProfileDisclosurePage(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            page=page,
        )

    def _human_sign_out(
        self: RuntimeProfileConnections,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: SessionRequest,
    ) -> HumanSignedOut:
        # Signing the person out is theirs alone: a session of the human kind, on any frontend.
        host.authority.require_human_sign_out(connection_id=context.connection_id, session_id=request.session_id)
        try:
            automation_enabled = host.store.enrollment_state().automation_enabled
        except AutomationCustodyError:
            automation_enabled = None
        deletion, retired = host.revoke_human_sign_in()
        try:
            automation_access_remains: bool | None = issued_key_can_admit(host.store.snapshot(), self._wall_clock())
        except AutomationCustodyError as error:
            # A profile that never published automation control has issued no key; any other failure is unknown.
            automation_access_remains = False if error.reason is AutomationCustodyCode.MISSING else None
        self._retired(retired)
        # The next lifecycle pass ends the signed-out worker once nothing holds it.
        self.lifecycle_changed()
        return HumanSignedOut(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            profile_id=request.profile_id,
            session_ids=retired,
            receipt_removed=deletion.receipt_removed,
            keychain_removed=deletion.keychain_removed,
            automation_enabled=automation_enabled,
            automation_access_remains=automation_access_remains,
        )

    def _lock_session(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: SessionRequest,
    ) -> SessionsLocked | AccessDenied:
        retired = host.authority.lock_session(
            connection_id=context.connection_id,
            session_id=request.session_id,
            target_session_id=request.target_session_id or request.session_id,
        )
        if isinstance(retired, AccessDenied):
            return retired
        self._retired(retired)
        return SessionsLocked(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            session_ids=retired,
        )

    def _refresh_session(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: SessionRequest,
    ) -> ProfileStatus | AccessDenied:
        refreshed = host.authority.refresh_api_key(connection_id=context.connection_id, session_id=request.session_id)
        if not isinstance(refreshed, AccessSession):
            return refreshed
        return self._status(connection, host, request.request_id, request.session_id)

    def _retired(self: RuntimeProfileConnections, identities: tuple[UUID, ...]) -> None:
        """Release what the retired leases held; each published lease already cued its own watchers."""
        self._views.unbind_sessions(identities)
        with self._guard:
            hosts = tuple(self._profiles.values())
            for connection in self._connections.values():
                if connection.session_id in identities:
                    connection.session_id = None
        for host in hosts:
            host.approvals.retire_sessions(identities)

    def _profile_selection(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: ActiveProfileRequest | LoginTargetRequest | ProfileListingRequest,
    ) -> ActiveProfileReply | LoginTargetReply | ProfileListingReply:
        """Answer which profile is selected or named, on a connection that holds no session and gains none."""
        login = self._capture(channel).observe(credential_facilities=Availability.UNAVAILABLE)
        if login.os_owner_id != context.peer.os_owner_id:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="profile_selection_owner_mismatch")
        if isinstance(request, ProfileListingRequest):
            return self._profile_listing(context, request)
        if isinstance(request, LoginTargetRequest):
            target = resolve_login_target(root=self.root, name=request.name)
            return LoginTargetReply(
                request_id=request.request_id,
                runtime_boot_id=self.boot,
                connection_id=context.connection_id,
                profile_id=None if target is None else UUID(str(target.bucket_id)),
                label=None if target is None else target.label,
            )
        if request.watch:
            # Watch before reading, so a change racing this read still cues the watcher.
            self.watch_sign_in(context)
        selected, signed_in, presence = observe_active_profile(
            root=self.root, storage_identity=self.storage_identity, login=login, instant=self._wall_clock()
        )
        return ActiveProfileReply(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            selected_profile_id=selected,
            signed_in_profile_id=signed_in,
            presence=presence,
        )

    def _profile_listing(
        self: RuntimeProfileConnections, context: ConnectionContext, request: ProfileListingRequest
    ) -> ProfileListingReply:
        """List the profiles by label, as ``config profile list`` does, without starting any process."""
        listing = observe_profile_listing(root=self.root)
        rows = listing.result().profiles if listing.inventory.recognized else ()
        return ProfileListingReply(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            profiles=tuple(
                ProfileListingEntry(
                    name=row.name,
                    active=row.active,
                    publication_unconfirmed=row.publication_unconfirmed,
                    creation_unresolved=row.creation_unresolved,
                )
                for row in rows
            ),
            complete=listing.inventory.recognized,
        )

    def _sign_in_query(
        self: RuntimeProfileConnections, context: ConnectionContext, channel: ByteChannel, request: SignInStatusRequest
    ) -> SignInStatusReply:
        login = self._capture(channel).observe(credential_facilities=Availability.UNAVAILABLE)
        if login.os_owner_id != context.peer.os_owner_id:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="sign_in_status_owner_mismatch")
        if request.watch:
            # Watch before reading, so a change racing this read still cues the watcher.
            self.watch_sign_in(context)
        status = observe_sign_in(
            root=self.root,
            storage_identity=self.storage_identity,
            profile_id=request.profile_id,
            login=login,
            instant=self._wall_clock(),
        )
        status = self._with_sign_out(request.profile_id, status)
        if request.watch and status.presence is not SignInPresence.PRESENT:
            self.prepare_for_sign_in(request.profile_id, context)
        return SignInStatusReply(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            profile_id=request.profile_id,
            status=status,
        )

    def _with_sign_out(self: RuntimeProfileConnections, profile_id: UUID, status: SignInStatus) -> SignInStatus:
        """Add the sign-out by time this runtime announced, or the limit that ended the last sign-in.

        Read without the profile guard: both are notices, and the change of
        either cues every watcher to read again.
        """
        with self._guard:
            host = self._profiles.get(profile_id)
        if host is None:
            return status
        if status.presence is SignInPresence.PRESENT:
            return status.model_copy(update={"sign_out": host.authority.sign_out_signal})
        reason = host.authority.expired_by
        if status.presence is not SignInPresence.ABSENT or reason is None:
            return status
        settings = load_settings()
        limit = (
            settings.cadrumo_bucket_default_idle_lock_minutes
            if reason is SignOutReason.IDLE
            else settings.cadrumo_bucket_default_session_absolute_minutes
        )
        return status.model_copy(update={"expired": SignInExpiry(reason=reason, limit_minutes=limit)})

    def _dispatch_profile_request(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: AttendanceAsk
        | AttendanceDecide
        | ProfileLoginStatusQuery
        | ProfileLogin
        | ProfileDisclosurePageRequest
        | HeldWorkReport
        | SessionRequest,
    ) -> (
        AttendancePending
        | AttendanceInventory
        | AttendanceDecided
        | ProfileStatus
        | ProfileLoginPending
        | ProfileDisclosurePage
        | SessionsLocked
        | HumanSignedOut
        | AccessDenied
        | AccessRefusal
    ):
        if isinstance(request, AttendanceAsk):
            result = self._attendance_ask(context, channel, request)
        elif isinstance(request, AttendanceDecide):
            result = self._attendance_decide(context, request)
        elif isinstance(request, ProfileLoginStatusQuery):
            result = self._login_status(context, request)
        elif isinstance(request, ProfileLogin):
            result = self._login(context, channel, request)
            if not isinstance(result, AccessDenied):
                # Admission has published the session and minted any receipt.
                self._sign_in_changed()
        elif isinstance(request, ProfileDisclosurePageRequest):
            result = self._disclosure_page(context, request)
        elif isinstance(request, HeldWorkReport):
            result = self._report_held_work(context, request)
        else:
            result = self._session(context, request)
        return result

    def _require_session_request(
        self: RuntimeProfileConnections, context: ConnectionContext, channel: ByteChannel, request: object
    ) -> None:
        if context.runtime_boot_id != self.boot or context.peer != channel.peer:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="session_context_rebound")
        if not self._admitting():
            raise RefusalError(RefusalCode.DRAINING)
        if (
            isinstance(request, HeldWorkReport)
            or (isinstance(request, SessionRequest) and request.action == "session_activity")
        ) and self._nonhuman_peer(context, channel):
            raise ProfileAccessRefusedError(AccessDenialCode.PERSON_ACT_REQUIRED)

    def handle(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: ProfileLogin
        | ProfileLoginStatusQuery
        | SessionRequest
        | ProfileDisclosurePageRequest
        | HeldWorkReport
        | SignInStatusRequest
        | ActiveProfileRequest
        | LoginTargetRequest
        | ProfileListingRequest
        | AttendanceAsk
        | AttendanceDecide,
    ) -> (
        ProfileStatus
        | ProfileLoginPending
        | ProfileDisclosurePage
        | SessionsLocked
        | SignInStatusReply
        | ActiveProfileReply
        | LoginTargetReply
        | ProfileListingReply
        | HumanSignedOut
        | AttendancePending
        | AttendanceInventory
        | AttendanceDecided
        | AccessRefusal
    ):
        """Keep credentials out of request/response documents and refuse unknown authority."""
        sign_in = None
        recovery: int | None = None
        try:
            self._require_session_request(context, channel, request)
            if isinstance(request, SignInStatusRequest):
                return self._sign_in_query(context, channel, request)
            if isinstance(request, ActiveProfileRequest | LoginTargetRequest | ProfileListingRequest):
                return self._profile_selection(context, channel, request)
            result = self._dispatch_profile_request(context, channel, request)
            if not isinstance(result, AccessDenied):
                return result
            code = result.code
            sign_in = result.sign_in
            recovery = result.recovery_remaining_seconds
        except (AutomationCustodyError, ProfileAccessRefusedError) as error:
            code = error.reason
            if isinstance(error, ProfileAccessRefusedError):
                sign_in = error.sign_in
                recovery = error.recovery_remaining_seconds
            log_boundary_failure(_LOGGER, "profile_request_refused", error, level=logging.INFO)
        except RefusalError as error:
            code = error.reason
            log_boundary_failure(_LOGGER, "profile_request_refused", error, level=logging.WARNING)
        if sign_in is not None and sign_in.reason == "credential_rejected":
            # Frontends already name a wrong password by this code; the sign-in reason adds it to the closed set.
            code = AutomationCustodyCode.CREDENTIAL_REJECTED
        return AccessRefusal(
            request_id=request.request_id,
            runtime_boot_id=self.boot,
            connection_id=context.connection_id,
            code=code,
            sign_in=sign_in,
            recovery_remaining_seconds=recovery,
        )

    def disconnect(self: RuntimeProfileConnections, context: ConnectionContext) -> None:
        """Release only this connection's authority; keep native login provenance separate."""
        with self._guard:
            # The attach ends with its connection, before anything else of the connection is released.
            self._application_attaches.pop(context.connection_id, None)
        # Closing the attach or the door's control connection revokes the door and ends its connections.
        self._doors.disconnected(context.connection_id)
        self._cancel_connection_login(context)
        self._cancel_service_admissions(context.connection_id)
        self._events.disconnect(context)
        self._views.disconnect(context.connection_id)
        self._enrollments.disconnect(context.connection_id)
        self._forget_attendance(context.connection_id)
        with self._guard:
            connection = self._connections.get(context.connection_id)
            host = None if connection is None else self._profiles.get(connection.profile_id)
        try:
            if host is not None:
                with host.guard:
                    # End admission before fallible cleanup, on the same fence as lease publication.
                    with self._guard:
                        if connection is not None:
                            connection.disconnecting = True
                    host.authority.disconnect(context.connection_id)
        finally:
            if host is not None:
                host.approvals.retire_connection(context.connection_id)
            with self._guard:
                self._connections.pop(context.connection_id, None)
                self._language_observations.pop(context.connection_id, None)
                self._notice_connections.pop(context.connection_id, None)
                self._services.pop(context.connection_id, None)
                self._sign_in_watchers.discard(context.connection_id)
                self._operation_watches.pop(context.connection_id, None)
            # A run waiting on a service that just went away is answered now, not at its deadline.
            self._fail_model_runs(context.connection_id)
            if connection is not None and connection.session_id is not None:
                # A held sign-in lives on its connection and ends with it.
                self._sign_in_changed()
