"""The verified frontend releases a result only after every framed page agrees."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import lru_cache
from types import SimpleNamespace
from typing import NoReturn, cast, override
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from cadrumo.application.operations.frontend_projection import (
    OperationNoPendingInteractionV1,
    OperationPublicProjectionV1,
)
from cadrumo.application.operations.frontend_requests import (
    OperationObservationSuccessV1,
    OperationPublicEventPageV1,
    OperationResultProjectionRequestV1,
)
from cadrumo.application.operations.persistence.replay import OperationReplayStatus
from cadrumo.application.operations.registry import (
    OperationPublicContractSetV1,
    OperationPublicDefinitionContractV1,
    OperationRegistry,
)
from cadrumo.application.operations.schema_identity import OperationSchemaIdentityV1
from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo.application.user_profile.operations import (
    build_user_profile_operation_definitions,
    build_user_profile_operation_registrations,
)
from cadrumo.application.user_profile.view_operation import (
    PROFILE_VIEW_OPERATION_DEFINITION_ID,
    ProfileViewOperationRequest,
    ProfileViewPageKind,
)
from cadrumo.core.hashing import canonical_json_bytes, sha256_hex
from cadrumo.core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationLifecycle,
    OperationTerminalCondition,
)
from cadrumo.core.period import Period
from cadrumo_client.contracts import deadline_budget
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    Availability,
    DisclosureCategory,
    DisclosurePermission,
    OperationAccessPolicy,
    OperationAccessRequest,
)
from cadrumo_client.contracts.contracts import ClientHello, RefusalCode, RefusalError, ServerHello
from cadrumo_client.contracts.operation_access import (
    OperationDocument,
    OperationPage,
    OperationProjected,
    OperationResult,
    OperationResultDocument,
    OperationResultPage,
)
from cadrumo_client.contracts.profile_access import AccessRefusal, Request
from cadrumo_client.contracts.projection_pages import (
    PROJECTION_PAGE_BYTES,
    ProjectionPage,
    ProjectionPageRequest,
    encode_projection_document,
    project_encoded_page,
)
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_client.transport.frame_io import (
    MAXIMUM_FRAME_BYTES,
    document_frame,
    read_document,
    write_document,
    write_document_bytes,
)
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError
from cadrumo_client.transport.frontend_profile_view_client import ProfileViewFrontend
from cadrumo_client.transport.tests.memory_channel import MemoryChannel
from cadrumo_runtime.adapters.connection_handshake import accept_connection_handshake
from cadrumo_runtime.contracts.profile_worker import ProfileWorkerProjectionPage
from cadrumo_runtime.contracts.worker_authorization import WorkerAuthorizationRequest, WorkerResponseScopeRequest

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_PROFILE_ID = UUID("b1270000-0000-4000-8000-000000000001")
_SESSION_ID = UUID("b1270000-0000-4000-8000-000000000002")
_OPERATION_ID = "a" * 64
_DOCUMENT: dict[str, JsonValue] = {"message": "ñ" * (PROJECTION_PAGE_BYTES * 3 // 4), "changed": False}
_LARGE_DOCUMENT: dict[str, JsonValue] = {"message": "ñ" * (PROJECTION_PAGE_BYTES * 9 // 4), "changed": False}
_NOW = datetime(2026, 9, 28, tzinfo=UTC)


def _result() -> OperationResultProjectionRequestV1:
    return OperationResultProjectionRequestV1(
        operation_id=_OPERATION_ID,
        terminal_revision=3,
        definition_contract_digest="c" * 64,
        result_schema=OperationSchemaIdentityV1(schema_id="test.result", schema_version=1, schema_fingerprint="d" * 64),
    )


type ReplyMaker = Callable[[OperationResultPage, int, UUID, UUID], OperationPage | AccessRefusal]


def _exchange(
    replies: int, make_reply: ReplyMaker, *, read_one: bool = False
) -> tuple[FrontendClient, object, list[OperationResultPage]]:
    client_channel, server_channel = MemoryChannel(), MemoryChannel()
    client_channel.pair(server_channel)
    hello = ServerHello(product_version="page-test", storage_identity="e" * 64, boot_id=uuid4())
    connection_id = uuid4()
    requests: list[OperationResultPage] = []

    def serve() -> None:
        try:
            accept_connection_handshake(server_channel, identity=hello, deadline=time.monotonic() + 5)
            for index in range(replies):
                request = read_document(server_channel, Request, deadline=time.monotonic() + 5).root
                assert isinstance(request, OperationResultPage)
                assert request.profile_id == _PROFILE_ID and request.session_id == _SESSION_ID
                requests.append(request)
                write_document(
                    server_channel,
                    make_reply(request, index, hello.boot_id, connection_id),
                    deadline=time.monotonic() + 5,
                )
        finally:
            server_channel.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        serving = pool.submit(serve)
        connection = VerifiedConnection(
            client_channel,
            expected=ClientHello(product_version=hello.product_version, storage_identity=hello.storage_identity),
            deadline=time.monotonic() + 5,
        )
        client = FrontendClient(connection, profile_id=_PROFILE_ID, frontend=OperationFrontendProjection.CLI)
        client._session_id = _SESSION_ID
        try:
            try:
                outcome: object = (
                    client.read_result_page(_result(), ProjectionPageRequest(), deadline=time.monotonic() + 5)
                    if read_one
                    else client.read_result_document(_result(), timeout=5)
                )
            except (RefusalError, FrontendRefusedError) as error:
                outcome = error
            serving.result(timeout=5)
            return client, outcome, requests
        finally:
            client.close()


def _page(request: OperationResultPage, *, boot_id: UUID, connection_id: UUID) -> OperationPage:
    return OperationPage(
        request_id=request.request_id,
        runtime_boot_id=boot_id,
        connection_id=connection_id,
        operation_id=request.result.operation_id,
        page=project_encoded_page(encode_projection_document(_DOCUMENT), request.page),
    )


type DocumentReply = tuple[OperationDocument | OperationPage | AccessRefusal, bytes | None]
type DocumentReplyMaker = Callable[[OperationResultDocument, UUID, UUID], DocumentReply]


def _document_reply(
    request: OperationResultDocument,
    *,
    boot_id: UUID,
    connection_id: UUID,
    document: dict[str, JsonValue] = _DOCUMENT,
) -> tuple[OperationDocument, bytes]:
    encoded = encode_projection_document(document)
    header = OperationDocument(
        request_id=request.request_id,
        runtime_boot_id=boot_id,
        connection_id=connection_id,
        operation_id=request.result.operation_id,
        total_bytes=len(encoded.encoded),
        document_digest=encoded.digest,
    )
    return header, encoded.encoded


def _document_exchange(make_reply: DocumentReplyMaker) -> tuple[object, list[OperationResultDocument]]:
    """Serve exactly one whole-result request: the announcement, then any bytes the reply carries."""
    client_channel, server_channel = MemoryChannel(), MemoryChannel()
    client_channel.pair(server_channel)
    hello = ServerHello(product_version="page-test", storage_identity="e" * 64, boot_id=uuid4())
    connection_id = uuid4()
    requests: list[OperationResultDocument] = []

    def serve() -> None:
        try:
            accept_connection_handshake(server_channel, identity=hello, deadline=time.monotonic() + 5)
            request = read_document(server_channel, Request, deadline=time.monotonic() + 5).root
            assert isinstance(request, OperationResultDocument)
            assert request.profile_id == _PROFILE_ID and request.session_id == _SESSION_ID
            requests.append(request)
            header, payload = make_reply(request, hello.boot_id, connection_id)
            write_document(server_channel, header, deadline=time.monotonic() + 5)
            if payload is not None:
                write_document_bytes(server_channel, payload, deadline=time.monotonic() + 5)
        finally:
            server_channel.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        serving = pool.submit(serve)
        connection = VerifiedConnection(
            client_channel,
            expected=ClientHello(product_version=hello.product_version, storage_identity=hello.storage_identity),
            deadline=time.monotonic() + 5,
        )
        client = FrontendClient(connection, profile_id=_PROFILE_ID, frontend=OperationFrontendProjection.CLI)
        client._session_id = _SESSION_ID
        try:
            try:
                outcome: object = client.read_result_document(_result(), timeout=5)
            except (RefusalError, FrontendRefusedError) as error:
                outcome = error
            serving.result(timeout=5)
            return outcome, requests
        finally:
            client.close()


def test_frontend_reads_one_bound_result_page_without_collecting_full_document() -> None:
    def reply(request: OperationResultPage, _index: int, boot_id: UUID, connection_id: UUID) -> OperationPage:
        return _page(request, boot_id=boot_id, connection_id=connection_id)

    _, result, requests = _exchange(1, reply, read_one=True)
    assert isinstance(result, ProjectionPage)
    assert result.offset == 0
    assert result.total_bytes == len(canonical_json_bytes(_DOCUMENT))
    assert result.decode() == canonical_json_bytes(_DOCUMENT)[:PROJECTION_PAGE_BYTES]
    assert len(requests) == 1
    assert requests[0].result == _result()


@pytest.mark.parametrize("fault", ["operation", "offset"])
def test_frontend_refuses_one_page_with_wrong_binding(fault: str) -> None:
    def reply(request: OperationResultPage, _index: int, boot_id: UUID, connection_id: UUID) -> OperationPage:
        correct = _page(request, boot_id=boot_id, connection_id=connection_id)
        if fault == "operation":
            return correct.model_copy(update={"operation_id": "f" * 64})
        return correct.model_copy(update={"page": correct.page.model_copy(update={"offset": 1})})

    _, result, requests = _exchange(1, reply, read_one=True)
    assert len(requests) == 1
    assert isinstance(result, RefusalError)
    assert result.reason is RefusalCode.INVALID_FRAME


@pytest.mark.parametrize(
    ("code", "expected_error"),
    (
        (RefusalCode.TIMEOUT, RefusalError),
        (AccessDenialCode.PERIOD_DENIED, FrontendRefusedError),
    ),
)
def test_frontend_preserves_received_wire_refusal_provenance(
    code: RefusalCode | AccessDenialCode, expected_error: type[Exception]
) -> None:
    def reply(request: OperationResultPage, _index: int, boot_id: UUID, connection_id: UUID) -> AccessRefusal:
        return AccessRefusal(
            request_id=request.request_id,
            runtime_boot_id=boot_id,
            connection_id=connection_id,
            code=code,
        )

    _, result, requests = _exchange(1, reply, read_one=True)
    assert len(requests) == 1
    assert isinstance(result, expected_error)
    assert isinstance(result, RefusalError | FrontendRefusedError)
    assert result.reason == (code if isinstance(code, RefusalCode) else code.value)
    with pytest.raises(expected_error):
        FrontendClient._reply(reply(requests[0], 0, uuid4(), uuid4()), OperationPage)


def test_frontend_reads_verified_multi_frame_result_in_one_exchange() -> None:
    def reply(request: OperationResultDocument, boot_id: UUID, connection_id: UUID) -> DocumentReply:
        return _document_reply(request, boot_id=boot_id, connection_id=connection_id, document=_LARGE_DOCUMENT)

    result, requests = _document_exchange(reply)
    assert result == _LARGE_DOCUMENT
    assert len(requests) == 1
    assert requests[0].action == "operation_result_document"
    assert requests[0].result == _result()
    assert isinstance(result, dict)
    assert len(canonical_json_bytes(result)) > MAXIMUM_FRAME_BYTES


@pytest.mark.parametrize("fault", ["digest", "operation", "total", "reply_type"])
def test_frontend_refuses_inconsistent_document_without_releasing_partial_result(fault: str) -> None:
    def reply(request: OperationResultDocument, boot_id: UUID, connection_id: UUID) -> DocumentReply:
        header, payload = _document_reply(
            request, boot_id=boot_id, connection_id=connection_id, document=_LARGE_DOCUMENT
        )
        if fault == "digest":
            return header.model_copy(update={"document_digest": "f" * 64}), payload
        if fault == "operation":
            return header.model_copy(update={"operation_id": "b" * 64}), payload
        if fault == "total":
            return header.model_copy(update={"total_bytes": header.total_bytes - 1}), payload
        return (
            OperationPage(
                request_id=request.request_id,
                runtime_boot_id=boot_id,
                connection_id=connection_id,
                operation_id=request.result.operation_id,
                page=project_encoded_page(encode_projection_document(_LARGE_DOCUMENT), ProjectionPageRequest()),
            ),
            None,
        )

    result, requests = _document_exchange(reply)
    assert len(requests) == 1
    assert isinstance(result, RefusalError)
    assert result.reason is RefusalCode.INVALID_FRAME
    assert "ñ" not in str(result)


def test_frontend_discards_document_when_output_is_refused() -> None:
    def reply(request: OperationResultDocument, boot_id: UUID, connection_id: UUID) -> DocumentReply:
        return (
            AccessRefusal(
                request_id=request.request_id,
                runtime_boot_id=boot_id,
                connection_id=connection_id,
                code=AccessDenialCode.OPERATION_UNAVAILABLE,
            ),
            None,
        )

    result, requests = _document_exchange(reply)
    assert len(requests) == 1
    assert isinstance(result, FrontendRefusedError)
    assert "ñ" not in str(result)


def test_frontend_refuses_digest_correct_but_noncanonical_json() -> None:
    encoded = b'{ "value": 1 }'

    def reply(request: OperationResultDocument, boot_id: UUID, connection_id: UUID) -> DocumentReply:
        return (
            OperationDocument(
                request_id=request.request_id,
                runtime_boot_id=boot_id,
                connection_id=connection_id,
                operation_id=request.result.operation_id,
                total_bytes=len(encoded),
                document_digest=sha256_hex(encoded),
            ),
            encoded,
        )

    result, _ = _document_exchange(reply)
    assert isinstance(result, RefusalError)
    assert result.reason is RefusalCode.INVALID_FRAME


def test_frontend_does_not_request_result_document_after_absolute_deadline() -> None:
    requests: list[object] = []

    def record_request(request: object, *, deadline: float) -> object:
        requests.append((request, deadline))
        raise AssertionError("expired deadline must be checked before the document request")

    client = cast(FrontendClient, SimpleNamespace(operation_document=record_request))

    with pytest.raises(RefusalError) as raised:
        FrontendClient.read_result_document(client, _result(), deadline=time.monotonic() - 1)

    assert raised.value.reason is RefusalCode.TIMEOUT
    assert requests == []


def test_frontend_zero_timeout_keeps_deadline_refusal_without_requesting_a_document() -> None:
    requests: list[object] = []

    def record_request(request: object, *, deadline: float) -> object:
        requests.append((request, deadline))
        raise AssertionError("zero timeout must be refused before the document request")

    client = cast(FrontendClient, SimpleNamespace(operation_document=record_request))

    with pytest.raises(RefusalError) as raised:
        FrontendClient.read_result_document(client, _result(), timeout=0)

    assert raised.value.reason is RefusalCode.TIMEOUT
    assert requests == []


@pytest.mark.parametrize("page_timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_frontend_rejects_invalid_document_budget_before_request(page_timeout: float) -> None:
    requests: list[object] = []

    def read_document_request(*args: object, **kwargs: object) -> NoReturn:
        requests.append((args, kwargs))
        raise AssertionError("invalid page budget must not reach the runtime")

    client = cast(FrontendClient, SimpleNamespace(operation_document=read_document_request))
    with pytest.raises(RefusalError) as refused:
        FrontendClient.read_result_document(client, _result(), page_timeout=page_timeout)
    assert refused.value.reason is RefusalCode.TIMEOUT
    assert requests == []


@pytest.mark.parametrize(
    ("duration", "total_timeout", "expected_deadline", "succeeds"),
    [
        (20.0, 120.0, 130.0, True),
        (31.0, 120.0, 130.0, False),
        (20.0, 25.0, 125.0, True),
        (26.0, 25.0, 125.0, False),
    ],
    ids=["within-exchange-budget", "exchange-expires", "total-bounds-the-exchange", "total-expires"],
)
def test_document_exchange_is_bounded_by_its_own_and_the_total_budget(
    monkeypatch: pytest.MonkeyPatch,
    duration: float,
    total_timeout: float,
    expected_deadline: float,
    succeeds: bool,
) -> None:
    now = [100.0]
    monkeypatch.setattr(deadline_budget, "time", SimpleNamespace(monotonic=lambda: now[0]))
    document: dict[str, JsonValue] = {"message": "x" * (PROJECTION_PAGE_BYTES * 2)}
    encoded = encode_projection_document(document)
    deadlines: list[float] = []

    def read_document_request(request: OperationResultDocument, *, deadline: float) -> tuple[OperationDocument, bytes]:
        deadlines.append(deadline)
        now[0] += duration
        if now[0] >= deadline:
            raise RefusalError(RefusalCode.TIMEOUT)
        header = OperationDocument(
            request_id=request.request_id,
            runtime_boot_id=uuid4(),
            connection_id=uuid4(),
            operation_id=request.result.operation_id,
            total_bytes=len(encoded.encoded),
            document_digest=encoded.digest,
        )
        return header, encoded.encoded

    client = cast(
        FrontendClient,
        SimpleNamespace(operation_document=read_document_request, profile_id=uuid4(), _session=uuid4),
    )
    if succeeds:
        assert (
            FrontendClient.read_result_document(client, _result(), timeout=total_timeout, page_timeout=30) == document
        )
    else:
        with pytest.raises(RefusalError) as refused:
            FrontendClient.read_result_document(client, _result(), timeout=total_timeout, page_timeout=30)
        assert refused.value.reason is RefusalCode.TIMEOUT
    assert deadlines == [expected_deadline]


@lru_cache(maxsize=1)
def _profile_view_contracts() -> OperationPublicContractSetV1:
    definition = next(
        definition
        for definition in build_user_profile_operation_definitions()
        if definition.definition_id == PROFILE_VIEW_OPERATION_DEFINITION_ID
    )
    registration = next(
        registration
        for registration in build_user_profile_operation_registrations((definition,))
        if registration.contract.definition_id == PROFILE_VIEW_OPERATION_DEFINITION_ID
    )
    return OperationRegistry(definitions=(definition,), public_registrations=(registration,)).public_contract_set


@pytest.mark.parametrize("fault", [None, "unknown_field", "invalid_stream", "continuation", "contract_digest"])
def test_profile_view_result_executes_typed_page_and_contract_validation(fault: str | None) -> None:
    """The deferred model still admits only its strict canonical page envelope."""
    contract = _profile_view_contracts().definitions[0]
    assert contract.result_schema is not None
    page: dict[str, JsonValue] = {
        "profile_id": str(_PROFILE_ID),
        "page_kind": "facts",
        "outcome": "page",
        "refusal_code": None,
        "record_revision": 1,
        "content_digest": "d" * 64,
        "setup_state": "incomplete",
        "schema_version": 1,
        "valid": False,
        "cursor": 0,
        "next_cursor": None,
        "total_items": 1,
        "items": [{"kind": "fact", "path": "identity.tax_id", "value": "synthetic"}],
    }
    if fault == "unknown_field":
        page["unexpected"] = True
    elif fault == "invalid_stream":
        page["page_kind"] = "issues"
    elif fault == "continuation":
        page["next_cursor"] = 1
    document: dict[str, JsonValue] = {
        "outcome": "success",
        "result_projection_version": 1,
        "result_schema": contract.result_schema.model_dump(mode="json"),
        "definition_contract_digest": "f" * 64 if fault == "contract_digest" else contract.definition_contract_digest,
        "projection": page,
    }
    requests: list[OperationResult] = []

    def reply(request: OperationResult, *, deadline: float) -> OperationProjected:
        assert deadline > time.monotonic()
        requests.append(request)
        return OperationProjected(
            request_id=request.request_id,
            runtime_boot_id=uuid4(),
            connection_id=uuid4(),
            operation_id=_OPERATION_ID,
            projection_kind="result",
            document=document,
        )

    client = cast(
        ProfileViewFrontend,
        SimpleNamespace(
            profile_id=_PROFILE_ID,
            _connection=SimpleNamespace(operation=reply),
            _session=lambda: _SESSION_ID,
            _reply=FrontendClient._reply,
        ),
    )
    if fault is None:
        result = ProfileViewFrontend.result(
            client, _OPERATION_ID, terminal_revision=3, contract=contract, deadline=time.monotonic() + 5
        )
        assert result.profile_id == _PROFILE_ID
        assert result.page_kind is ProfileViewPageKind.FACTS
        assert result.items[0].kind == "fact"
    else:
        with pytest.raises(RefusalError) as raised:
            ProfileViewFrontend.result(
                client, _OPERATION_ID, terminal_revision=3, contract=contract, deadline=time.monotonic() + 5
            )
        assert raised.value.reason is RefusalCode.INVALID_FRAME
    assert len(requests) == 1
    assert requests[0].profile_id == _PROFILE_ID
    assert requests[0].session_id == _SESSION_ID
    assert requests[0].result.terminal_revision == 3


def test_profile_view_terminal_refusal_exposes_registered_refusal_code_without_requesting_result() -> None:
    contracts = _profile_view_contracts()
    contract = contracts.definitions[0]
    profile_id = uuid4()
    refusal_code = "REFUSED_PROFILE_ACCESS"
    projection = OperationPublicProjectionV1(
        operation_id=_OPERATION_ID,
        definition_id=PROFILE_VIEW_OPERATION_DEFINITION_ID,
        subject_ref=f"profile:{profile_id}",
        revision=1,
        anchor_cursor=0,
        definition_contract=contract,
        contract_set_digest=contracts.contract_set_digest,
        lifecycle=OperationLifecycle.TERMINAL,
        terminal_condition=OperationTerminalCondition.REFUSED,
        effect=OperationEffect.NONE,
        phase_code=None,
        started_at=_NOW,
        updated_at=_NOW,
        progress=None,
        close_policy=contract.close_policy,
        cancellation=contract.cancellation,
        cancellable_now=False,
        cancellation_requested=False,
        cancellation_acknowledged=False,
        execution_deadline_at=None,
        cleanup_deadline_at=None,
        pending_interaction=OperationNoPendingInteractionV1(),
        result_ref=None,
        refusal_ref=refusal_code,
        failure_error_code=None,
        diagnostic_ref=None,
    )
    observation = OperationObservationSuccessV1(
        projection=projection,
        event_page=OperationPublicEventPageV1(
            operation_id=_OPERATION_ID,
            anchor_cursor=0,
            requested_cursor=0,
            status=OperationReplayStatus.CAUGHT_UP,
            events=(),
            next_cursor=0,
            restart_cursor=None,
        ),
    )
    submitted: list[object] = []
    started: list[object] = []
    observed: list[object] = []

    def contract_lookup(definition_id: str, *, deadline: float) -> OperationPublicDefinitionContractV1:
        del deadline
        assert definition_id == PROFILE_VIEW_OPERATION_DEFINITION_ID
        return contract

    def submit(request: object, *, deadline: float) -> str:
        del deadline
        submitted.append(request)
        return _OPERATION_ID

    def start(operation_id: str, *, deadline: float) -> None:
        del deadline
        started.append(operation_id)

    def observe(operation_id: str, *, deadline: float) -> OperationObservationSuccessV1:
        del deadline
        observed.append(operation_id)
        return observation

    class RefusedProfileViewClient(ProfileViewFrontend):
        """Exercise the real collection capability with refused operation replies."""

        def __init__(self) -> None:
            self._profile_id = profile_id

        @override
        def contract(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionContractV1:
            return contract_lookup(definition_id, deadline=deadline)

        @override
        def submit(self, payload: ProfileViewOperationRequest, *, deadline: float) -> str:
            return submit(payload, deadline=deadline)

        @override
        def start(self, operation_id: str, *, deadline: float) -> None:
            start(operation_id, deadline=deadline)

        @override
        def observe(self, operation_id: str, *, deadline: float) -> OperationObservationSuccessV1:
            return observe(operation_id, deadline=deadline)

        @override
        def result(self, *_args: object, **_kwargs: object) -> NoReturn:
            raise AssertionError("a refused terminal projection must not request its result")

    client = RefusedProfileViewClient()

    with pytest.raises(FrontendRefusedError) as raised:
        client.read_profile_view((ProfileViewPageKind.FACTS,))

    assert raised.value.reason == refusal_code
    assert len(submitted) == len(started) == len(observed) == 1
    assert started == observed == [_OPERATION_ID]


@pytest.mark.parametrize("release_kind", ["authorize", "response_scope"])
def test_full_page_worker_and_runtime_envelopes_fit_real_frames(release_kind: str) -> None:
    """A full byte page leaves room for bounded authority metadata, not just bare base64."""
    page = project_encoded_page(encode_projection_document(_DOCUMENT), ProjectionPageRequest())
    assert len(page.decode()) == PROJECTION_PAGE_BYTES
    destination = uuid4()
    periods = frozenset(
        Period.from_year_and_code(year, f"{month:02d}") for year in range(2020, 2030) for month in range(1, 13)
    )
    definition = "a" * 128
    request = OperationAccessRequest(
        profile_id=_PROFILE_ID,
        definition_id=definition,
        action=AccessAction.RESULT if release_kind == "authorize" else AccessAction.RESPOND,
        frontend=OperationFrontendProjection.TUI,
        periods=periods,
        period_independent=False,
        destination_id=destination,
    )
    policy = OperationAccessPolicy(
        definition_id=definition,
        definition_contract_digest="d" * 64,
        actions=frozenset(AccessAction),
        periods=periods,
        allow_period_independent=False,
        disclosures=frozenset(
            DisclosurePermission(destination_id=destination, projection_id="a." + "b" * 158, category=category)
            for category in DisclosureCategory
        ),
        backend=Availability.AVAILABLE,
        published_authority=Availability.AVAILABLE,
        provider=Availability.AVAILABLE,
        transaction_authority_required=False,
    )
    authority_type = WorkerAuthorizationRequest if release_kind == "authorize" else WorkerResponseScopeRequest
    release = authority_type(
        request_id=uuid4(),
        connection_id=uuid4(),
        session_id=_SESSION_ID,
        operation_id=_OPERATION_ID,
        request=request,
        policy=policy,
    )
    worker = ProfileWorkerProjectionPage(
        identity=ProfileWorkerIdentity(
            worker_id=uuid4(),
            runtime_boot_id=uuid4(),
            binding=ProfileAccessBinding(
                profile_id=_PROFILE_ID,
                installation_id=uuid4(),
                os_owner_id="界" * 256,
                custody_generation=1,
                dek_epoch=uuid4(),
            ),
        ),
        request_id=uuid4(),
        page=page,
        release=release,
    )
    runtime = OperationPage(
        request_id=uuid4(), runtime_boot_id=uuid4(), connection_id=uuid4(), operation_id=_OPERATION_ID, page=page
    )
    for envelope in (worker, runtime):
        wire = document_frame(envelope)
        assert len(wire) - 5 <= MAXIMUM_FRAME_BYTES
        assert len(wire) - 5 == int.from_bytes(wire[1:5], "big")
        left, right = MemoryChannel(), MemoryChannel()
        left.pair(right)
        try:
            deadline = time.monotonic() + 5
            write_document(left, envelope, deadline=deadline)
            restored = read_document(right, type(envelope), deadline=deadline)
            assert restored == envelope
            assert restored.page.decode() == page.decode()
        finally:
            left.close()
            right.close()

    # Authority sets have no global cardinality cap. Oversized metadata must
    # still fail the actual frame boundary rather than silently truncate.
    oversized_policy = policy.model_copy(
        update={
            "disclosures": frozenset(
                DisclosurePermission(
                    destination_id=uuid4(), projection_id="a." + "b" * 158, category=DisclosureCategory.TAX_VALUES
                )
                for _ in range(300)
            )
        }
    )
    oversized = worker.model_copy(update={"release": release.model_copy(update={"policy": oversized_policy})})
    with pytest.raises(RefusalError) as raised:
        document_frame(oversized)
    assert raised.value.reason is RefusalCode.INVALID_FRAME
