"""Local connection lifecycle over the existing profile authentication authority."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import BoundedSemaphore, Condition, Event, RLock, Thread
from typing import TYPE_CHECKING
from uuid import UUID

from cadrumo.adapters.persistence.storage.bucket.output_language_hint import BucketOutputLanguageHintReader
from cadrumo.adapters.persistence.storage.custody.automation_store_composition import installed_automation_secret_store
from cadrumo.adapters.persistence.storage.custody.paths import profile_custody_path
from cadrumo.application.operations.models import OperationId
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.user_profile.access_contracts import (
    AccessSession,
    OsLoginContext,
    SessionKind,
)
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.api_key_store_port import ApiKeyStorePort
from cadrumo.application.user_profile.automation_custody_port import AutomationSecretStore
from cadrumo.core.diagnostic_log import DiagnosticValue, diagnostic_event
from cadrumo.core.logging import get_logger
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.time.clock import wall_now
from cadrumo.core.time.fixed_clock import FixedClock
from cadrumo.entrypoints.operation_composition import build_manifest_operation_registry
from cadrumo_client.contracts.access_vocabulary import Availability
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.contracts import ByteChannel, ExitReason, RefusalCode, RefusalError
from cadrumo_client.contracts.installation import Installation
from cadrumo_client.contracts.login import LoginEvidence, LoginInventory
from cadrumo_client.contracts.service_access import InstalledServiceDescriptor, NativeServiceVerifier
from cadrumo_client.contracts.session_events import (
    ConnectionEvent,
    ServiceLeaseChanged,
    SessionEvent,
    SignInChanged,
    SignOutSignalled,
)
from cadrumo_client.contracts.sign_out_signal import SignOutSignal
from cadrumo_client.contracts.transport import ConnectionContext
from cadrumo_client.transport.native_wake import NativeWake
from cadrumo_runtime.contracts.profile_host import ProfileDrainResult

from ..adapters.login import capture_runtime_login
from ..adapters.service_descriptors import installed_service_descriptors
from ..adapters.service_verification import InstalledNativeServiceVerifier
from ..application.door_switch import DoorSwitchStore
from ..application.session_authority_core import CustodyRecoveryPolicy
from .access_management import RuntimeAccessManagement
from .bootstrap_delete import RuntimeBootstrapDeleteMixin
from .bootstrap_reset import RuntimeBootstrapMixin
from .credential_prune import CredentialPruneReport, CredentialPruneSkipped, prune_owned_credentials
from .door_admission import ProfileConnectionDoorMixin, RuntimeDoorAdmission
from .door_key_sessions import ProfileConnectionDoorKeyMixin
from .earlier_boot_settlement import settle_earlier_boot_operations
from .enrollment_connections import RuntimeEnrollmentConnections
from .first_operation_models import prepare_first_operation_models
from .installation_door import RuntimeInstallationDoorMixin
from .lifecycle_guard import RuntimeLifecycleGuard
from .login_inventory_reading import (
    HeldLogin,
    LoginObservation,
    has_eligible_login,
    has_uncertain_login,
    has_unreported_login,
    login_witness_loss_fields,
    read_login_inventory,
)
from .login_sign_in_sweep import sweep_observed_sign_ins
from .notice_observation import NoticeObservation, start_notice_observation
from .notice_upgrade import flush_upgrade_notices
from .profile_connection import ProfileConnection
from .profile_connection_access import ProfileConnectionAccessMixin
from .profile_connection_admission import ProfileConnectionAdmissionMixin
from .profile_connection_attendance import AttendedConnection, PendingAttendance, ProfileConnectionAttendanceMixin
from .profile_connection_drain import ProfileConnectionDrainMixin, ProfileDrainRecord
from .profile_connection_extension_records import ProfileConnectionExtensionRecordsMixin
from .profile_connection_login import PendingProfileLogin, ProfileConnectionLoginMixin
from .profile_connection_model_runs import PendingModelRun, ProfileConnectionModelRunsMixin
from .profile_connection_operation_run import ProfileConnectionOperationRunMixin
from .profile_connection_operations import ProfileConnectionOperationMixin
from .profile_connection_person_acts import ProfileConnectionPersonActMixin
from .profile_connection_services import ProfileConnectionServicesMixin
from .profile_connection_sessions import ProfileConnectionSessionMixin
from .profile_host import RuntimeProfileHost
from .profile_language_observation import observe_language
from .service_connection_records import PendingServiceAdmission, ServiceConnection
from .session_events import RuntimeSessionEvents
from .shutdown import request_runtime_stop
from .view_stream_relay import ViewStreamRelay

if TYPE_CHECKING:
    from .desktop_holder_identity import ApplicationAttachment
    from .installation_composition import InstallationActRegistry

_LOGGER = get_logger(__name__)

# Lifecycle passes stay this far apart, and where nothing reports a login's
# changes it is also how often that login is observed.
_LIFECYCLE_INTERVAL_SECONDS = 0.5
_UNHELD_WORKER_RECHECK_SECONDS = 5.0
"""How often a signed-out worker still settling an operation is asked whether it has finished."""


def _worker_start_failure_fields(error: BaseException) -> dict[str, DiagnosticValue]:
    """Name a failed worker start by type and refusing check; the exit itself is logged where it was observed."""
    return {
        "error_type": type(error).__name__,
        "refusal_check": error.check if isinstance(error, RefusalError) else None,
    }


class RuntimeProfileConnections(
    RuntimeBootstrapMixin,
    RuntimeBootstrapDeleteMixin,
    RuntimeInstallationDoorMixin,
    ProfileConnectionPersonActMixin,
    ProfileConnectionServicesMixin,
    ProfileConnectionLoginMixin,
    ProfileConnectionExtensionRecordsMixin,
    ProfileConnectionModelRunsMixin,
    ProfileConnectionAdmissionMixin,
    ProfileConnectionAccessMixin,
    ProfileConnectionAttendanceMixin,
    ProfileConnectionSessionMixin,
    ProfileConnectionOperationMixin,
    ProfileConnectionOperationRunMixin,
    ProfileConnectionDrainMixin,
    ProfileConnectionDoorMixin,
    ProfileConnectionDoorKeyMixin,
):
    """Keep native connection identity distinct from key routing and proof of possession."""

    def __init__(
        self,
        *,
        storage_root: Path,
        storage_identity: str,
        runtime_boot_id: UUID,
        stop: Event,
        capture_login: Callable[[ByteChannel], LoginEvidence] = capture_runtime_login,
        login_inventory: Callable[[], LoginInventory] | None = None,
        secret_store: Callable[[], AutomationSecretStore] = installed_automation_secret_store,
        worker_script: Path | None = None,
        wall_clock: Callable[[], datetime] = wall_now,
        os_owner_id: str | None = None,
        installation_acts: InstallationActRegistry | None = None,
        service_descriptors: tuple[InstalledServiceDescriptor, ...] | None = None,
        service_verifier: NativeServiceVerifier | None = None,
        custody_recovery: CustodyRecoveryPolicy | None = None,
        fixed_clock: FixedClock | None = None,
    ) -> None:
        """Defer installation/profile/store access until an eligible peer requests login.

        ``installation_acts`` names the handlers of the sessionless installation
        door; the installed composition is used when none is given.
        ``fixed_clock`` is the fixed clock this runtime admitted at its start, the
        only source of the value its profile workers are told.
        """
        self.root, self.storage_identity, self.boot, self.stop = storage_root, storage_identity, runtime_boot_id, stop
        self._capture, self._secret_store = capture_login, secret_store
        self._login_inventory = login_inventory
        self._os_owner_id = os_owner_id
        self._eligible_login_seen = False
        self._login_lifecycle_available = False
        self._worker_script, self._wall_clock = worker_script, wall_clock
        self.fixed_clock = fixed_clock
        self._custody_recovery = custody_recovery
        self._guard = RLock()
        self._human_handover_guard = RLock()
        self._drain_guard = RuntimeLifecycleGuard()
        self._drain_records: dict[UUID, ProfileDrainRecord] | None = None
        self._drain_result: ProfileDrainResult | None = None
        self._installation: Installation | None = None
        self._registry: OperationRegistry | None = None
        self._installation_acts = installation_acts
        self._profiles: dict[UUID, RuntimeProfileHost] = {}
        self._custody_mutations: set[UUID] = set()
        self._submission_slots = BoundedSemaphore(4)
        self._connections: dict[UUID, ProfileConnection] = {}
        self._pending_logins: dict[UUID, PendingProfileLogin] = {}
        self._login_slots = BoundedSemaphore(4)
        self._attendance: dict[UUID, PendingAttendance] = {}
        self._attendance_holders: dict[UUID, UUID] = {}
        # Per connection, the non-terminal operations it observed and the session it observed them under.
        self._operation_watches: dict[UUID, dict[OperationId, UUID]] = {}
        # A person's submitted changes not yet observed settled, with the connection and session that submitted them.
        self._person_writes: dict[OperationId, tuple[UUID, UUID]] = {}
        # Runs waiting for their operation's settlement report before they observe it.
        self._attended: dict[UUID, AttendedConnection] = {}
        # Connections whose approval ended with the person's session; only a new connection may ask again.
        self._attendance_spent: set[UUID] = set()
        self._events = RuntimeSessionEvents()
        # A revoked door's connections end at their next turn, which retires what they carry.
        self._doors = RuntimeDoorAdmission(self._events.retire)
        self._door_switch_store = DoorSwitchStore(storage_root)
        self._key_store: ApiKeyStorePort | None = None
        # View stream legs, bound to the exact session that submitted each running view.
        self._views = ViewStreamRelay(runtime_boot_id=runtime_boot_id, holds_session=self._holds_session)
        self._sign_in_watchers: set[UUID] = set()
        self._observed_logins: frozenset[tuple[str, bool]] = frozenset()
        self._language_observations: dict[UUID, tuple[UUID, str | None]] = {}
        self._language_hints = BucketOutputLanguageHintReader(storage_root=storage_root)
        self._service_descriptors = {
            item.service_id: item
            for item in (installed_service_descriptors() if service_descriptors is None else service_descriptors)
        }
        self._service_verifier = InstalledNativeServiceVerifier() if service_verifier is None else service_verifier
        self._services: dict[UUID, ServiceConnection] = {}
        # The desktop application each attached connection verified as, until that connection closes.
        self._application_attaches: dict[UUID, ApplicationAttachment] = {}
        self._service_admissions: dict[UUID, PendingServiceAdmission] = {}
        self._service_admission_slots = BoundedSemaphore(4)
        # Worker model runs waiting for the service that was told about them, by run id.
        self._model_runs: dict[UUID, PendingModelRun] = {}
        # Signalled as each model-run disclosure ends, for a lease withdrawal waiting on it.
        self._disclosures = Condition(self._guard)
        self._notice_connections: dict[UUID, tuple[ConnectionContext, LoginEvidence]] = {}
        self._notice_observation: NoticeObservation | None = None
        self._logins: dict[str, LoginEvidence] = {}
        self._closed = False
        self._idle_fenced = False
        self._operation_requests = 0
        self._last_poll = 0.0
        self._last_sign_in_sweep = 0.0
        # What the last sweep was given: logins seen, inventory completeness and hosted profiles.
        self._swept: tuple[frozenset[tuple[str, bool]], bool, frozenset[UUID]] | None = None
        # A pass runs when this is set, at the earliest deadline, or when one
        # that could not finish is owed; never on a timer while nothing changes.
        self._lifecycle = NativeWake()
        self._lifecycle_owed: float | None = None
        # Set from the OS session-change callback, which must not wait on this runtime's guard.
        self._session_change = Event()
        # Each profile's next lapse, as the last pass found it; reading it takes no profile guard.
        self._host_dues: dict[UUID, float] = {}
        self._session_changes_pushed = False
        self._unreported_logins = True
        # Profiles whose worker a sign-in watch has started, or is starting, ahead of their sign-in.
        self._prepared_profiles: set[UUID] = set()
        # The last logon observation, which request-path checks reuse until the OS reports a session change.
        self._login_observation: LoginObservation | None = None
        self._login_changes = 0
        self._enrollments = RuntimeEnrollmentConnections(prepare=self._prepare_enrollment, admitting=self._admitting)
        self._management = RuntimeAccessManagement(
            resolve=self._resolve_access_management,
            validate=self._validate_access_connection,
            lock_changed=self._profile_lock_changed,
            synchronize=self._synchronize_profile_sessions,
        )

    def _holds_session(self, connection_id: UUID, session_id: UUID) -> bool:
        """Whether this connection still holds exactly this session."""
        with self._guard:
            connection = self._connections.get(connection_id)
            return connection is not None and connection.session_id == session_id

    def _publish_retirement(self, event: SessionEvent, session_kind: SessionKind) -> None:
        """Publish exact retirement; services own shutdown of their native descendants.

        Sign-in status is the person's alone, so only a person's lease ending
        cues its watchers; a delegated lease's routine renewal does not.
        """
        self._cancel_service_admissions(event.connection_id, event.session_id)
        # A retired session's views unbind before anyone hears of the retirement.
        self._views.unbind_sessions((event.session_id,))
        withdrawn: list[ServiceLeaseChanged] = []
        with self._guard:
            self._language_observations.pop(event.connection_id, None)
            for connection_id, service in tuple(self._services.items()):
                if service.lease is not None and service.lease.parent_session_id == event.session_id:
                    withdrawn.append(
                        ServiceLeaseChanged(
                            runtime_boot_id=self.boot, connection_id=connection_id, profile_id=service.lease.profile_id
                        )
                    )
                    self._withdraw_lease(service)
        self._events.publish(event)
        for cue in withdrawn:
            self._events.publish_cue(cue)
        if session_kind is SessionKind.HUMAN:
            self._sign_in_changed()

    def _sign_out_signalled(self, signal: SignOutSignal, leases: tuple[AccessSession, ...]) -> None:
        """Tell each service approved under these leases, and have the person's windows read their status.

        The approval names the service, not its short attended session, which
        may be between renewals. An outside agent's connection hears nothing.
        """
        persons = {lease.session_id for lease in leases}
        with self._guard:
            services = tuple(
                service.lease
                for service in self._services.values()
                if service.lease is not None and service.lease.parent_session_id in persons
            )
        for lease in services:
            # Not a cue: a withdrawal must not be folded into the announcement still waiting to be written.
            self._events.publish(
                SignOutSignalled(
                    runtime_boot_id=self.boot,
                    connection_id=lease.connection_id,
                    profile_id=lease.profile_id,
                    signal=signal,
                )
            )
        self._sign_in_changed()

    def watch_sign_in(self, context: ConnectionContext) -> None:
        """Cue this connection on every later change that can move any sign-in status, until it disconnects."""
        with self._guard:
            self._sign_in_watchers.add(context.connection_id)

    def prepare_for_sign_in(self, profile_id: UUID, context: ConnectionContext) -> None:
        """Start a watched, signed-out profile's worker in the background so its sign-in finds it ready.

        The worker holds no key or lease until a sign-in installs one. If it
        cannot start here, the sign-in starts it, as it always did. Only a
        committed profile is prepared, and only once the operation registry is
        ready: preparing must never build the registry under the guard that
        every other request waits on.
        """
        committed = profile_custody_path(profile_id, StorageCategory.PROFILE_CAPSULE_COMMIT, root=self.root)
        if not committed.is_file():
            return
        with self._guard:
            if not self._admitting() or self._registry is None or profile_id in self._prepared_profiles:
                return
            self._prepared_profiles.add(profile_id)

        def prepare() -> None:
            # Built before the worker starts, so no first read can race their build.
            prepare_first_operation_models()
            try:
                self._host(profile_id, context).owner.prepare()
            except (RefusalError, AutomationCustodyError, ProfileAccessRefusedError, OSError) as error:
                with self._guard:
                    self._prepared_profiles.discard(profile_id)
                diagnostic_event(
                    _LOGGER,
                    "profile worker not started before sign-in",
                    level=logging.DEBUG,
                    fields=_worker_start_failure_fields(error),
                )

        Thread(target=prepare, name="profile-worker-prepare", daemon=True).start()

    def _sign_in_changed(self) -> None:
        """Cue every sign-in watcher; each re-reads a status that still decides for itself."""
        with self._guard:
            watchers = tuple(self._sign_in_watchers)
        for connection_id in watchers:
            self._events.publish_cue(SignInChanged(runtime_boot_id=self.boot, connection_id=connection_id))

    def connect_events(
        self, context: ConnectionContext, channel: ByteChannel | None = None, *, queued: NativeWake | None = None
    ) -> None:
        """Register a native-verified connection without admitting profile access."""
        self._events.connect(context, queued)
        if context.lifecycle_notices and channel is not None:
            if channel.peer != context.peer:
                raise RefusalError(RefusalCode.PEER_UNTRUSTED)
            login = self._capture(channel)
            if login.observe(credential_facilities=Availability.UNAVAILABLE).os_owner_id != context.peer.os_owner_id:
                raise RefusalError(RefusalCode.PEER_UNTRUSTED)
            with self._guard:
                self._notice_connections[context.connection_id] = context, login

    def take_events(self, context: ConnectionContext) -> tuple[ConnectionEvent, ...]:
        """Let the connection's sole writer drain its bounded event queue."""
        return self._events.take(context)

    def observe_profile_language(self, profile_id: UUID, *, establish_baseline: bool = False) -> None:
        """Cue each session of the profile that has not yet heard its current language hint.

        Only an operation's worker writes this hint, mirroring the canonical CAS
        write, so operation traffic for the profile is the one moment it can have
        moved. Consumers must re-read the canonical preference through their held
        exact-profile session; a hint and its notification confer neither a value
        nor access authority.
        """
        observe_language(
            profile_id,
            hints=self._language_hints,
            boot=self.boot,
            guard=self._guard,
            connections=self._connections,
            observations=self._language_observations,
            events=self._events,
            establish_baseline=establish_baseline,
        )

    def event_flushed(self, context: ConnectionContext, event: ConnectionEvent) -> None:
        """Record transport completion without granting session or user acknowledgement."""
        self._events.flushed(context, event)

    def _notify_upgrade(self, deadline: float) -> bool:
        if not self._guard.acquire(timeout=max(0.0, deadline - time.monotonic())):
            return False
        try:
            if self._closed or time.monotonic() >= deadline:
                return False
            if self._notice_observation is not None and not self._notice_observation.done():
                return False
            connections = tuple(self._notice_connections.values())
            # Completed earlier attempts are discarded: only this attempt's
            # fresh observation may influence its bounded notification fence.
            observation = start_notice_observation(connections, deadline=deadline)
            self._notice_observation = observation
        finally:
            self._guard.release()
        try:
            eligible = observation.result(timeout=max(0.0, deadline - time.monotonic()))
        except Exception:
            return False
        if eligible is None or time.monotonic() >= deadline:
            return False
        return flush_upgrade_notices(self._events, eligible, deadline)

    def _connected(self, connection_id: UUID) -> ProfileConnection:
        with self._guard:
            connection = self._connections.get(connection_id)
            if self._closed or connection is None:
                raise AutomationCustodyError(AutomationCustodyCode.CREDENTIAL_REJECTED)
            return connection

    def _observed_login_contexts(self) -> tuple[LoginEvidence, ...]:
        """Return the logons an authority check reads, from the last observation while it still stands.

        It stands only while OS session notifications are registered and no
        observed logon's state is unknown. A logon whose logout no notification
        reports changes only by ending, which the lifecycle pass observes at the
        same interval. It is taken afresh after the OS reports a session change,
        when the logons held for connections change, and once it is a
        lifecycle interval old.
        """
        with self._guard:
            peers = frozenset(self._logins)
            held = self._login_observation
        if (
            held is not None
            and self._session_changes_pushed
            and not held.uncertain
            and held.changes == self._login_changes
            and held.peers == peers
            and time.monotonic() - held.observed_at < _LIFECYCLE_INTERVAL_SECONDS
        ):
            return held.logins
        return self._login_contexts()

    def _claim_sign_in_sweep(
        self, logins_seen: frozenset[tuple[str, bool]], complete: bool, eligible: bool
    ) -> tuple[bool, bool, float]:
        with self._guard:
            sweep = (logins_seen, complete, frozenset(self._profiles) if eligible else frozenset())
            instant = time.monotonic()
            sweeping = not eligible or instant - self._last_sign_in_sweep >= 1.0
            # A pass observes logins again through each profile's checks: only
            # a change the rate limit held back is swept later, or each pass
            # would owe the next one forever.
            held_back = not sweeping and sweep != self._swept
            if sweeping:
                self._last_sign_in_sweep, self._swept = instant, sweep
            last_sweep = self._last_sign_in_sweep
        return sweeping, held_back, last_sweep

    def _record_login_availability(
        self,
        eligible: bool,
        inventory: LoginInventory,
        peers: tuple[LoginEvidence, ...],
        observed: tuple[OsLoginContext, ...],
        inventory_elapsed_ms: float,
        observation_elapsed_ms: float,
    ) -> None:
        with self._guard:
            self._login_lifecycle_available = eligible
            if eligible:
                self._eligible_login_seen = True
            elif self._eligible_login_seen:
                # Losing every positive witness also retires custody when
                # absence is UNKNOWN. This availability choice does not prove
                # logout or change grants.
                # The existing server owns bounded drain and custody release.
                diagnostic_event(
                    _LOGGER,
                    "no eligible login witness remains; stopping the runtime",
                    level=logging.WARNING,
                    fields=login_witness_loss_fields(
                        inventory, peers, observed, inventory_elapsed_ms, observation_elapsed_ms
                    ),
                )
                request_runtime_stop(self.stop, ExitReason.LOGIN_WITNESS_LOSS)

    def _login_contexts(self) -> tuple[LoginEvidence, ...]:
        changes = self._login_changes
        with self._guard:
            peers = tuple(self._logins.values())
        if self._login_inventory is None:
            return peers
        reading = read_login_inventory(self._login_inventory, peers)
        inventory, logins, observed = reading.inventory, reading.logins, reading.observed
        inventory_started = reading.started
        inventory_elapsed_ms, observation_elapsed_ms = reading.inventory_elapsed_ms, reading.observation_elapsed_ms
        # A sign-in status reads its peer's login, so a change there moves it too.
        logins_seen = frozenset((login.login_id, login.active) for login in observed)
        with self._guard:
            logins_moved, self._observed_logins = logins_seen != self._observed_logins, logins_seen
        if logins_moved:
            self._sign_in_changed()
        eligible = has_eligible_login(observed)
        # Request threads observe the logins too: one decides under the guard, claiming the sweep it runs.
        sweeping, held_back, last_sweep = self._claim_sign_in_sweep(logins_seen, inventory.complete, eligible)
        if sweeping:
            self._sweep_sign_ins(observed, complete=inventory.complete, include_hosted=not eligible)
        elif held_back:
            self._owe_lifecycle_pass(last_sweep + 1.0)
        # A logon whose logout is not pushed, or one in an unknown state, changes with no session notification.
        self._unreported_logins = has_unreported_login(logins, observed)
        self._record_login_availability(
            eligible, inventory, peers, observed, inventory_elapsed_ms, observation_elapsed_ms
        )
        held = tuple(HeldLogin(login, seen) for login, seen in zip(logins, observed, strict=True))
        with self._guard:
            self._login_observation = LoginObservation(
                changes,
                inventory_started,
                frozenset(login.login_id for login in peers),
                held,
                has_uncertain_login(observed),
            )
        return logins

    def _sweep_sign_ins(self, logins: tuple[OsLoginContext, ...], *, complete: bool, include_hosted: bool) -> None:
        sweep_observed_sign_ins(
            logins,
            complete=complete,
            include_hosted=include_hosted,
            os_owner_id=self._os_owner_id,
            current_installation=self._installation,
            root=self.root,
            storage_identity=self.storage_identity,
            guard=self._guard,
            profiles=self._profiles,
        )

    def _private_work_available(self) -> bool:
        # An idle probe fences new requests, not authority for work already
        # admitted. A busy reply must not revoke that work's callbacks.
        return (
            not self._closed
            and not self.stop.is_set()
            and (self._login_inventory is None or self._login_lifecycle_available)
        )

    def _admitting(self) -> bool:
        return not self._closed and not self._idle_fenced and not self.stop.is_set()

    @contextmanager
    def operation_admission(self) -> Generator[None]:
        """Retain pre-fence submissions until their worker exchange has finished."""
        with self._guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            self._operation_requests += 1
        try:
            yield
        finally:
            with self._guard:
                self._operation_requests -= 1

    def in_flight_operation_count(self, *, timeout: float) -> int | None:
        """Sum worker observations within one bound; unavailable is never zero."""
        deadline = time.monotonic() + timeout
        if not self._guard.acquire(timeout=max(0.0, deadline - time.monotonic())):
            return None
        try:
            hosts = tuple(self._profiles.values())
        finally:
            self._guard.release()
        total = 0
        for host in hosts:
            count = host.owner.in_flight_operation_count(deadline=deadline)
            if count is None:
                return None
            total += count
        return total

    def stop_if_idle(self, reason: ExitReason, *, timeout: float) -> bool:
        """Fence new submissions and stop only with a confirmed empty work inventory."""
        deadline = time.monotonic() + timeout
        if not self._notify_upgrade(deadline):
            return False
        if not self._guard.acquire(timeout=max(0.0, deadline - time.monotonic())):
            return False
        try:
            if self._idle_fenced or self._operation_requests or self._custody_mutations:
                return False
            self._idle_fenced = True
        finally:
            self._guard.release()
        try:
            # Worker callbacks borrow the admission guard: never hold it while
            # waiting for status. The separate fence rejects new submissions.
            count = self.in_flight_operation_count(timeout=max(0.0, deadline - time.monotonic()))
            if count != 0 or time.monotonic() >= deadline:
                return False
            request_runtime_stop(self.stop, reason)
            return True
        finally:
            self._idle_fenced = False

    def prepare_registry(self) -> OperationRegistry:
        """Bind the public operation contracts before transport readiness.

        The contracts come from the shipped manifest; an operation's group is
        composed and checked against it on first use. This is profile
        independent and never opens a profile or credential.
        Repeated preparation retains the one graph used by every host in this
        runtime process.
        """
        with self._guard:
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            registry = self._registry
            if registry is None:
                registry = build_manifest_operation_registry()
                if not self._admitting():
                    raise RefusalError(RefusalCode.DRAINING)
                self._registry = registry
            if not self._admitting():
                raise RefusalError(RefusalCode.DRAINING)
            return registry

    def prune_credentials(self) -> CredentialPruneReport | CredentialPruneSkipped:
        """Remove this root's OS credential-store entries that no receipt, journal or automation tree names.

        Only sessions this root recorded minting are candidates, and the ones
        its receipts and pending journals name stay. A hosted profile holds no
        other: its worker reseals its receipt under the same session and never
        mints outside the custody root lock this pass holds. It never raises;
        see :func:`prune_owned_credentials`.
        """
        return prune_owned_credentials(self.root)

    def settle_earlier_boot_operations(self) -> None:
        """Settle the operations an earlier boot of this root left holding their subjects, without raising.

        The transport calls it once it owns the endpoint and before it accepts
        a connection, so no worker of this boot exists yet; see
        :func:`settle_earlier_boot_operations`.
        """
        settle_earlier_boot_operations(self.root)

    def poll(self) -> None:
        """Run a lifecycle pass when one is called for or due, never racing custody containment or shutdown."""
        # Cleared first, so a change during this pass calls for another.
        self._lifecycle.clear()
        self._doors.sweep()
        self.observe_door_switch()
        called = self._session_change.is_set()
        if called:
            # A change reported after this still falls before the pass, which observes it.
            self._session_change.clear()
        due = self._lifecycle_due()
        if not called and (due is None or time.monotonic() < due):
            # Woken only to decide the wait again: no pass is due yet.
            return
        with self._guard:
            self._lifecycle_owed = None
        if not self._drain_guard.acquire_poll():
            self._owe_lifecycle_pass()
            return
        try:
            self._poll_profiles()
        finally:
            self._drain_guard.release()

    @property
    def lifecycle_wake(self) -> NativeWake:
        """Return the flag set when the wait for the next lifecycle pass must be decided again."""
        return self._lifecycle

    def lifecycle_changed(self) -> None:
        """Have a pass look, one interval from now, at what a request or a disconnect changed.

        A burst of requests costs one pass, as when passes ran on an interval.
        """
        self._owe_lifecycle_pass()
        self._lifecycle.set()

    def os_session_changed(self) -> None:
        """Call for a pass now: the OS reported a logon, logoff, connect or disconnect.

        This runs in the window procedure Windows calls, so it takes no lock
        another thread may hold through long work.
        """
        # Only this callback writes the count, so it needs no lock; a check comparing it re-observes.
        self._login_changes += 1
        self._session_change.set()
        self._lifecycle.set()

    def session_changes_pushed(self, pushed: bool) -> None:
        """Say whether OS session changes reach ``os_session_changed``; without them logins are observed."""
        self._session_changes_pushed = pushed

    def lifecycle_due_in(self) -> float | None:
        """Return the seconds until a pass is due with nothing happening, or ``None`` when only a call brings one."""
        due = self._lifecycle_due()
        if due is None:
            return None
        return max(0.0, max(due, self._last_poll + _LIFECYCLE_INTERVAL_SECONDS) - time.monotonic())

    def _lifecycle_due(self) -> float | None:
        with self._guard:
            owed = self._lifecycle_owed
            host_dues = tuple(self._host_dues.values())
        instants = [owed, self._enrollments.next_lapse(), *host_dues]
        if not self._session_changes_pushed or self._unreported_logins:
            # Nothing reports these logins' changes, so observing them on an interval is their only source.
            instants.append(self._last_poll + _LIFECYCLE_INTERVAL_SECONDS)
        return min((instant for instant in instants if instant is not None), default=None)

    def _owe_lifecycle_pass(self, at: float | None = None) -> None:
        """Owe a pass that could not finish now, by ``at`` or one interval from now, without waking the loop."""
        due = time.monotonic() + _LIFECYCLE_INTERVAL_SECONDS if at is None else at
        with self._guard:
            self._lifecycle_owed = due if self._lifecycle_owed is None else min(self._lifecycle_owed, due)

    def _poll_profile(self, host: RuntimeProfileHost) -> float | None:
        retired = host.retire_replaced_binding(deadline=time.monotonic() + 15)
        if retired is None:
            # Another owner holds its fence; look again shortly.
            self._owe_lifecycle_pass()
            return None
        if retired:
            self._remove_retired_host(host)
            return None
        host.approvals.expire()
        self._retired(host.observe_human_logout())
        self._retired(host.authority.revalidate_sessions())
        if host.owner.lost:
            host.close()
            self._remove_retired_host(host)
            return None
        unheld = host.retire_unheld_worker(deadline=time.monotonic() + 15)
        if unheld is None:
            # An operation still settling, or an unknown activity, keeps the worker; look again later, not every pass.
            self._owe_lifecycle_pass(time.monotonic() + _UNHELD_WORKER_RECHECK_SECONDS)
        elif unheld:
            with self._guard:
                self._prepared_profiles.discard(host.store.binding.profile_id)
            # Watchers read again, so a window still showing this profile prepares a fresh, key-free worker.
            self._sign_in_changed()
        try:
            host.settle_lost_owners(deadline=time.monotonic() + 2)
        except ExceptionGroup as failure:
            # The lost incarnation stays owned; a later pass, or the host's close, settles it.
            diagnostic_event(
                _LOGGER,
                "lost_worker_settlement_pending",
                fields={"failures": len(failure.exceptions)},
                level=logging.WARNING,
            )
            self._owe_lifecycle_pass()
        due = host.lifecycle_due()
        return due

    def _poll_profiles(self) -> None:
        """Fence idle leases on expiry, native logout/lock or unavailable custody."""
        instant = time.monotonic()
        if instant - self._last_poll < _LIFECYCLE_INTERVAL_SECONDS:
            self._owe_lifecycle_pass(self._last_poll + _LIFECYCLE_INTERVAL_SECONDS)
            return
        self._last_poll = instant
        self._login_contexts()
        if not self._admitting():
            return
        self._enrollments.poll()
        with self._guard:
            if not self._admitting():
                return
            hosts = tuple(host for identity, host in self._profiles.items() if identity not in self._custody_mutations)
            mutating = bool(self._custody_mutations)
        if mutating:
            # A profile under a custody mutation is looked at again once that settles.
            self._owe_lifecycle_pass()
        dues: dict[UUID, float] = {}
        for host in hosts:
            due = self._poll_profile(host)
            if due is not None:
                dues[host.store.binding.profile_id] = due
        with self._guard:
            self._host_dues = dues
        # Any other way a session stopped being held still ends its view on this pass.
        self._views.unbind_unheld()

    def _sessions_suspended(self, profile_id: UUID, leases: tuple[AccessSession, ...]) -> None:
        """A lost worker suspended these leases: end its views and offers, and have each holder read its status.

        The holders hear a sign-in cue: their status names the suspended
        session and the time left to present a fresh proof on the same
        connection. The replacement worker starts now, holding no key, so a
        rebind finds it ready.
        """
        self._views.unbind_profile(profile_id)
        self._enrollments.retire_profile(profile_id)
        self._cue_lease_holders(leases)
        with self._guard:
            host = self._profiles.get(profile_id)
        if host is None or not self._admitting():
            return

        def prepare() -> None:
            try:
                host.owner.prepare()
            except (RefusalError, AutomationCustodyError, ProfileAccessRefusedError, OSError) as error:
                diagnostic_event(
                    _LOGGER,
                    "replacement profile worker not started",
                    level=logging.DEBUG,
                    fields=_worker_start_failure_fields(error),
                )

        Thread(target=prepare, name="profile-worker-replace", daemon=True).start()

    def _cue_lease_holders(self, leases: tuple[AccessSession, ...]) -> None:
        """Ask every connection holding one of these leases to read its status again."""
        for connection_id in {lease.connection_id for lease in leases}:
            self._events.publish_cue(SignInChanged(runtime_boot_id=self.boot, connection_id=connection_id))
        self._sign_in_changed()
        self.lifecycle_changed()

    def _remove_retired_host(self, host: RuntimeProfileHost) -> None:
        """Forget only the contained incarnation; old connections gain no new lease."""
        profile_id = host.store.binding.profile_id
        self._views.unbind_profile(profile_id)
        self._enrollments.retire_profile(profile_id, host=host)
        with self._guard:
            self._prepared_profiles.discard(profile_id)
            if self._profiles.get(profile_id) is host:
                self._profiles.pop(profile_id)
                for connection in self._connections.values():
                    if connection.profile_id == profile_id:
                        connection.session_id = None
        self._sign_in_changed()
