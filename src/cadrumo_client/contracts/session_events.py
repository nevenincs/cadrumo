"""Nonsecret retirement frames on the connection that owned the retired lease."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, RootModel, model_validator

from cadrumo.application.user_profile.session_retirement import SessionRetirementKind
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG

from .access_refusals import AccessDenialCode
from .model_runs import ModelRunRequested
from .service_access import DoorSwitch
from .sign_out_signal import SignOutSignal


class SessionEvent(BaseModel):
    """A committed retirement notice; absence or delivery never grants authority."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["session_event"] = "session_event"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    session_id: UUID
    event: SessionRetirementKind
    reason: AccessDenialCode
    generation_lineage: UUID | None = None
    generation: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _generation_pair(self) -> "SessionEvent":
        if (self.generation_lineage is None) != (self.generation is None):
            raise ValueError("generation requires both lineage and counter")
        return self


class LifecycleNotice(BaseModel):
    """Nonsecret presentation information, never session or management authority."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["lifecycle_notice"] = "lifecycle_notice"
    runtime_boot_id: UUID
    connection_id: UUID
    notice_id: UUID
    event: Literal["upgrade_pending"] = "upgrade_pending"


class ProfileLanguageChanged(BaseModel):
    """Exact-session presentation invalidation; carries no private facts or authority."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["profile_language_changed"] = "profile_language_changed"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    session_id: UUID


class ProfileRecordsChanged(BaseModel):
    """Exact-session invalidation after a record effect; carries no values or authority."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["profile_records_changed"] = "profile_records_changed"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    session_id: UUID


class SignInChanged(BaseModel):
    """A watched sign-in may have changed; the watcher re-reads its status, which grants nothing."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["sign_in_changed"] = "sign_in_changed"
    runtime_boot_id: UUID
    connection_id: UUID


class ProfileLoginChanged(BaseModel):
    """This connection's exact login attempt settled; claim its authoritative outcome."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["profile_login_changed"] = "profile_login_changed"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    login_request_id: UUID


class ServiceLeaseChanged(BaseModel):
    """The service connection's lease was issued or withdrawn; the service claims again to learn which."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["service_lease_changed"] = "service_lease_changed"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID


class ServiceAdmissionChanged(BaseModel):
    """This exact person's pending service admission changed; read its status."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["service_admission_changed"] = "service_admission_changed"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    session_id: UUID


class AttendanceChanged(BaseModel):
    """Pending attendance asks changed for the person holding this exact session; re-read the inventory."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["attendance_changed"] = "attendance_changed"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    session_id: UUID


class AttendanceAnswered(BaseModel):
    """This connection's own attendance ask was decided or withdrawn; read its status again, which grants nothing."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["attendance_answered"] = "attendance_answered"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID


class OperationChanged(BaseModel):
    """An operation this exact session observes may have advanced; observe it again, which grants nothing."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["operation_changed"] = "operation_changed"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    session_id: UUID


class DoorSwitchChanged(BaseModel):
    """The switch record as it stands now, pushed to the door's control connection; it grants nothing."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["door_switch_changed"] = "door_switch_changed"
    runtime_boot_id: UUID
    connection_id: UUID
    switch: DoorSwitch


class SignOutSignalled(BaseModel):
    """A sign-out by time approaches, or is withdrawn, for the person this service connection is attended by.

    The person's own window hears a sign-in cue instead and reads the same
    signal in its status. Receiving it grants nothing and answering it is optional.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["sign_out_signalled"] = "sign_out_signalled"
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    signal: SignOutSignal


type ConnectionEvent = (
    SessionEvent
    | LifecycleNotice
    | ProfileLanguageChanged
    | ProfileRecordsChanged
    | SignInChanged
    | ProfileLoginChanged
    | ServiceLeaseChanged
    | ServiceAdmissionChanged
    | AttendanceChanged
    | AttendanceAnswered
    | OperationChanged
    | ModelRunRequested
    | DoorSwitchChanged
    | SignOutSignalled
)

CONNECTION_EVENT_TYPES = (
    SessionEvent,
    LifecycleNotice,
    ProfileLanguageChanged,
    ProfileRecordsChanged,
    SignInChanged,
    ProfileLoginChanged,
    ServiceLeaseChanged,
    ServiceAdmissionChanged,
    AttendanceChanged,
    AttendanceAnswered,
    OperationChanged,
    ModelRunRequested,
    DoorSwitchChanged,
    SignOutSignalled,
)
"""Every frame the runtime may push between replies, for exhaustive transport checks."""


class EventFrame(RootModel[Annotated[ConnectionEvent, Field(discriminator="kind")]]):
    """Closed event variants on the existing verified connection stream."""
