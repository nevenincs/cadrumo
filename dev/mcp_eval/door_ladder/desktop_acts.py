"""The desktop person's acts the stand-in performs: sign-in as the desktop, the switch, a key's add and removal.

Each act runs as the desktop does: on its own connection that attached as the
desktop application, a person signs in to one synthetic profile, and the act
is a registered operation submitted, started and observed to settlement by the
client's registered-operation runner. A key's string reaches the person only on
the one-shot secret frame that follows the add act's settled result; the
runner reads results by page, which carries no secret, so that one read is the
desktop's own: the whole result on one exchange, then its secret frame.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Final
from uuid import uuid4

from cadrumo.application.operations.frontend_requests import OperationResultProjectionRequestV1
from cadrumo.application.operations.schema_identity import OperationSchemaIdentityV1
from cadrumo.application.user_profile.api_key_administration import (
    API_KEY_ADD_DEFINITION_ID,
    API_KEY_LIST_DEFINITION_ID,
    API_KEY_REMOVE_DEFINITION_ID,
    ApiKeyAddProjection,
    ApiKeyAddRequest,
    ApiKeyListProjection,
    ApiKeyProfileRequest,
    ApiKeyRemoveProjection,
    ApiKeyRequest,
)
from cadrumo.application.user_profile.door_switch_administration import (
    DOOR_SWITCH_READ_DEFINITION_ID,
    DOOR_SWITCH_SET_DEFINITION_ID,
    DoorSwitchProjection,
    DoorSwitchReadRequest,
    DoorSwitchSetRequest,
)
from cadrumo.core.operations import OperationFrontendProjection, profile_operation_subject
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_admission import (
    encode_registered_payload,
    registered_submission,
    require_registered_definition_contract,
    start_registered_operation,
)
from cadrumo_client.commands.registered_operation_completion import require_registered_settlement
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationProgress
from cadrumo_client.commands.registered_operation_deadlines import (
    RegisteredOperationDeadline,
    operation_settlement_deadline,
)
from cadrumo_client.commands.registered_operation_exchange import RegisteredOperationExchange
from cadrumo_client.commands.registered_operation_observations import wait_registered_settlement
from cadrumo_client.commands.registered_operation_projections import registered_result_projection
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.operation_access import OperationProjected, OperationResult, OperationSubmitted
from cadrumo_client.contracts.service_access import ApplicationAttach, ApplicationAttached, DoorBind
from cadrumo_client.transport.frame_io import read_secret
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.frontend_client import FrontendClient
from dev.runtime_lifecycle.caller_owned_root import AcceptanceError
from dev.runtime_lifecycle.proof_support import Profile

_FRAME_SECONDS: Final = 10.0
_SIGN_IN_SECONDS: Final = 120.0
_ACT_SECONDS: Final = 60.0
_SCHEMA_VERSION: Final = 1


def attach(connection: VerifiedConnection) -> None:
    """Make ``connection`` the desktop application's attach, which grants the desktop class and no session."""
    request = ApplicationAttach(request_id=uuid4())
    with connection.held_exchange(request, request.request_id, deadline=time.monotonic() + _FRAME_SECONDS) as held:
        reply = held.reply().root
    if not isinstance(reply, ApplicationAttached):
        raise AcceptanceError(f"the runtime answered the application attach with {type(reply).__name__}")


@dataclass(slots=True)
class DesktopPerson:
    """One person signed in to one profile on a connection of their own that attached as the desktop."""

    connection: VerifiedConnection
    client: FrontendClient

    @classmethod
    def sign_in(cls, root_connection: VerifiedConnection, profile: Profile) -> DesktopPerson:
        """Attach ``root_connection`` as the desktop and sign the person in to ``profile`` by password on it."""
        if profile.profile_id is None:
            raise AcceptanceError("the synthetic profile has no identity")
        try:
            attach(root_connection)
            client = FrontendClient(
                root_connection, profile_id=profile.profile_id, frontend=OperationFrontendProjection.DESKTOP
            )
            client.login_password(bytearray(profile.password.encode()), timeout=_SIGN_IN_SECONDS)
        except BaseException:
            root_connection.close()
            raise
        return cls(root_connection, client)

    def close(self) -> None:
        """End the person's connection, and with it their session."""
        self.connection.close()

    def _subject(self) -> str:
        return profile_operation_subject(str(self.client.profile_id))

    def read_switch(self) -> DoorSwitchProjection:
        """Read the switch as the person sees it."""
        return run_registered_operation(
            self.client,
            DoorSwitchReadRequest(profile_id=self.client.profile_id),
            definition_id=DOOR_SWITCH_READ_DEFINITION_ID,
            subject_ref=self._subject(),
            result_type=DoorSwitchProjection,
            request_version=_SCHEMA_VERSION,
            result_version=_SCHEMA_VERSION,
            timeout=_ACT_SECONDS,
        ).projection

    def set_switch(self, *, on: bool, port: int, bind: DoorBind = DoorBind.THIS_COMPUTER_ONLY) -> DoorSwitchProjection:
        """Turn the switch on or off with ``bind`` and ``port``, against the revision the person just read."""
        seen = self.read_switch()
        return run_registered_operation(
            self.client,
            DoorSwitchSetRequest(
                profile_id=self.client.profile_id, on=on, bind=bind, port=port, expected_revision=seen.revision
            ),
            definition_id=DOOR_SWITCH_SET_DEFINITION_ID,
            subject_ref=self._subject(),
            result_type=DoorSwitchProjection,
            request_version=_SCHEMA_VERSION,
            result_version=_SCHEMA_VERSION,
            timeout=_ACT_SECONDS,
        ).projection

    def remove_key(self, label: str) -> None:
        """Remove the person's key labelled ``label`` by the real list and remove acts."""
        listed = run_registered_operation(
            self.client,
            ApiKeyProfileRequest(profile_id=self.client.profile_id),
            definition_id=API_KEY_LIST_DEFINITION_ID,
            subject_ref=self._subject(),
            result_type=ApiKeyListProjection,
            request_version=_SCHEMA_VERSION,
            result_version=_SCHEMA_VERSION,
            timeout=_ACT_SECONDS,
        ).projection
        matches = [item.key_id for item in listed.keys if item.label == label]
        if len(matches) != 1:
            raise AcceptanceError(f"the key list holds {len(matches)} keys labelled {label!r}")
        removed = run_registered_operation(
            self.client,
            ApiKeyRequest(profile_id=self.client.profile_id, key_id=matches[0]),
            definition_id=API_KEY_REMOVE_DEFINITION_ID,
            subject_ref=self._subject(),
            result_type=ApiKeyRemoveProjection,
            request_version=_SCHEMA_VERSION,
            result_version=_SCHEMA_VERSION,
            timeout=_ACT_SECONDS,
        ).projection
        if not removed.removed:
            raise AcceptanceError("the key remove act removed nothing")

    def add_key(self, label: str) -> bytearray:
        """Add a key by the real add act and return its string from the act's one-shot secret reply."""
        client, definition_id, subject_ref = self.client, API_KEY_ADD_DEFINITION_ID, self._subject()
        budget = RegisteredOperationDeadline(operation_settlement_deadline(_ACT_SECONDS, None), _ACT_SECONDS, None)
        contract = client.contract(definition_id, deadline=budget.call_deadline())
        expected_request = OperationSchemaIdentityV1.from_model(
            schema_id=definition_id + ".request", schema_version=_SCHEMA_VERSION, model_type=ApiKeyAddRequest
        )
        expected_result = OperationSchemaIdentityV1.from_model(
            schema_id=definition_id + ".result", schema_version=_SCHEMA_VERSION, model_type=ApiKeyAddProjection
        )
        require_registered_definition_contract(
            contract, definition_id, expected_request, expected_result, None, financial_input=False
        )
        progress = RegisteredOperationProgress()
        exchange = RegisteredOperationExchange(
            client,
            client.profile_id,
            client.session_id,
            client.frontend,
            budget.deadline,
            budget.call_deadline,
            progress,
        )
        submitted = exchange(
            registered_submission(
                profile_id=client.profile_id,
                session_id=client.session_id,
                definition_id=definition_id,
                subject_ref=subject_ref,
                payload_json=encode_registered_payload(ApiKeyAddRequest(profile_id=client.profile_id, label=label)),
                financial_input=False,
            )
        )
        if not isinstance(submitted, OperationSubmitted):
            raise AcceptanceError(f"the key add act was answered with {type(submitted).__name__}")
        operation_id = submitted.receipt.operation_id
        start_registered_operation(operation_id, client.profile_id, client.session_id, exchange)
        state, _ = wait_registered_settlement(
            client,
            operation_id,
            client.profile_id,
            client.session_id,
            definition_id,
            subject_ref,
            contract,
            budget.deadline,
            None,
            progress,
            None,
            exchange,
        )
        require_registered_settlement(
            client, operation_id, state, progress, contract, False, budget.settled_read_deadline
        )
        request = OperationResult(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            result=OperationResultProjectionRequestV1(
                operation_id=operation_id,
                terminal_revision=state.revision,
                definition_contract_digest=contract.definition_contract_digest,
                result_schema=expected_result,
            ),
        )
        deadline = budget.settled_read_deadline()
        with self.connection.held_exchange(request, request.request_id, deadline=deadline) as held:
            reply = held.reply().root
            if not isinstance(reply, OperationProjected) or reply.secret_byte_count is None:
                raise AcceptanceError(f"the key add result carried no secret reply ({type(reply).__name__})")
            with read_secret(held.channel, deadline=deadline) as lent:
                document = bytearray(lent)
        registered_result_projection(reply.document, result_type=ApiKeyAddProjection, contract=contract)
        try:
            return _key_of(document)
        finally:
            document[:] = bytes(len(document))


def _key_of(document: bytearray) -> bytearray:
    """Return the key string of a secret reply document; nothing of it is logged or raised."""
    try:
        parsed = json.loads(bytes(document))
    except ValueError:
        raise RefusalError(RefusalCode.INVALID_FRAME) from None
    key = parsed.get("key") if isinstance(parsed, dict) and parsed.get("kind") == "api_key" else None
    if not isinstance(key, str):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return bytearray(key.encode("ascii"))
