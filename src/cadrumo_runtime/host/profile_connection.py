"""Host-owned state for one runtime profile connection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, override
from uuid import UUID

from cadrumo.application.operations.registry import OperationPublicContractSetV1
from cadrumo.application.user_profile.proof_cancellation import ProfileProofCancellation
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo_client.contracts.access_vocabulary import AccessScope
from cadrumo_client.contracts.login import LoginEvidence
from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_client.contracts.transport import ConnectionContext

DOOR_KEY_METHOD = "door_key"
"""The method of a door connection whose session a presented key admitted."""


@dataclass
class ProfileConnection:
    """Host-owned connection state, excluded from all wire and persisted documents."""

    context: ConnectionContext
    login: LoginEvidence
    client_id: UUID
    profile_id: UUID
    frontend: OperationFrontendProjection
    session_id: UUID | None = None
    method: str = "password"
    human_secret: bytearray | None = field(default=None, repr=False)
    persist_human_receipt: bool = False
    recovery_generation: int | None = None
    bootstrap_digest: str | None = None
    requested_scope: AccessScope | None = None
    owner_scope: tuple[OperationPublicContractSetV1, UUID, AccessScope] | None = field(
        default=None, repr=False, compare=False
    )
    key_ceiling: tuple[OperationPublicContractSetV1, AccessScope, AccessScope] | None = field(
        default=None, repr=False, compare=False
    )
    """A key session's resolved ceiling, with the contract set and the stored key scope it was resolved from."""
    disconnecting: bool = False
    human_admission_deadline: float | None = None
    human_proof_attempt_id: UUID | None = None
    human_proof_cancellation: ProfileProofCancellation | None = field(default=None, repr=False)
    attended_session_id: UUID | None = None
    """The session this connection has reported the person's own input under, if any.

    Only a connection whose input report the session authority accepted is
    attended; a script that resumes a sign-in without one never is.
    """
    peer_class: PeerClass = field(kw_only=True)
    """The class the runtime proved for this connection when it admitted it, from that evidence alone.

    It is set once, when the connection is made: no frontend the client names
    and no later request changes it.
    """

    @override
    def __setattr__(self, name: str, value: Any) -> None:
        """Refuse a second write of the verified peer class; every other field is set as usual."""
        if name == "peer_class" and "peer_class" in self.__dict__:
            raise AttributeError("a connection's verified peer class is set once, at admission")
        super().__setattr__(name, value)
