"""Installed service admission, the desktop's door and native process-group evidence contracts."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo.core.time.utc import UtcInstant

from .access_vocabulary import AccessScope
from .contracts import ByteChannel
from .extension_records import ExtensionRecordCapability
from .model_runs import MODEL_RUN_CAPABILITY
from .transport import ConnectionContext


class ServiceCapability(StrEnum):
    """Runtime-routed work an installed service descriptor may admit its service for."""

    MODEL_RUN = MODEL_RUN_CAPABILITY
    """The runtime may route a profile worker's model runs to the service."""


class InstalledParentImage(BaseModel):
    """Installed native parent image permitted to start a human frontend holder."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    launch_image: Annotated[str, Field(min_length=1, max_length=32768)]
    image_digest: ContentDigest


class ConsoleHelperAttribution(BaseModel):
    """The console helper's packaged image, named only so a service-tree record can say ``console``.

    It is attribution: no admission reads it, and both origins get the same check and ceiling.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    package_path: Annotated[str, Field(min_length=1, max_length=32768)]
    image_digest: ContentDigest


class InstalledServiceDescriptor(BaseModel):
    """Immutable installed launch identity and authority ceilings."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    service_id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")]
    launch_image: Annotated[str, Field(min_length=1, max_length=32768)]
    launch_module: Annotated[str, Field(min_length=1, max_length=256)]
    image_digest: ContentDigest
    descriptor_digest: ContentDigest
    record_capabilities: tuple[ExtensionRecordCapability, ...]
    operation_scope: AccessScope
    allow_descendants: bool = False
    allowed_parent_images: tuple[InstalledParentImage, ...] = ()
    # The arguments the image must be started with, first after the image itself: the role
    # of an image that runs several. Empty for an image that runs one service.
    launch_arguments: tuple[Annotated[str, Field(min_length=1, max_length=256)], ...] = ()
    # Runtime-routed work this installed service is admitted for, beyond its records.
    service_capabilities: tuple[ServiceCapability, ...] = ()
    # The console helper whose presence in a session's ancestry makes its origin ``console``;
    # read by no admission. Absent from a descriptor document that does not name one.
    console_helper: ConsoleHelperAttribution | None = None

    @field_validator("service_capabilities")
    @classmethod
    def _capabilities_are_distinct(cls, value: tuple[ServiceCapability, ...]) -> tuple[ServiceCapability, ...]:
        if len(set(value)) != len(value):
            raise ValueError("a service capability is declared once")
        return value

    def declares(self, capability: ServiceCapability) -> bool:
        """Whether this installed descriptor admits the service for ``capability``."""
        return capability in self.service_capabilities


@dataclass(frozen=True, slots=True)
class VerifiedServicePeer:
    """Transport-held kernel process incarnation matched to installed policy."""

    service_id: str
    descriptor_digest: str
    process_id: int
    process_incarnation: str
    image_path: str
    image_digest: str
    connection_id: UUID
    runtime_boot_id: UUID
    image_identity: str
    """The hashed image file's device, file id, size and modification time."""


class NativeServiceVerifier(Protocol):
    """Verify retained kernel peers against the installed service identity."""

    def verify_service(
        self, context: ConnectionContext, channel: ByteChannel, descriptor: InstalledServiceDescriptor
    ) -> VerifiedServicePeer | None:
        """Match a retained kernel peer to a trusted dedicated installed image."""
        ...

    def recheck_service(self, context: ConnectionContext, channel: ByteChannel, peer: VerifiedServicePeer) -> bool:
        """Prove the connection still carries the exact process incarnation and image ``peer`` admitted."""
        ...

    def installed_parent_image_matches(self, image_path: str, descriptor_path: str, image_digest: str) -> bool:
        """Verify an allowed parent image against its exact installed digest."""
        ...

    def verify_descendant(
        self, context: ConnectionContext, channel: ByteChannel, service_peer: VerifiedServicePeer, group_id: UUID
    ) -> bool:
        """Recheck kernel parent-chain ancestry and process-incarnation evidence."""
        ...


class ServiceLease(BaseModel):
    """Bind a service admission to its exact profile session and connection."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    lease_id: UUID
    session_id: UUID
    profile_id: UUID
    parent_session_id: UUID
    descriptor_digest: ContentDigest
    service_id: str
    runtime_boot_id: UUID
    connection_id: UUID


class ServiceConnect(BaseModel):
    """Request service admission for one exact profile and service identity."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["service_connect"] = "service_connect"
    request_id: UUID
    profile_id: UUID
    service_id: Annotated[str, Field(min_length=1, max_length=64)]


class ServiceAdmission(BaseModel):
    """Present the profile session that authorizes a connected service."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["service_admission"] = "service_admission"
    request_id: UUID
    profile_id: UUID
    session_id: UUID
    recipient_connection_id: UUID
    service_id: Annotated[str, Field(min_length=1, max_length=64)]


class ServiceAdmissionStatusQuery(BaseModel):
    """Observe or cancel one exact pending service admission, never repeat it."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["service_admission_status", "service_admission_cancel"]
    request_id: UUID
    profile_id: UUID
    session_id: UUID
    recipient_connection_id: UUID
    service_id: Annotated[str, Field(min_length=1, max_length=64)]
    admission_id: UUID


class ServiceAdmissionPending(BaseModel):
    """A bounded admission handle, with no lease or authority."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["service_admission_pending"] = "service_admission_pending"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    service_id: str
    admission_id: UUID
    cancelled: bool = False


class ServiceConnected(BaseModel):
    """Report a service connection and its optional profile lease."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["service_connected"] = "service_connected"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    service_id: str
    lease: ServiceLease | None = None


class PeerClass(StrEnum):
    """The class the runtime grants a verified connection, never one a client declares."""

    DOOR = "door"
    """The network door the running desktop started and registered: it may verify keys and nothing else."""
    DESKTOP_APPLICATION = "desktop_application"
    """The desktop application, proven at sign-in by its holder identity and parentage."""
    SERVICE = "service"
    """A process matching one of the installed service descriptors."""
    SERVICE_TREE = "service_tree"
    """A process the runtime found inside a hosted agent service tree."""
    LOCAL_CLIENT = "local_client"
    """A same-account process with no further verified identity, such as the command line or the TUI.

    A connection that only names a frontend is this class: no label raises it.
    """


class ApplicationAttach(BaseModel):
    """Attach the running desktop application to the runtime with no session and no sign-in."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["application_attach"] = "application_attach"
    request_id: UUID


class ApplicationAttached(BaseModel):
    """The runtime verified this connection as the desktop application; the attach grants no session."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["application_attached"] = "application_attached"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID


class DoorRegistration(BaseModel):
    """Register on the attach the door the desktop started; its one-time secret follows on a secret frame.

    ``process_born`` is the platform creation stamp of the door's process: the
    creation time on Windows, the start tick on Linux, the start time in
    microseconds on macOS. A new registration revokes the previous one.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["door_registration"] = "door_registration"
    request_id: UUID
    process_id: Annotated[int, Field(gt=0)]
    process_born: Annotated[int, Field(ge=0)]


class DoorRegistered(BaseModel):
    """The runtime holds this registration until the attach closes or another replaces it."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["door_registered"] = "door_registered"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    registration_id: UUID


type DoorCredential = Literal["registration", "ticket"]
"""What a door connection presents on its secret frame: the registration secret once, then a ticket each."""


class DoorConnect(BaseModel):
    """Ask for the door class on this connection; the presented credential follows on a secret frame."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["door_connect"] = "door_connect"
    request_id: UUID
    credential: DoorCredential


class DoorConnected(BaseModel):
    """The runtime granted the door class; the control connection is the one that presented the registration."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["door_connected"] = "door_connected"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    peer_class: Literal[PeerClass.DOOR] = PeerClass.DOOR
    control: bool


class DoorTicketRequest(BaseModel):
    """Ask on the door's open control connection for a ticket that admits exactly one new connection."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["door_ticket"] = "door_ticket"
    request_id: UUID


class DoorTicketIssued(BaseModel):
    """Announce one following runtime-to-door secret frame that carries the ticket."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["door_ticket_issued"] = "door_ticket_issued"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    ticket_id: UUID
    expires_at: UtcInstant


class KeyVerification(BaseModel):
    """Present a key on a door connection; its secret follows on a secret frame.

    With no ``session_id`` it asks for a key-admitted session. With one it
    presents the secret of a request on that live session, which the runtime
    compares before the request is admitted. The client names no profile: the
    runtime finds it from the key id.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["key_verification"] = "key_verification"
    request_id: UUID
    key_id: UUID
    session_id: UUID | None = None


class KeyVerified(BaseModel):
    """The presented secret matched and every gate of the key-admitted session holds.

    A key-admitted session has no lease: it lasts while the key is unexpired,
    the runtime boot lives and the door connection stays open.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["key_verified"] = "key_verified"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    session_id: UUID
    key_expires_at: UtcInstant | None
    """The key's own expiry; ``None`` for a key added with no expiry."""


class DoorBind(StrEnum):
    """Where the door listens beyond loopback, which it always listens on while the switch is on."""

    ALL_INTERFACES = "all_interfaces"
    ONE_ADDRESS = "one_address"
    THIS_COMPUTER_ONLY = "this_computer_only"


DOOR_PORT_MINIMUM = 1024
DOOR_PORT_MAXIMUM = 65535
DOOR_PORT_DEFAULT = 23745
"""The door's port until the person chooses another; the package declaration states the same value."""


class DoorSwitch(BaseModel):
    """The runtime-owned switch record of one storage root; it holds no private data and starts on."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    on: bool = True
    bind: DoorBind = DoorBind.ALL_INTERFACES
    address: Annotated[str, Field(min_length=2, max_length=64)] | None = None
    """The one address the door binds beyond loopback; only the ``one_address`` choice names one."""
    port: Annotated[int, Field(ge=DOOR_PORT_MINIMUM, le=DOOR_PORT_MAXIMUM)]
    revision: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _only_one_address_names_an_address(self) -> DoorSwitch:
        if (self.bind is DoorBind.ONE_ADDRESS) != (self.address is not None):
            raise ValueError("exactly the one-address choice names an address")
        if self.address is not None:
            try:
                parsed = ipaddress.ip_address(self.address)
            except ValueError:
                raise ValueError("the door's address is an IP address") from None
            if str(parsed) != self.address:
                raise ValueError("the door's address is written in its canonical form")
        return self


DOOR_SWITCH_DEFAULT = DoorSwitch(port=DOOR_PORT_DEFAULT, revision=0)
"""The switch of a root with no readable record, also after an upgrade: on, every interface, default port."""


class DoorSwitchOff(BaseModel):
    """Turn the door's switch off from the verified desktop application's attach, signed in or not."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["door_switch_off"] = "door_switch_off"
    request_id: UUID


class DoorSwitchState(BaseModel):
    """The switch record as it stands after the request it answers."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["door_switch_state"] = "door_switch_state"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    switch: DoorSwitch
