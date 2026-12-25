"""Host-owned lifecycle ports after the native transport handshake."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from cadrumo_client.contracts.access_management import (
    AutomationDeny,
    ProfileRecoveryPrepare,
    ProfileResume,
    SessionInventory,
)
from cadrumo_client.contracts.attendance import (
    AttendanceAsk,
    AttendanceDecide,
    AttendanceDecided,
    AttendanceInventory,
    AttendancePending,
)
from cadrumo_client.contracts.bootstrap import PasswordReset, PasswordResetPrepare
from cadrumo_client.contracts.bootstrap_delete import ProfileDelete, ProfileDeletePrepare
from cadrumo_client.contracts.contracts import ByteChannel, ChannelWake
from cadrumo_client.contracts.enrollment_access import EnrollmentRequest
from cadrumo_client.contracts.extension_records import ExtensionRecordRequest
from cadrumo_client.contracts.installation_requests import InstallationActRequest
from cadrumo_client.contracts.model_runs import ModelRunCompleteRequest, ModelRunFetchRequest
from cadrumo_client.contracts.operation_access import OperationRequest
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
    ProfileListingReply,
    ProfileListingRequest,
)
from cadrumo_client.contracts.service_access import (
    ApplicationAttach,
    ApplicationAttached,
    DoorConnect,
    DoorRegistration,
    DoorSwitchOff,
    DoorSwitchState,
    DoorTicketRequest,
    KeyVerification,
    ServiceAdmission,
    ServiceAdmissionStatusQuery,
    ServiceConnect,
)
from cadrumo_client.contracts.session_events import ConnectionEvent
from cadrumo_client.contracts.sign_in import HumanSignedOut, SignInStatusReply, SignInStatusRequest
from cadrumo_client.contracts.transport import ConnectionContext
from cadrumo_client.contracts.view_stream import ViewAttachRequest, ViewConnect
from cadrumo_client.transport.native_wake import NativeWake

from .profile_worker import ProfileWorkerDrained


@dataclass(frozen=True)
class ProfileDrainResult:
    """Host-only proof of receipts and containment, never a public wire reply."""

    receipts: tuple[ProfileWorkerDrained, ...]
    missing_receipts: tuple[UUID, ...]
    uncontained: tuple[UUID, ...]
    unsettled: tuple[UUID, ...]
    parent_settled_profiles: tuple[UUID, ...] = ()

    @property
    def lacks_settlement_evidence(self) -> bool:
        """Keep missing worker receipts distinct from confirmed parent settlement."""
        return bool(set(self.missing_receipts) - set(self.parent_settled_profiles))


class ProfileHandler(Protocol):
    """Host-owned profile admission and lifetime hooks after the native handshake."""

    def connect_events(
        self, context: ConnectionContext, channel: ByteChannel | None = None, *, queued: NativeWake | None = None
    ) -> None:
        """Register an already verified stream for bounded retirement notices.

        ``queued`` is set whenever an event waits for the stream's writer, which
        blocks on it together with the channel between requests.
        """
        ...

    def take_events(self, context: ConnectionContext) -> tuple[ConnectionEvent, ...]:
        """Take one bounded batch, or refuse an overflowed connection."""
        ...

    def event_flushed(self, context: ConnectionContext, event: ConnectionEvent) -> None:
        """Record successful writing by this connection's sole writer, not user acknowledgement."""
        ...

    def handle(
        self,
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
        """Admit or observe only the exact current connection."""
        ...

    def disconnect(self, context: ConnectionContext) -> None:
        """Fence this connection without terminating other independently admitted work."""
        ...

    def operation(self, context: ConnectionContext, channel: ByteChannel, request: OperationRequest) -> None:
        """Resolve and write a canonical projection while holding current output authority."""
        ...

    def view_attach(self, context: ConnectionContext, channel: ByteChannel, request: ViewAttachRequest) -> None:
        """Write a single-use attach token for the session's running view, or a refusal."""
        ...

    def view_connect(self, context: ConnectionContext, channel: ByteChannel, request: ViewConnect) -> None:
        """Admit a connection's first request as a view connection and relay until it unbinds."""
        ...

    def enrollment(self, context: ConnectionContext, channel: ByteChannel, request: EnrollmentRequest) -> None:
        """Complete one exact pre-unlock exchange on the verified native channel."""
        ...

    def manage_access(
        self,
        context: ConnectionContext,
        channel: ByteChannel,
        request: AutomationDeny | ProfileRecoveryPrepare | ProfileResume | SessionInventory,
    ) -> None:
        """Complete one exact access-management exchange on the verified channel."""
        ...

    def bootstrap_delete(
        self, context: ConnectionContext, channel: ByteChannel, request: ProfileDeletePrepare | ProfileDelete
    ) -> None:
        """Host a confirmed existing deletion journal without profile admission."""
        ...

    def bootstrap(
        self, context: ConnectionContext, channel: ByteChannel, request: PasswordResetPrepare | PasswordReset
    ) -> None:
        """Run an exact bootstrap custody transaction with separate proof."""
        ...

    def installation(self, context: ConnectionContext, channel: ByteChannel, request: InstallationActRequest) -> None:
        """Serve one sessionless installation act on the verified native channel."""
        ...

    def service(
        self,
        context: ConnectionContext,
        channel: ByteChannel,
        request: ServiceConnect | ServiceAdmission | ServiceAdmissionStatusQuery,
    ) -> None:
        """Register or human-admit an exact installed service peer."""
        ...

    def application_attach(
        self, context: ConnectionContext, channel: ByteChannel, request: ApplicationAttach
    ) -> ApplicationAttached:
        """Verify the connection as the desktop application and hold its process while the connection is open."""
        ...

    def door(
        self,
        context: ConnectionContext,
        channel: ByteChannel,
        request: DoorRegistration | DoorConnect | DoorTicketRequest,
    ) -> None:
        """Serve the door's registration on an attach, its one-time admissions, and its tickets."""
        ...

    def door_switch_off(
        self, context: ConnectionContext, channel: ByteChannel, request: DoorSwitchOff
    ) -> DoorSwitchState:
        """Turn the door's switch off from the verified desktop application's attach."""
        ...

    def door_connection(self, connection_id: UUID) -> bool:
        """Whether the connection holds the door class."""
        ...

    def key_verification(self, context: ConnectionContext, channel: ByteChannel, request: KeyVerification) -> None:
        """Verify a key presented on a door connection and write the key-admitted session or the refusal."""
        ...

    def door_key_session(self, connection_id: UUID) -> bool:
        """Whether the door connection holds a key-admitted session whose operation frames it may carry."""
        ...

    def extension_record(
        self, context: ConnectionContext, channel: ByteChannel, request: ExtensionRecordRequest
    ) -> None:
        """Exchange admitted opaque extension records through protected frames."""
        ...

    def model_run_fetch(self, context: ConnectionContext, channel: ByteChannel, request: ModelRunFetchRequest) -> None:
        """Hand a waiting worker model run to the admitted service it was announced to."""
        ...

    def model_run_complete(
        self, context: ConnectionContext, channel: ByteChannel, request: ModelRunCompleteRequest
    ) -> None:
        """Take the admitted service's answer to a model run it fetched."""
        ...

    def poll(self) -> None:
        """Revalidate leases without requiring a frontend call."""
        ...

    def settle_earlier_boot_operations(self) -> None:
        """Release what an earlier boot left running, once the endpoint is owned and before any connection."""
        ...

    @property
    def lifecycle_wake(self) -> ChannelWake:
        """Return the flag set when the wait for the next lifecycle pass must be decided again."""
        ...

    def lifecycle_due_in(self) -> float | None:
        """Return the seconds until a pass is due with nothing happening, or ``None`` when only a call brings one."""
        ...

    def lifecycle_changed(self) -> None:
        """Have a pass look, soon but coalesced, at what a request or a disconnect changed."""
        ...

    def close(self) -> None:
        """Fence and settle owned profile custody before runtime ownership is released."""
        ...

    def drain(self, *, deadline: float) -> ProfileDrainResult:
        """Fence admissions and drain all workers under one monotonic deadline."""
        ...
