"""Runtime admission behavior for profile connections."""

from __future__ import annotations

import time
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from cadrumo.adapters.persistence.storage.custody.automation_profile import current_automation_profile_binding
from cadrumo.adapters.persistence.storage.custody.automation_store import AutomationControlStore
from cadrumo.application.operations.person_acts import is_persons_frontend
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo_client.contracts.access_management import (
    AutomationDeny,
    ProfileRecoveryPrepare,
    ProfileResume,
    SessionInventory,
)
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import Availability
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.bootstrap import PasswordResetPrepare
from cadrumo_client.contracts.contracts import ByteChannel, RefusalCode, RefusalError, ShutdownIncompleteError
from cadrumo_client.contracts.enrollment_access import EnrollmentPrepare
from cadrumo_client.contracts.installation import Installation
from cadrumo_client.contracts.profile_access import ProfileLogin, ProfileStatus
from cadrumo_client.contracts.service_access import ApplicationAttach, ApplicationAttached, PeerClass
from cadrumo_client.contracts.transport import ConnectionContext
from cadrumo_client.transport.installation import installation

from ..application.development_root import require_development_form
from .desktop_holder_identity import ApplicationAttachment, development_application_attach, verify_application_attach
from .profile_connection import ProfileConnection
from .profile_host import RuntimeProfileHost

if TYPE_CHECKING:
    from .profile_connections import RuntimeProfileConnections


type _ExistingRuntimeAccessRequest = AutomationDeny | ProfileResume | SessionInventory

_HELD_FENCE_FIRST_WAIT_SECONDS = 0.01
"""How long an admission first leaves a replaced incarnation's held fence before trying it again."""

_HELD_FENCE_LONGEST_WAIT_SECONDS = 0.25
"""The wait between tries grows to this: a commit body or a containment holds its fence for a while."""


def require_host_admission(admitting: bool, profile_id: UUID, mutations: set[UUID]) -> None:
    """Refuse host selection while draining or custody mutation is reserved."""
    if not admitting or profile_id in mutations:
        raise RefusalError(RefusalCode.DRAINING)


def admitted_installation(
    current: Installation | None, root: Path, storage_identity: str, os_owner_id: str
) -> Installation:
    """Read the installation lazily and match its native owner."""
    if current is None:
        current = installation(storage_root=root, os_owner_id=os_owner_id, storage_identity=storage_identity)
    return current


def require_installation_owner(current: Installation, os_owner_id: str) -> None:
    """Reject an installation belonging to another native owner."""
    if current.os_owner_id != os_owner_id:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="installation_owner_mismatch")


class ProfileConnectionAdmissionMixin:
    """Own the admission behavior of the profile connection service."""

    def _host(self: RuntimeProfileConnections, profile_id: UUID, context: ConnectionContext) -> RuntimeProfileHost:
        deadline = time.monotonic() + 15
        while True:
            with self._guard:
                require_host_admission(self._admitting(), profile_id, self._custody_mutations)
                self._installation = admitted_installation(
                    self._installation, self.root, self.storage_identity, context.peer.os_owner_id
                )
                require_installation_owner(self._installation, context.peer.os_owner_id)
                binding = current_automation_profile_binding(
                    profile_id=profile_id,
                    installation_id=self._installation.installation_id,
                    os_owner_id=self._installation.os_owner_id,
                    root=self.root,
                )
                existing = self._profiles.get(profile_id)
                if existing is not None and existing.store.binding == binding:
                    return existing
                if existing is None:
                    registry = self._registry
                    if registry is None:
                        # Direct in-process hosts may omit startup preparation. The
                        # installed server calls prepare_registry before listening.
                        registry = self.prepare_registry()
                    store = AutomationControlStore(
                        root=self.root, binding=binding, secrets_store_factory=self._secret_store
                    )
                    # An eligible native peer has selected this exact verified
                    # binding. Finish only a surviving earlier denial; failure
                    # keeps its fence, while password admission stays independent.
                    store.reconcile_denial()
                    host = RuntimeProfileHost(
                        store=store,
                        runtime_boot_id=self.boot,
                        registry=registry,
                        connected=self._connected,
                        logins=self._observed_login_contexts,
                        admitting=lambda: self._private_work_available() and profile_id not in self._custody_mutations,
                        recipient=self._enrollments.recipient,
                        worker_script=self._worker_script,
                        wall_clock=self._wall_clock,
                        retired=self._publish_retirement,
                        operations_advanced=partial(self._operations_advanced, profile_id),
                        model_runs=partial(self._relay_model_run, profile_id),
                        suspended=partial(self._sessions_suspended, profile_id),
                        rebound=self._cue_lease_holders,
                        sign_out=self._sign_out_signalled,
                        recovery=self._custody_recovery,
                        worker_lost=self.lifecycle_changed,
                        fixed_clock=self.fixed_clock,
                        key_gate=self._key_gate,
                    )
                    if not self._admitting():
                        raise RefusalError(RefusalCode.DRAINING)
                    self._profiles[profile_id] = host
                    return host
            # Retirement needs callbacks that may borrow connection state.
            # Release the connection guard before waiting for containment.
            retired = self._retire_once_fence_is_free(profile_id, existing, deadline=deadline)
            if retired is None:
                continue
            if not retired:
                raise AutomationCustodyError(AutomationCustodyCode.CONFLICT)
            self._remove_retired_host(existing)

    def _retire_once_fence_is_free(
        self: RuntimeProfileConnections, profile_id: UUID, replaced: RuntimeProfileHost, *, deadline: float
    ) -> bool | None:
        """Retire a replaced incarnation, waiting out another owner's hold on its fence.

        Another owner holds the fence during a commit body, or during a
        containment already under way. Its hold is not this admission's
        refusal, so the retirement is tried again inside the same bound. The
        wait reads nothing from disk and holds no guard: the profile binding
        is observed again only when the incarnation has left service, which
        ``None`` reports.
        """
        wait = _HELD_FENCE_FIRST_WAIT_SECONDS
        while True:
            if time.monotonic() >= deadline:
                raise AutomationCustodyError(AutomationCustodyCode.CONFLICT)
            try:
                retired = replaced.retire_replaced_binding(deadline=deadline)
            except (RefusalError, ShutdownIncompleteError, ExceptionGroup):
                raise AutomationCustodyError(AutomationCustodyCode.CONFLICT) from None
            if retired is not None:
                return retired
            self.stop.wait(min(wait, max(0.0, deadline - time.monotonic())))
            wait = min(wait * 2, _HELD_FENCE_LONGEST_WAIT_SECONDS)
            with self._guard:
                if not self._admitting() or profile_id in self._custody_mutations:
                    raise RefusalError(RefusalCode.DRAINING)
                if self._profiles.get(profile_id) is not replaced:
                    return None

    def _prepare(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: ProfileLogin,
    ) -> tuple[ProfileConnection, RuntimeProfileHost]:
        self.validate_login_request(request)
        service_class = self._nonhuman_peer_class(context, channel)
        if service_class is not None and is_persons_frontend(request.frontend):
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="nonhuman_peer_person_frontend")
        if request.method in {"password", "receipt"}:
            self._require_persons_frontend(request.frontend)
        peer_class = service_class or PeerClass.LOCAL_CLIENT
        if request.frontend is OperationFrontendProjection.DESKTOP:
            # Only the desktop-window evidence raises the class; the frontend the client names alone never does.
            peer_class = self._verify_desktop_holder(context, channel, request)
        if request.frontend is OperationFrontendProjection.INSTALLED_SERVICE:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        connection = self._existing_or_captured_connection(context, channel, request, peer_class)
        host = self._host(request.profile_id, context)
        with host.guard:
            self._prepare_profile_login(connection, host, context, request)
        return connection, host

    def application_attach(
        self: RuntimeProfileConnections, context: ConnectionContext, channel: ByteChannel, request: ApplicationAttach
    ) -> ApplicationAttached:
        """Verify this connection as the desktop application and hold its process until the connection closes.

        The attach grants no session, no profile and no sign-in. A connection
        attaches once, and never after it holds a profile login or a service
        registration; either is refused with its own check, which ends the
        connection and so any attach it held.
        """
        if context.runtime_boot_id != self.boot or context.peer != channel.peer:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="application_attach_context_rebound")
        self._require_attach_unheld(context)
        # Native process inspection can stall; it runs outside the connection guard.
        descriptor = self._service_descriptors.get("desktop-session")
        if descriptor is None and not self._service_descriptors:
            # A package with no installed descriptors attaches only on a marked development root.
            require_development_form(
                self.root, self.storage_identity, check="application_attach_development_form_refused"
            )
            attachment = development_application_attach(context, channel)
        else:
            attachment = verify_application_attach(context, channel, descriptor, self._service_verifier)
        with self._guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            self._require_attach_unheld(context)
            self._application_attaches[context.connection_id] = attachment
        return ApplicationAttached(
            request_id=request.request_id, runtime_boot_id=self.boot, connection_id=context.connection_id
        )

    def _require_attach_unheld(self: RuntimeProfileConnections, context: ConnectionContext) -> None:
        with self._guard:
            if context.connection_id in self._application_attaches:
                raise RefusalError(RefusalCode.INVALID_FRAME, check="application_attach_repeated")
            if (
                context.connection_id in self._connections
                or context.connection_id in self._pending_logins
                or context.connection_id in self._services
            ):
                raise RefusalError(RefusalCode.INVALID_FRAME, check="application_attach_after_login")

    def application_attachment(self: RuntimeProfileConnections, connection_id: UUID) -> ApplicationAttachment | None:
        """Return the desktop application the open connection ``connection_id`` attached as, if it did."""
        with self._guard:
            return self._application_attaches.get(connection_id)

    @staticmethod
    def validate_login_request(request: ProfileLogin) -> None:
        """Refuse a login whose method and options do not belong together, on any frontend.

        A sign-in holds the profile's whole ceiling, so neither a password nor
        the proof of a stored sign-in takes a narrowing scope. Only a password
        login can ask for the sign-in to be stored: a proof resumes one that
        already is, and a key stores none.
        """
        if request.method in {"password", "receipt"} and request.scope is not None:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        if request.persist_receipt and request.method != "password":
            raise RefusalError(RefusalCode.INVALID_FRAME)

    def _existing_or_captured_connection(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: ProfileLogin,
        peer_class: PeerClass,
    ) -> ProfileConnection:
        with self._guard:
            previous = self._connections.get(context.connection_id)
        if previous is not None:
            if (
                previous.context != context
                or previous.profile_id != request.profile_id
                or previous.frontend != request.frontend
                or previous.requested_scope != request.scope
                or previous.method in {"enrollment", "bootstrap-reset", "bootstrap-delete"}
            ):
                raise AutomationCustodyError(AutomationCustodyCode.CONFLICT)
            return previous
        login = self._capture(channel)
        observed = login.observe(credential_facilities=Availability.UNAVAILABLE)
        if not observed.active or observed.os_owner_id != context.peer.os_owner_id:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="login_owner_inactive_or_mismatch")
        return ProfileConnection(
            context,
            login,
            uuid4(),
            request.profile_id,
            request.frontend,
            requested_scope=request.scope,
            peer_class=peer_class,
        )

    def _prepare_profile_login(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: ProfileLogin,
    ) -> None:
        if not self._admitting():
            raise RefusalError(RefusalCode.DRAINING)
        rebinding = self._retire_invalid_prior_session(connection, host, context, request)
        observation = connection.login.observe(credential_facilities=Availability.UNAVAILABLE)
        if not observation.active:
            raise AutomationCustodyError(AutomationCustodyCode.NEEDS_USER)
        connection.method = request.method
        connection.persist_human_receipt = request.persist_receipt
        if request.method in {"password", "receipt"} and not rebinding:
            # A rebind keeps the client the suspended lease was issued to.
            connection.client_id = uuid4()
        with self._guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            self._connections[context.connection_id] = connection
            self._logins[connection.login.login_id] = connection.login

    def _retire_invalid_prior_session(
        self: RuntimeProfileConnections,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        context: ConnectionContext,
        request: ProfileLogin,
    ) -> bool:
        """Retire a prior session this login replaces; return whether it is a suspended one the login may rebind."""
        if connection.session_id is None:
            return False
        try:
            prior = self._status(connection, host, request.request_id, connection.session_id)
            denial = prior.status.denial if isinstance(prior, ProfileStatus) else prior.code
        except AutomationCustodyError:
            denial = AccessDenialCode.CUSTODY_UNAVAILABLE
        if denial is None:
            raise AutomationCustodyError(AutomationCustodyCode.CONFLICT)
        if denial is AccessDenialCode.CUSTODY_RECOVERING:
            # The session waits for exactly this connection's fresh proof; the authority decides whether it fits.
            return True
        host.authority.disconnect(context.connection_id)
        connection.session_id = None
        return False

    def _prepare_enrollment(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: EnrollmentPrepare,
    ) -> tuple[ProfileConnection, RuntimeProfileHost]:
        """Bind a new recipient or the exact currently authenticated root key."""
        # Requesting or changing a key is the person's act, never an automation's.
        self._require_persons_frontend(request.frontend)
        if request.session_id is None:
            return self._prepare_unadmitted(context, channel, request, method="enrollment")
        if context.runtime_boot_id != self.boot or context.peer != channel.peer:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="enrollment_context_rebound")
        connection = self._connected(context.connection_id)
        if (
            connection.context != context
            or connection.profile_id != request.profile_id
            or connection.frontend != request.frontend
            or connection.method != "api_key"
            or connection.session_id != request.session_id
        ):
            raise AutomationCustodyError(AutomationCustodyCode.CREDENTIAL_REJECTED)
        host = self._host(request.profile_id, context)
        with host.guard:
            host.authority.automation_request_session(
                connection_id=context.connection_id, session_id=request.session_id
            )
        return connection, host

    def _prepare_unadmitted(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        request: EnrollmentPrepare | ProfileRecoveryPrepare | PasswordResetPrepare,
        *,
        method: str,
    ) -> tuple[ProfileConnection, RuntimeProfileHost]:
        """Bind a verified native context without publishing a profile access lease."""
        if context.runtime_boot_id != self.boot or context.peer != channel.peer:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="unadmitted_context_rebound")
        if self._nonhuman_peer(context, channel):
            # Enrollment, recovery and reset are the person's acts; the automation's tree takes none.
            raise ProfileAccessRefusedError(AccessDenialCode.PERSON_ACT_REQUIRED)
        with self._guard:
            if context.connection_id in self._connections:
                raise AutomationCustodyError(AutomationCustodyCode.CONFLICT)
        login = self._capture(channel)
        observed = login.observe(credential_facilities=Availability.UNAVAILABLE)
        if not observed.active or observed.os_owner_id != context.peer.os_owner_id:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="automation_login_inactive_or_mismatch")
        host = self._host(request.profile_id, context)
        # A service or service-tree peer was refused above, and no holder evidence is taken here.
        connection = ProfileConnection(
            context,
            login,
            uuid4(),
            request.profile_id,
            request.frontend,
            method=method,
            peer_class=PeerClass.LOCAL_CLIENT,
        )
        with host.guard, self._guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            if context.connection_id in self._connections:
                raise AutomationCustodyError(AutomationCustodyCode.CONFLICT)
            self._connections[context.connection_id] = connection
            self._logins[login.login_id] = login
        return connection, host
