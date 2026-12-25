"""A payload refused with a code alone is answered with the fields that explain it, where names do.

The runtime decodes a submitted payload with the operation's registered
request model and returns the validators' own messages as faults with its
refusal, which the server passes on. A refusal can still arrive as a code
alone, and the lease here gives exactly that: it decodes each submission with
the real registry's own request model and answers ``invalid``, with no faults,
when that model raises. What is under test is the server's part for such a
refusal, that it names a missing or unknown field from the schema it described
in fixed words, attaches no part of the payload, refuses nothing itself, and
leaves a refusal about a value as it was given. The faults the runtime itself
returns are tested through a real one.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, NoReturn, cast, override
from uuid import UUID, uuid4

import pytest

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.auth.read_operation import build_auth_read_definition, build_auth_read_registration
from cadrumo.application.operations.frontend_requests import OperationSubmissionReceiptV1
from cadrumo.application.operations.models import new_operation_id
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1, OperationRegistry
from cadrumo.application.overview.read_operation import build_overview_read_definition, build_overview_read_registration
from cadrumo.application.overview.read_request import OVERVIEW_READ_DEFINITION_IDS, OverviewReadKind
from cadrumo.application.user_profile.operations import (
    USER_PROFILE_OPERATION_DEFINITIONS,
    build_user_profile_operation_registrations,
)
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
    PROFILE_PATCH_OPERATION_DEFINITION_ID,
)
from cadrumo.core.hashing import sha256_hex
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.request_faults import RequestFault
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.operation_access import (
    OperationAcknowledged,
    OperationControl,
    OperationObserve,
    OperationRan,
    OperationRun,
    OperationSubmit,
    OperationSubmitted,
)
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ..operation_discovery import operation_summary
from ..protocol_contract import mcp_tool_catalogue
from ..runtime_adapter import RuntimeMcpAdapter
from ..runtime_admission import McpAdmission
from ..served_words import McpNotice, notice
from ..server import build_server
from .notices import profile_view_storing_no_language
from .session import connected_server_and_client_session

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_PRIVATE = "synthetic-private-value-2b7d"
_DIGEST = sha256_hex(b"synthetic profile content")
_MISSING = "this field is required"
_UNKNOWN = "the request has no such field"


def _unused_ports(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("no executor runs behind a lease that only decodes requests")


class _DecodingLease:
    """An admitted lease that refuses a submission exactly when the registered request model refuses it."""

    def __init__(self, profile_id: UUID, *, refusal: str = AutomationCustodyCode.INVALID.value) -> None:
        auth = build_auth_read_definition(_unused_ports)
        calendar = build_overview_read_definition(OverviewReadKind.CALENDAR, _unused_ports)
        self.registry = OperationRegistry(
            definitions=(auth, calendar, *USER_PROFILE_OPERATION_DEFINITIONS),
            public_registrations=(
                build_auth_read_registration(auth),
                build_overview_read_registration(calendar),
                *build_user_profile_operation_registrations(USER_PROFILE_OPERATION_DEFINITIONS),
            ),
        )
        self.profile_id = profile_id
        self.frontend = OperationFrontendProjection.EXTERNAL_CLIENT
        self.session_id = uuid4()
        self.accepted: list[OperationSubmit | OperationRun] = []
        self._refusal = refusal

    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        assert deadline > 0
        return self.registry.describe_public_definition(definition_id)

    def operation(self, request: object, *, deadline: float) -> object:
        assert deadline > 0
        boot, connection = uuid4(), uuid4()
        if isinstance(request, OperationControl):
            return OperationAcknowledged(
                request_id=request.request_id,
                runtime_boot_id=boot,
                connection_id=connection,
                operation_id=request.operation_id,
            )
        assert isinstance(request, OperationSubmit | OperationRun), request
        try:
            self.registry.decode_request_payload(request.definition_id, request.payload_json)
        except (ValueError, TypeError):
            raise FrontendRefusedError(self._refusal) from None
        self.accepted.append(request)
        receipt = OperationSubmissionReceiptV1(operation_id=new_operation_id(), secret_requirement=None)
        if isinstance(request, OperationRun):
            return OperationRan(
                request_id=request.request_id,
                runtime_boot_id=boot,
                connection_id=connection,
                receipt=receipt,
                started=True,
            )
        return OperationSubmitted(
            request_id=request.request_id, runtime_boot_id=boot, connection_id=connection, receipt=receipt
        )

    def read_profile_view(self, page_kinds: tuple[object, ...]) -> SimpleNamespace:
        return profile_view_storing_no_language(page_kinds)

    def close(self) -> None:
        return None


async def _execute(lease: _DecodingLease, definition_id: str, payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool("execute", {"definition_id": definition_id, "payload": payload})
    finally:
        await adapter.close()
    assert called.structured_content is not None
    return called.is_error, called.structured_content


def _patch(lease: _DecodingLease, **changed: object) -> dict[str, Any]:
    return {
        "profile_id": str(lease.profile_id),
        "expected_revision": 1,
        "expected_content_digest": _DIGEST,
        "values": [{"question_id": "tax-id", "value": _PRIVATE}],
        **changed,
    }


@pytest.mark.anyio
async def test_a_missing_required_field_is_named_and_the_payload_that_fits_is_submitted() -> None:
    lease = _DecodingLease(uuid4())

    refused_error, refused = await _execute(lease, AUTH_READ_OPERATION_DEFINITION_ID, {})
    # A key session's own profile is filled in, so the payload that fits leaves it out.
    fits_error, fits = await _execute(lease, AUTH_READ_OPERATION_DEFINITION_ID, {"kind": "status"})

    assert refused_error is True and (refused["outcome"], refused["code"]) == ("refused", "invalid")
    assert refused["faults"] == [{"location": ["kind"], "type": "missing", "message": _MISSING}]
    assert "request model" in refused["faults_cover"]
    assert fits_error is False and fits["outcome"] == "submitted" and "faults" not in fits
    assert [request.definition_id for request in lease.accepted] == [AUTH_READ_OPERATION_DEFINITION_ID]
    assert json.loads(lease.accepted[0].payload_json) == {"kind": "status", "profile_id": str(lease.profile_id)}


@pytest.mark.anyio
async def test_every_missing_and_unknown_field_is_named_and_no_fault_attaches_a_value_of_the_payload() -> None:
    lease = _DecodingLease(uuid4())
    payload = {"profile_id": str(lease.profile_id), "path": "identity.name", "valeu": _PRIVATE, "note": _PRIVATE}

    is_error, refused = await _execute(lease, PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID, payload)

    assert is_error is True and refused["code"] == "invalid"
    assert refused["faults"] == [
        {"location": ["expected_revision"], "type": "missing", "message": _MISSING},
        {"location": ["expected_content_digest"], "type": "missing", "message": _MISSING},
        {"location": ["value"], "type": "missing", "message": _MISSING},
        {"location": ["note"], "type": "extra_forbidden", "message": _UNKNOWN},
        {"location": ["valeu"], "type": "extra_forbidden", "message": _UNKNOWN},
    ]
    assert _PRIVATE not in json.dumps(refused) and lease.accepted == []


@pytest.mark.anyio
async def test_a_refusal_about_a_value_stays_as_the_runtime_gave_it() -> None:
    lease = _DecodingLease(uuid4())
    repeated = [{"question_id": "tax-id", "value": "a"}, {"question_id": "tax-id", "value": "b"}]

    # The request model refuses a patch that repeats a question, which no field name explains.
    rule_error, rule = await _execute(lease, PROFILE_PATCH_OPERATION_DEFINITION_ID, _patch(lease, values=repeated))
    bound_error, bound = await _execute(
        lease, PROFILE_PATCH_OPERATION_DEFINITION_ID, _patch(lease, expected_revision=0)
    )
    fits_error, fits = await _execute(lease, PROFILE_PATCH_OPERATION_DEFINITION_ID, _patch(lease))

    assert rule_error is bound_error is True
    assert rule == bound == {"outcome": "refused", "code": "invalid", "signature": rule["signature"]}
    assert fits_error is False and fits["outcome"] == "submitted"
    assert _PRIVATE not in json.dumps([rule, bound, fits])


@pytest.mark.anyio
async def test_another_refusal_of_the_runtime_is_not_explained_as_a_fault_of_the_payload() -> None:
    lease = _DecodingLease(uuid4(), refusal="operation_denied")

    is_error, refused = await _execute(lease, AUTH_READ_OPERATION_DEFINITION_ID, {})

    assert (is_error, refused) == (True, {"outcome": "refused", "code": "operation_denied"})


def _calendar(lease: _DecodingLease, **changed: object) -> dict[str, Any]:
    window = {"from_date": "0001-01-01", "to_date": "0001-03-31"}
    return {"profile_id": str(lease.profile_id), "kind": "calendar", "output_language": "en", **window, **changed}


@pytest.mark.anyio
@pytest.mark.parametrize("asked", [True, "true", 1])
async def test_a_calendar_of_every_profile_is_refused_before_anything_is_submitted(asked: object) -> None:
    lease = _DecodingLease(uuid4())
    definition_id = OVERVIEW_READ_DEFINITION_IDS[OverviewReadKind.CALENDAR]

    is_error, refused = await _execute(lease, definition_id, _calendar(lease, all_profiles=asked))

    remedy = notice(McpNotice.OWN_PROFILE_CALENDAR_REMEDY, "en")
    assert is_error is True and lease.accepted == []
    assert refused == {
        "outcome": "refused",
        "code": "profile_mismatch",
        "faults": [{"location": ["all_profiles"], "type": "profile_mismatch", "message": remedy}],
        "remedy": remedy,
    }
    assert "all_profiles" in remedy


@pytest.mark.anyio
@pytest.mark.parametrize("unasked", [{}, {"all_profiles": None}, {"all_profiles": False}])
async def test_the_calendar_of_the_sessions_own_profile_is_submitted(unasked: dict[str, object]) -> None:
    lease = _DecodingLease(uuid4())
    definition_id = OVERVIEW_READ_DEFINITION_IDS[OverviewReadKind.CALENDAR]

    is_error, submitted = await _execute(lease, definition_id, _calendar(lease, **unasked))

    assert is_error is False and submitted["outcome"] == "submitted"
    assert [request.definition_id for request in lease.accepted] == [definition_id]


class _BoundedFaults(_DecodingLease):
    """A lease whose runtime names one fault of a refused submission and no other, as a bounded refusal can."""

    reason = RequestFault(location=("expected_revision",), type="missing", message="Field required")

    @override
    def operation(self, request: object, *, deadline: float) -> object:
        try:
            return super().operation(request, deadline=deadline)
        except FrontendRefusedError as refused:
            raise FrontendRefusedError(refused.reason, request_faults=(self.reason,)) from None


@pytest.mark.anyio
async def test_a_field_the_runtimes_faults_leave_out_is_named_after_them_and_none_is_named_twice() -> None:
    lease = _BoundedFaults(uuid4())
    payload = {"path": "identity.name", "expected_content_digest": _DIGEST, "note": _PRIVATE}

    _is_error, refused = await _execute(lease, PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID, payload)

    assert refused["faults"] == [
        {"location": ["expected_revision"], "type": "missing", "message": "Field required"},
        {"location": ["value"], "type": "missing", "message": _MISSING},
        {"location": ["note"], "type": "extra_forbidden", "message": _UNKNOWN},
    ]
    assert _PRIVATE not in json.dumps(refused)


@pytest.mark.anyio
async def test_a_refused_payload_carries_the_signature_the_operations_search_row_carries() -> None:
    lease = _DecodingLease(uuid4())
    definition_id = PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    try:
        refused = await adapter.call("execute", {"definition_id": definition_id, "payload": {}})
    finally:
        await adapter.close()

    described = lease.describe(definition_id, deadline=1)
    row = operation_summary(described, admission=McpAdmission.KEY, language="en")
    assert refused["signature"] == row["signature"]
    # The session fills its own profile, so neither the signature nor a fault asks for it.
    assert "profile_id" not in refused["signature"]
    assert ["profile_id"] not in [fault["location"] for fault in refused["faults"]]


class _RefusingObservation(_DecodingLease):
    """A lease whose runtime refuses an observation and says why, as it does for a read it cannot serve."""

    reason = RequestFault(location=(), type="ERROR_SYNTHETIC_SUBJECT_GONE", message="the synthetic subject has gone")

    @override
    def operation(self, request: object, *, deadline: float) -> object:
        if isinstance(request, OperationObserve):
            raise FrontendRefusedError(AutomationCustodyCode.INVALID.value, request_faults=(self.reason,))
        return super().operation(request, deadline=deadline)


@pytest.mark.anyio
async def test_a_refusal_of_any_tool_that_says_why_is_passed_on_with_its_faults() -> None:
    lease = _RefusingObservation(uuid4())
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool(
                "observe", {"observation": {"operation_id": "a" * 64, "after_cursor": 0, "page_limit": 8}}
            )
    finally:
        await adapter.close()

    assert called.is_error is True
    assert called.structured_content == {
        "outcome": "refused",
        "code": "invalid",
        "faults": [
            {"location": [], "type": "ERROR_SYNTHETIC_SUBJECT_GONE", "message": "the synthetic subject has gone"}
        ],
    }


def test_the_execute_tool_says_what_faults_names() -> None:
    (described,) = [description for name, description, _schema in mcp_tool_catalogue("en") if name == "execute"]

    assert "faults names each reason by location, type and message" in described
    assert "The message is the validator's own, the text the command line shows for the same refusal" in described
    assert "No fault attaches the refused input itself" in described
