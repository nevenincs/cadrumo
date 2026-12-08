"""Refuse on an automation's frontend the requests that are the person's own act.

An automation works only inside the one profile the person signed in to, or one the
person issued a key for, and never authenticates, administers sessions or
access, or handles a secret. The external client harness offers no tool that sends any of
these requests, which is the decisive control. The frontend a request names is
a client's claim, so this refusal is defence in depth, keyed on the act: each
request listed in :mod:`cadrumo.application.operations.person_acts` is refused
here when it arrives on any frontend that is not the person's, with one typed
code that tells the automation to have the person act in Cadrumo.

A registered operation is decided otherwise: by its row of the policy table in
:mod:`cadrumo.application.operations.person_acts`, on the session's kind as the
session authority holds it and on the class the runtime proved for the
connection when it admitted it, never on a frontend the client names.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from cadrumo.application.operations.person_acts import (
    OperationPolicyRow,
    is_persons_frontend,
    operation_policy_admits,
    operation_policy_row,
)
from cadrumo.application.user_profile.access_contracts import SessionKind
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.contracts import ByteChannel
from cadrumo_client.contracts.profile_access import AccessRefusal
from cadrumo_client.contracts.transport import ConnectionContext
from cadrumo_client.transport.frame_io import write_document

if TYPE_CHECKING:
    from uuid import UUID

    from cadrumo.application.operations.registry import OperationPublicDefinitionContractV1

    from .profile_connection import ProfileConnection
    from .profile_connections import RuntimeProfileConnections
    from .profile_host import RuntimeProfileHost

_WRITE_SECONDS = 5


class ProfileConnectionPersonActMixin:
    """Refuse the person's acts on an automation's frontend, wherever the runtime's door receives one."""

    def _require_persons_frontend(self: RuntimeProfileConnections, frontend: OperationFrontendProjection) -> None:
        """Refuse a person's act from an automation's frontend with the person-action code."""
        if not is_persons_frontend(frontend):
            raise ProfileAccessRefusedError(AccessDenialCode.PERSON_ACT_REQUIRED)

    def _require_operation_policy(
        self: RuntimeProfileConnections,
        contract: OperationPublicDefinitionContractV1,
        connection: ProfileConnection,
        host: RuntimeProfileHost,
        session_id: UUID,
    ) -> None:
        """Refuse a registered operation its policy row does not open to this session and connection.

        The session counts as ``HUMAN`` only when the session authority proves
        it from its live leases; the caller holds the profile's fence.
        """
        row = operation_policy_row(contract)
        if row is OperationPolicyRow.OPEN:
            return
        try:
            host.authority.human_administration_facts(
                connection_id=connection.context.connection_id, session_id=session_id
            )
            kind: SessionKind | None = SessionKind.HUMAN
        except ProfileAccessRefusedError:
            kind = None
        if not operation_policy_admits(row, kind=kind, peer=connection.peer_class):
            raise ProfileAccessRefusedError(AccessDenialCode.PERSON_ACT_REQUIRED)

    def _connection_frontend(
        self: RuntimeProfileConnections, context: ConnectionContext
    ) -> OperationFrontendProjection | None:
        """Return the frontend this connection logged in with, or ``None`` before it has."""
        with self._guard:
            connection = self._connections.get(context.connection_id)
        return None if connection is None else connection.frontend

    def _refused_as_persons_act(
        self: RuntimeProfileConnections,
        context: ConnectionContext,
        channel: ByteChannel,
        *,
        request_id: UUID,
        frontend: OperationFrontendProjection | None,
    ) -> bool:
        """Answer a person's act from an automation's frontend with the typed refusal, and say whether it was refused.

        ``frontend`` is the one the request names, or else the one its
        connection logged in with; a request whose connection has not logged
        in names none and is left to its own door.
        """
        try:
            if frontend is not None:
                self._require_persons_frontend(frontend)
            if self._nonhuman_peer(context, channel):
                # Whatever frontend it names, a process of the automation's tree never takes a person's act.
                raise ProfileAccessRefusedError(AccessDenialCode.PERSON_ACT_REQUIRED)
        except ProfileAccessRefusedError as refused:
            write_document(
                channel,
                AccessRefusal(
                    request_id=request_id,
                    runtime_boot_id=self.boot,
                    connection_id=context.connection_id,
                    code=refused.reason,
                ),
                deadline=time.monotonic() + _WRITE_SECONDS,
            )
            return True
        return False
