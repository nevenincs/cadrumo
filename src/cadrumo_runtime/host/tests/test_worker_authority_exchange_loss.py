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
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from cadrumo.application.modelo.query_read_operation import MODELO_BINDINGS_LIST_OPERATION_DEFINITION_ID
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
)
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
    ProfileFieldMutationOperationRequest,
)
from cadrumo.application.user_profile.view_operation import ProfileViewFactItem, ProfileViewPageKind
from cadrumo.core.config import override_settings
from cadrumo.core.operations import (
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from cadrumo.domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import exchange_deadline
from cadrumo_client.contracts.operation_access import (
    OperationAcknowledged,
    OperationContract,
    OperationContractReply,
    OperationControl,
    OperationObserve,
    OperationObserved,
    OperationSubmit,
    OperationSubmitted,
)
from cadrumo_client.contracts.profile_access import AccessRefusal, ProfileStatus
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_runtime.contracts.worker_authorization import (
    WORKER_RETIREMENT_STALL_SECONDS,
    WORKER_START_EVALUATION_SECONDS,
    WorkerAuthorityCheck,
    WorkerAuthorizationOwner,
    WorkerAuthorizationRequest,
    WorkerRetirementWatch,
)

from ...adapters.worker_authorization import WorkerAuthorizationServer
from ...adapters.worker_transport import WorkerChannel
from .served_runtime import start_and_settle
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

    The close happens where the runtime would answer the check, so the
    runtime's own refusal handling then finds the connection gone and ends it,
    as it ends any exchange it could not serve. Every other exchange is real.
    """
    dropped: list[str] = []
    original = WorkerAuthorizationServer._check

    def dropping(
        server: WorkerAuthorizationServer,
        channel: WorkerChannel,
        owner: WorkerAuthorizationOwner,
        check: WorkerAuthorityCheck,
        replied: list[bool],
    ) -> None:
        request = check.authority
        if (
            not dropped
            and isinstance(request, WorkerAuthorizationRequest)
            and request.request.action is AccessAction.SUBMIT
            and request.request.definition_id == definition_id
        ):
            dropped.append(request.operation_id)
            channel.close()
            raise RefusalError(RefusalCode.CONNECTION_CLOSED)
        original(server, channel, owner, check, replied)

    monkeypatch.setattr(WorkerAuthorizationServer, "_check", dropping)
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


@contextmanager
def _runtime_unheard_after_submission(monkeypatch: pytest.MonkeyPatch, definition_id: str) -> Generator[list[str]]:
    """Have the runtime answer the first SUBMIT for ``definition_id`` and then fall silent to its worker.

    From that answer on it closes every START asked of it unanswered and states no
    retirements, as a runtime whose authority channel was lost. Emptying the
    yielded list lets it be heard again.
    """
    unheard: list[str] = []
    check, watch = WorkerAuthorizationServer._check, WorkerAuthorizationServer._retirement_watch

    def checking(
        server: WorkerAuthorizationServer,
        channel: WorkerChannel,
        owner: WorkerAuthorizationOwner,
        asked: WorkerAuthorityCheck,
        replied: list[bool],
    ) -> None:
        request = asked.authority.request
        if unheard and request.action is AccessAction.START:
            channel.close()
            raise RefusalError(RefusalCode.CONNECTION_CLOSED)
        check(server, channel, owner, asked, replied)
        if request.action is AccessAction.SUBMIT and request.definition_id == definition_id:
            unheard.append(asked.authority.operation_id)

    def watching(server: WorkerAuthorizationServer, channel: WorkerChannel, asked: WorkerRetirementWatch) -> None:
        if not unheard:
            watch(server, channel, asked)

    monkeypatch.setattr(WorkerAuthorizationServer, "_check", checking)
    monkeypatch.setattr(WorkerAuthorizationServer, "_retirement_watch", watching)
    yield unheard


def _start(runtime: StoredSignInRuntime, person: VerifiedConnection, session_id: UUID, operation_id: str) -> object:
    return person.operation(
        OperationControl(
            action="operation_start",
            request_id=uuid4(),
            profile_id=runtime.profile_id,
            session_id=session_id,
            operation_id=operation_id,
        ),
        deadline=exchange_deadline(),
    )


def _observe(runtime: StoredSignInRuntime, person: VerifiedConnection, session_id: UUID, operation_id: str) -> object:
    return person.operation(
        OperationObserve(
            request_id=uuid4(),
            profile_id=runtime.profile_id,
            session_id=session_id,
            observation=OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=32),
        ),
        deadline=exchange_deadline(),
    )


def test_a_runtime_unheard_between_submission_and_start_settles_the_operation_refused_with_no_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
        _runtime_unheard_after_submission(monkeypatch, PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID) as unheard,
    ):
        person = runtime.connect()
        session_id = _signed_in(runtime, person)
        change = _language_change(runtime, session_id)

        submitted = person.operation(change, deadline=exchange_deadline())
        assert isinstance(submitted, OperationSubmitted), submitted
        assert unheard == [submitted.receipt.operation_id]
        # Longer than the worker trusts a silent runtime or an evaluation taken before the silence.
        time.sleep(WORKER_RETIREMENT_STALL_SECONDS + WORKER_START_EVALUATION_SECONDS)
        refused = _start(runtime, person, session_id, submitted.receipt.operation_id)

        assert isinstance(refused, AccessRefusal), refused
        assert refused.code is AutomationCustodyCode.UNAVAILABLE, refused
        unheard.clear()
        # The admission was settled, not left unstarted: it reads as ended, and its subject is free again.
        observed = _observe(runtime, person, session_id, submitted.receipt.operation_id)
        assert isinstance(observed, OperationObserved), observed
        assert isinstance(observed.observation, OperationObservationSuccessV1), observed
        assert observed.observation.projection.terminal_condition is not None
        # The same change, against the same record revision, is admitted and applies: the first changed nothing.
        again = person.operation(change.model_copy(update={"request_id": uuid4()}), deadline=exchange_deadline())
        assert isinstance(again, OperationSubmitted), again
        applied = start_and_settle(
            person, runtime.profile_id, session_id, again.receipt.operation_id, settle_seconds=90
        )
        assert applied.terminal_condition is OperationTerminalCondition.SUCCEEDED, applied


def test_a_session_ended_after_start_is_refused_the_operations_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        stored_sign_in_runtime(tmp_path, monkeypatch) as runtime,
        override_settings(cadrumo_active_profile=str(runtime.profile_id)),
    ):
        person = runtime.connect()
        session_id = _signed_in(runtime, person)
        submitted = person.operation(_language_change(runtime, session_id), deadline=exchange_deadline())
        assert isinstance(submitted, OperationSubmitted), submitted
        started = _start(runtime, person, session_id, submitted.receipt.operation_id)
        assert isinstance(started, OperationAcknowledged), started
        sequence = runtime.profiles._profiles[runtime.profile_id].authority.retirement_sequence

        ended = runtime.session(person, session_id, "human_sign_out")

        assert not isinstance(ended, AccessRefusal), ended
        # The retirement is one more in the order the runtime states to its worker.
        assert runtime.profiles._profiles[runtime.profile_id].authority.retirement_sequence == sequence + 1
        # Disclosure is authorized by the runtime as it writes: the ended session is told nothing.
        withheld = _observe(runtime, person, session_id, submitted.receipt.operation_id)
        assert isinstance(withheld, AccessRefusal), withheld
