"""An authority exchange the runtime drops before answering refuses that one request, never the worker.

The runtime, the native transport, the session authority, the profile worker
and the stored sign-in are real. The runtime closes the worker's authority
connection for one submission without answering it, as it does when it cannot
serve an exchange in time, for example a frame that arrives past its bound on a
loaded machine. No permit was issued, so nothing is outstanding: the worker, its
session and the profile's other requests must carry on.
"""

from __future__ import annotations

import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from cadrumo.application.modelo.query_read_operation import MODELO_BINDINGS_LIST_OPERATION_DEFINITION_ID
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
    ProfileFieldMutationOperationRequest,
)
from cadrumo.application.user_profile.view_operation import ProfileViewFactItem, ProfileViewPageKind
from cadrumo.core.config import override_settings
from cadrumo.core.operations import OperationFrontendProjection, profile_operation_subject
from cadrumo.domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import exchange_deadline
from cadrumo_client.contracts.operation_access import (
    OperationContract,
    OperationContractReply,
    OperationSubmit,
    OperationSubmitted,
)
from cadrumo_client.contracts.profile_access import AccessRefusal, ProfileStatus
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_runtime.contracts.worker_authorization import (
    WorkerAuthorityRequest,
    WorkerAuthorizationOwner,
    WorkerAuthorizationRequest,
    WorkerAutomationInventoryRequest,
)

from ...adapters.worker_authorization import WorkerAuthorizationServer
from ...adapters.worker_transport import WorkerChannel
from .stored_sign_in_runtime import StoredSignInRuntime, stored_sign_in_runtime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real native Windows profile workers"),
    pytest.mark.usefixtures("authority_operation"),
]


@contextmanager
def _first_submission_dropped(monkeypatch: pytest.MonkeyPatch, definition_id: str) -> Generator[list[str]]:
    """Have the runtime close, unanswered, the authority connection of the first SUBMIT for ``definition_id``.

    The close happens where the runtime would issue the permit, so the
    runtime's own refusal handling then finds the connection gone and ends it,
    as it ends any exchange it could not serve. Every other exchange is real.
    """
    dropped: list[str] = []
    original = WorkerAuthorizationServer._permit_exchange

    def dropping(
        server: WorkerAuthorizationServer,
        channel: WorkerChannel,
        owner: WorkerAuthorizationOwner,
        request: WorkerAuthorityRequest | WorkerAutomationInventoryRequest,
        replied: list[bool],
    ) -> None:
        if (
            not dropped
            and isinstance(request, WorkerAuthorizationRequest)
            and request.request.action is AccessAction.SUBMIT
            and request.request.definition_id == definition_id
        ):
            dropped.append(request.operation_id)
            channel.close()
            raise RefusalError(RefusalCode.CONNECTION_CLOSED)
        original(server, channel, owner, request, replied)

    monkeypatch.setattr(WorkerAuthorizationServer, "_permit_exchange", dropping)
    yield dropped


def _signed_in(runtime: StoredSignInRuntime, connection: VerifiedConnection) -> UUID:
    admitted = runtime.resume(connection, OperationFrontendProjection.TUI)
    assert isinstance(admitted, ProfileStatus), admitted
    session_id = admitted.status.session_id
    assert session_id is not None
    served = connection.operation(
        OperationContract(
            request_id=uuid4(),
            profile_id=runtime.profile_id,
            session_id=session_id,
            definition_id=MODELO_BINDINGS_LIST_OPERATION_DEFINITION_ID,
        ),
        deadline=exchange_deadline(),
    )
    assert isinstance(served, OperationContractReply), served
    return session_id


def _language_change(runtime: StoredSignInRuntime, session_id: UUID) -> OperationSubmit:
    """A change to the profile's output language against the record as it stands now."""
    reader = FrontendClient(runtime.connect(), profile_id=runtime.profile_id, frontend=OperationFrontendProjection.TUI)
    reader.resume_receipt()
    page = reader.read_profile_view((ProfileViewPageKind.FACTS,), timeout=90)
    facts = {
        item.path: item.value for item in page.items(ProfileViewPageKind.FACTS) if isinstance(item, ProfileViewFactItem)
    }
    return OperationSubmit(
        request_id=uuid4(),
        profile_id=runtime.profile_id,
        session_id=session_id,
        definition_id=PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(runtime.profile_id)),
        payload_json=ProfileFieldMutationOperationRequest(
            profile_id=runtime.profile_id,
            expected_revision=page.record_revision,
            expected_content_digest=page.content_digest,
            path=PROFILE_OUTPUT_LANGUAGE_PATH,
            value="hu" if facts.get(PROFILE_OUTPUT_LANGUAGE_PATH) == "es" else "es",
        ).model_dump_json(),
    )


def _worker_id(runtime: StoredSignInRuntime) -> UUID:
    worker = runtime.profiles._profiles[runtime.profile_id].owner._worker
    assert worker is not None
    return worker.identity.worker_id


def test_a_dropped_authority_exchange_refuses_only_its_request_and_keeps_the_worker_and_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
        _first_submission_dropped(monkeypatch, PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID) as dropped,
    ):
        person = runtime.connect()
        session_id = _signed_in(runtime, person)
        worker = _worker_id(runtime)
        change = _language_change(runtime, session_id)

        refused = person.operation(change, deadline=exchange_deadline())

        assert len(dropped) == 1, "the runtime never saw the submission's authority request"
        # The submission was never admitted: an ordinary refusal with no effect, not a lost worker.
        assert isinstance(refused, AccessRefusal), refused
        assert refused.code is AutomationCustodyCode.UNAVAILABLE, refused
        assert refused.effect is None and refused.operation_id is None, refused
        assert refused.recovery_remaining_seconds is None, refused
        # The same worker keeps the session live: nothing was suspended for recovery.
        status = runtime.session(person, session_id, "session_status")
        assert isinstance(status, ProfileStatus) and status.status.denial is None, status
        assert not runtime.profiles._profiles[runtime.profile_id].authority._suspended
        assert _worker_id(runtime) == worker
        # The same request asked again is admitted by that worker.
        submitted = person.operation(change.model_copy(update={"request_id": uuid4()}), deadline=exchange_deadline())
        assert isinstance(submitted, OperationSubmitted), submitted
        assert _worker_id(runtime) == worker
