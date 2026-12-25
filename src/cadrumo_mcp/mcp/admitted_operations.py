"""Dispatch the authenticated operation projection of the MCP protocol."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Protocol, cast
from uuid import UUID, uuid4

from pydantic import JsonValue

from cadrumo.application.operations.capabilities import OperationConflictScope
from cadrumo.application.operations.definition_wording import served_operation_name
from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationCancellationRequestV1,
    OperationDetachRequestV1,
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
    OperationResponseApplyRequestV1,
    OperationResponseControlRequestV1,
    OperationResponseRejectRequestV1,
    OperationResultProjectionRefusalCode,
    OperationResultProjectionRequestV1,
    OperationReviewProjectionRequestV1,
)
from cadrumo.application.operations.operation_pages import operation_destination
from cadrumo.application.operations.person_acts import operation_is_persons_act
from cadrumo.application.operations.registry import (
    OperationPublicDefinitionContractV1,
    OperationPublicDefinitionDescriptionV1,
)
from cadrumo.application.operations.request_schema_wording import (
    OPERATOR_INPUT_WORDING_PREFIX,
    worded_json_schema,
    worded_request_schema,
)
from cadrumo.application.operations.subject_reference import (
    OperationSubjectKind,
    OperationSubjectReferenceV1,
    expected_operation_subject,
)
from cadrumo.application.operator_output.connection_remedies import connection_unavailable_remedy
from cadrumo.application.overview.read_request import OVERVIEW_READ_DEFINITION_IDS, OverviewReadKind
from cadrumo.core.operations import OperationDurability, OperationLifecycle, OperationTerminalCondition
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import DisclosurePageRequest
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import MAX_CONNECTION_EXCHANGE_TIMEOUT_SECONDS
from cadrumo_client.contracts.navigation import view_link
from cadrumo_client.contracts.operation_access import (
    OperationAcknowledged,
    OperationControl,
    OperationFinancialInput,
    OperationManage,
    OperationObserve,
    OperationObserved,
    OperationRan,
    OperationReview,
    OperationRun,
    OperationSubmit,
    OperationSubmitted,
)
from cadrumo_client.contracts.projection_pages import (
    ProjectionPageRequest,
    encode_projection_document,
    project_encoded_page,
)
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError
from cadrumo_client.transport.operation_transport import operation_run

from .brief_rows import VIEW_ARGUMENT, ResultView, brief_view, serves_brief, view_result_call
from .described_request_schema import described_request_schema
from .operation_contract_cache import OperationContractCache
from .operation_discovery import SESSION_PROFILE_FIELD, fills_session_profile, operation_signature, search_operations
from .payload_vocabulary import PAYLOAD_VOCABULARY_MEMBER, names_vocabulary, payload_vocabulary
from .protocol_contract import (
    parse_model,
    public_value,
    refusal_code,
    sign_in_remedy_notice,
)
from .record_links import record_link
from .result_request import (
    document_with_refusal_words,
    is_stale_revision,
    is_stale_revision_page,
    published_recovery_actions,
    released_refusal_words,
    resolve_result_request,
    still_running_document,
    stopped_operation_code,
    stopped_operation_detail,
    stopped_operation_recovery,
)
from .runtime_admission import NO_SESSION, AdmissionDenial, McpAdmission, status_on_surface
from .served_words import McpNotice, notice
from .service_build import service_build
from .surfaces import McpSurface

#: One tool call's budget: its exchanges may wait as long as the runtime's single-exchange maximum.
TIMEOUT = MAX_CONNECTION_EXCHANGE_TIMEOUT_SECONDS


#: The calendar read's field that asks for every profile on the machine.
_OTHER_PROFILES_FIELD: Final = "all_profiles"


class _AdmittedConnection(Protocol):
    profile_id: UUID | None
    client: FrontendClient | None
    admission: McpAdmission | None
    surface: McpSurface
    _admission_denial: AdmissionDenial | None
    _contracts: OperationContractCache

    def _admitted(self) -> FrontendClient: ...

    def served_language(self) -> str: ...


@dataclass(frozen=True, slots=True)
class SubjectOrder:
    """The subject an execute holds against every other run of its definition.

    The runtime refuses such a run while an earlier one has not settled, so
    the calls a connection makes for one subject keep the order they were made
    in: each is submitted once those before it have answered.
    """

    definition_id: str
    subject_ref: str


@dataclass(frozen=True, slots=True)
class _Binding:
    """The connection-owned identity and memory every admitted tool call shares."""

    profile_id: UUID
    contracts: OperationContractCache
    surface: McpSurface
    admission: McpAdmission
    wording: Callable[[], str]
    """Reads the language the connection serves, once per session; called only when a reply words something."""
    ordered: SubjectOrder | None = None
    """The subject whose order this call holds, once its caller has taken it."""

    @property
    def language(self) -> str:
        """The language this session's words are served in: its profile's, or the settings default."""
        return self.wording()


@dataclass(slots=True)
class AwaitedSettlement:
    """An execute answered up to its start, whose caller asked to wait for the operation to settle.

    The wait is the caller's, between exchanges: the connection carries one
    exchange at a time, so a wait held inside one would keep every other call
    of the connection waiting for an operation it does not depend on. Each
    :meth:`observe` is one short turn on the connection.
    """

    client: FrontendClient
    response: dict[str, Any]
    until: float
    _binding: _Binding
    _deadline: float
    _args: dict[str, Any]

    def observe(self, first: OperationObserved | None = None) -> bool:
        """Read the operation once and disclose a settled result; whether the answer is complete.

        ``first`` is a run's own observation, which stands for the read. An
        interaction and an approval the person must give outside Cadrumo
        complete the answer with the latest observation. Any read failure
        keeps the receipt: submission already happened and must never be
        mistaken for a failed write.
        """
        operation_id = self.response["receipt"]["operation_id"]
        try:
            reply = first or _observation_reply(
                self.client,
                {"observation": {"operation_id": operation_id, "after_cursor": 0, "page_limit": 1}},
                self._deadline,
            )
            self.response["reply"] = public_value(reply)
            observation = self.response["reply"].get("observation", {})
            projection = observation.get("projection", {})
            if observation.get("outcome") != "success":
                return True
            if projection.get("operation_id") != operation_id:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            if projection.get("lifecycle") == "terminal":
                self.response["completion"] = _result(
                    self.client,
                    self._binding,
                    _completion_read(self._args, operation_id),
                    self._deadline,
                    observed=reply if isinstance(reply, OperationObserved) else None,
                )
                return True
            if projection.get("pending_interaction", {}).get("disposition") != "none":
                return True
            return projection.get("outside_approval") is not None
        except Exception as error:
            self.unresolved(error)
            return True

    def unresolved(self, error: Exception) -> None:
        """Answer the receipt with a completion that could not be read."""
        self.response["completion"] = {"outcome": "unresolved", "code": refusal_code(error)}

    def answer(self) -> dict[str, Any]:
        """Return the answer as the wait left it, naming the read of a result the wait did not reach."""
        return _naming_view_result_call(self.response, self._args)


type _ToolAnswer = dict[str, Any] | AwaitedSettlement | SubjectOrder
type _ToolHandler = Callable[[FrontendClient, _Binding, dict[str, Any], float], _ToolAnswer]


def call_admitted_operation(
    connection: _AdmittedConnection, name: str, args: dict[str, Any], *, ordered: SubjectOrder | None = None
) -> _ToolAnswer:
    """Route one authenticated tool to its existing typed runtime operation.

    An execute whose caller waits for a settlement that has not come yet is
    answered as an :class:`AwaitedSettlement`, for the caller to wait on. One
    that excludes other runs on its subject submits nothing until the caller
    holds that subject's order as ``ordered``: it is answered with the
    :class:`SubjectOrder` to take, and is then called again.
    """
    if name == "status" and connection.client is None:
        return _unauthenticated_status(connection)
    client = connection._admitted()
    profile_id, admission = connection.profile_id, connection.admission
    if profile_id is None or admission is None:
        # A lease is held only for a bound profile and a known admission.
        raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
    if name == "status":
        return _admitted_status(client, admission, connection.surface, args)
    deadline = time.monotonic() + TIMEOUT
    handler = _ADMITTED_TOOL_HANDLERS.get(name)
    if handler is None:
        raise ValueError("unsupported tool")
    binding = _Binding(
        profile_id, connection._contracts, connection.surface, admission, connection.served_language, ordered
    )
    return handler(client, binding, args, deadline)


def _unauthenticated_status(connection: _AdmittedConnection) -> dict[str, Any]:
    """Say that no session is held, for which profile, and what the last admission was refused for."""
    denial = connection._admission_denial
    reply: dict[str, Any] = {
        "outcome": "status",
        "profile_id": None if connection.profile_id is None else str(connection.profile_id),
        "authenticated": False,
        "session": NO_SESSION,
        "surface": connection.surface.name.value,
        "build": service_build(),
        "denial": "authentication_required" if denial is None else denial.code,
    }
    if denial is not None:
        reply.update(denial.facts())
    # Without a sign-in or a key nothing else answers, so status says what the agent is to do.
    code = AccessDenialCode.AUTHENTICATION_REQUIRED.value if denial is None else denial.code
    language = connection.served_language()
    if (remedy := connection_unavailable_remedy(code, locale=language)) is not None and remedy:
        reply["remedy"] = remedy
    elif (told := sign_in_remedy_notice(code, reply)) is not None:
        reply["remedy"] = notice(told, language)
    return reply


def _admitted_status(
    client: FrontendClient, admission: McpAdmission, surface: McpSurface, args: dict[str, Any]
) -> dict[str, Any]:
    """Say how the held session was admitted, and its scope as the surface leaves it.

    The scope counts its disclosures by category; ``disclosures`` names one
    page of the full list, which the reply carries beside the status.

    A door session carries only its request's operation frames, so its status
    says what the door verified for this request, and the profile the key
    reaches, and nothing of the key itself.
    """
    if admission is McpAdmission.DOOR:
        return {
            "outcome": "status",
            # The key belongs to this one profile, so the agent never has to find or guess it.
            "profile_id": str(client.profile_id),
            "authenticated": True,
            "grant_required": False,
            "session": admission.value,
            "surface": surface.name.value,
            "build": service_build(),
        }
    status = status_on_surface(client.status().status, surface)
    reply: dict[str, Any] = {
        "outcome": "status",
        # A lease the runtime now denies is no session, whatever admitted it.
        "authenticated": status.credential_authenticated and status.denial is None,
        "grant_required": admission is McpAdmission.KEY,
        "session": admission.value if status.denial is None else NO_SESSION,
        "surface": surface.name.value,
        "build": service_build(),
        "status": public_value(status),
    }
    if "disclosures" in args:
        page = client.disclosure_page(parse_model(DisclosurePageRequest, args["disclosures"]))
        reply["disclosure_page"] = public_value(page)
    return reply


def _search(client: FrontendClient, binding: _Binding, args: dict[str, Any], deadline: float) -> dict[str, Any]:
    return search_operations(
        client,
        binding.contracts,
        binding.profile_id,
        args,
        deadline,
        binding.surface,
        admission=binding.admission,
        language=binding.language,
    )


def _describe(client: FrontendClient, binding: _Binding, args: dict[str, Any], deadline: float) -> dict[str, Any]:
    definition_id = args["definition_id"]
    if not binding.surface.admits(definition_id):
        # The runtime refuses the operation itself; this only answers as it would.
        raise FrontendRefusedError(AccessDenialCode.FRONTEND_DENIED.value)
    description = binding.contracts.description(client, definition_id, deadline=deadline, fresh=True)
    reply = described_reply(
        description,
        language=binding.language,
        operator_input=args.get("operator_input", False),
        vocabulary=args.get("vocabulary", False),
        vocabulary_limit=args.get("vocabulary_limit", 0),
        vocabulary_cursor=args.get("vocabulary_cursor", 0),
    )
    if fills_session_profile(binding.admission, description):
        reply["description"]["request_json_schema"] = _session_profile_schema(
            reply["description"]["request_json_schema"], binding.language
        )
    return reply


def _with_session_profile(
    binding: _Binding, description: OperationPublicDefinitionDescriptionV1, args: dict[str, Any]
) -> dict[str, Any]:
    """Return the call with the session's profile in a payload that left ``profile_id`` out."""
    payload = args.get("payload")
    if (
        not fills_session_profile(binding.admission, description)
        or not isinstance(payload, dict)
        or SESSION_PROFILE_FIELD in payload
    ):
        return args
    return {**args, "payload": {**payload, SESSION_PROFILE_FIELD: str(binding.profile_id)}}


def _session_profile_schema(schema: dict[str, JsonValue], language: str) -> dict[str, JsonValue]:
    """Show the session the request schema it may call: ``profile_id`` optional, and said to be filled."""
    properties = cast(dict[str, JsonValue], schema["properties"])
    field = properties[SESSION_PROFILE_FIELD]
    noted: dict[str, JsonValue] = dict(field) if isinstance(field, dict) else {}
    described = noted.get("description")
    note = notice(McpNotice.SESSION_PROFILE_NOTE, language)
    noted["description"] = f"{described} {note}" if isinstance(described, str) else note
    shown = {**schema, "properties": {**properties, SESSION_PROFILE_FIELD: noted}}
    required = schema.get("required")
    if isinstance(required, list):
        kept: list[JsonValue] = [name for name in required if name != SESSION_PROFILE_FIELD]
        if kept:
            shown["required"] = kept
        else:
            del shown["required"]
    return shown


def described_reply(
    description: OperationPublicDefinitionDescriptionV1,
    *,
    language: str,
    operator_input: bool = False,
    vocabulary: bool = False,
    vocabulary_limit: int = 0,
    vocabulary_cursor: int = 0,
) -> dict[str, Any]:
    """Build the ``describe`` reply for one public description, wherever it was read from.

    The typed operator input of a financial operand and the vocabulary a
    payload names come from the published authority and the installed
    package, so they are the same with a session and without one. Each is
    long, so it is served to a call that asks for it, and ``on_request`` names
    what this operation has and the call did not ask for. ``name`` is what a
    person reads for the operation, in ``language``.
    """
    name = served_operation_name(description.contract.definition_id, language=language)
    reply: dict[str, Any] = {
        "outcome": "described",
        **({} if name is None else {"name": name}),
        "description": public_value(description),
    }
    # The fingerprinted schema carries no prose; its words are served in the reader's language.
    reply["description"]["request_json_schema"] = worded_request_schema(
        description.contract.definition_id, described_request_schema(description.request_json_schema), language=language
    )
    contract, schema = description.contract, description.request_json_schema
    # A call that asks for a page of the vocabulary asks for the vocabulary.
    asked = {
        "operator_input": operator_input,
        "vocabulary": vocabulary or vocabulary_limit > 0 or vocabulary_cursor > 0,
    }
    held = {
        "operator_input": contract.transient_financial_operand is not None,
        "vocabulary": names_vocabulary(contract.definition_id, schema),
    }
    if held["operator_input"] and asked["operator_input"]:
        reply["operator_input_json_schema"] = worded_json_schema(
            _operator_input_json_schema(), prefix=OPERATOR_INPUT_WORDING_PREFIX, language=language
        )
    if held["vocabulary"] and asked["vocabulary"]:
        reply[PAYLOAD_VOCABULARY_MEMBER] = payload_vocabulary(
            contract.definition_id, schema, language=language, limit=vocabulary_limit, cursor=vocabulary_cursor
        )
    if on_request := [name for name in held if held[name] and not asked[name]]:
        reply["on_request"] = on_request
    return reply


def _operator_input_json_schema() -> dict[str, object]:
    """Return the schema of the typed operator input the runtime decodes for a financial operand.

    The registered request of such an operation carries no amount: the
    runtime builds it from this input, which every frontend submits in its
    place. Imported on use so that serving the other tools loads none of it.
    """
    from cadrumo.application.modelo.edit_operator_input import ModeloEditOperatorInputV2
    from cadrumo.application.operations.registry_schema_validation import strict_model_input_json_schema

    return strict_model_input_json_schema(ModeloEditOperatorInputV2)


def _execute(client: FrontendClient, binding: _Binding, args: dict[str, Any], deadline: float) -> _ToolAnswer:
    answer = _submit(client, binding, args, deadline)
    if isinstance(answer, SubjectOrder):
        return answer
    response = answer.response if isinstance(answer, AwaitedSettlement) else answer
    page = operation_destination(args["definition_id"])
    # A refused call changed nothing; a submitted or unresolved one may have, so the person can look.
    if page is not None and response["outcome"] in {"submitted", "unresolved"}:
        response["page"] = {"destination": page, "url": view_link(page)}
    return answer


def _person_act_refusal(contract: OperationPublicDefinitionContractV1, language: str) -> dict[str, Any]:
    """Explain the person-owned act and retain its declared recovery action."""
    refused: dict[str, Any] = {
        "outcome": "refused",
        "code": AccessDenialCode.PERSON_ACT_REQUIRED.value,
        "remedy": notice(McpNotice.PERSON_ACT_REMEDY, language),
    }
    if contract.action_reference is not None:
        refused["recovery_action_id"] = contract.action_reference.action_id
    return refused


def _asks_about_other_profiles(definition_id: str, payload: object) -> bool:
    """Tell whether a calendar read asks for the profiles beside the session's own.

    An agent works inside the profile its session was admitted for, and that
    survey names every profile on the machine. A field left empty or false asks
    for nothing more than the session's profile.
    """
    return (
        definition_id == OVERVIEW_READ_DEFINITION_IDS[OverviewReadKind.CALENDAR]
        and isinstance(payload, dict)
        and payload.get(_OTHER_PROFILES_FIELD) not in (None, False)
    )


def _other_profiles_refusal(language: str) -> dict[str, Any]:
    """Refuse the survey of other profiles, naming the field to leave out."""
    remedy = notice(McpNotice.OWN_PROFILE_CALENDAR_REMEDY, language)
    code = AccessDenialCode.PROFILE_MISMATCH.value
    return {
        "outcome": "refused",
        "code": code,
        "faults": [{"location": [_OTHER_PROFILES_FIELD], "type": code, "message": remedy}],
        "remedy": remedy,
    }


def _run_of(
    contract: OperationPublicDefinitionContractV1,
    submission: OperationSubmit | OperationFinancialInput,
    args: dict[str, Any],
) -> OperationRun | None:
    """Join submission, start and first observation into one exchange when the call allows it.

    A call that does not start, a typed input, an operation that may ask for
    review and a submission too large for one frame keep their separate frames.
    The exchange holds the connection, so the runtime is not asked to wait
    inside it for the operation to settle: the call's wait is spent between
    exchanges, where the other calls of the connection take their turns.
    """
    if not isinstance(submission, OperationSubmit) or not args.get("start", True) or contract.interaction_kinds:
        return None
    return operation_run(submission)


def _submit_runtime(
    client: FrontendClient,
    contract: OperationPublicDefinitionContractV1,
    submission: OperationSubmit | OperationFinancialInput,
    args: dict[str, Any],
    deadline: float,
) -> OperationSubmitted | OperationRan:
    """Require the runtime's submitted receipt, or a run's, before any start or observation."""
    run = _run_of(contract, submission, args)
    reply = client.operation(submission if run is None else run, deadline=deadline)
    if not isinstance(reply, OperationSubmitted if run is None else OperationRan):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return reply


def _submit(client: FrontendClient, binding: _Binding, args: dict[str, Any], deadline: float) -> _ToolAnswer:
    definition_id = args["definition_id"]
    description = binding.contracts.description(client, definition_id, deadline=deadline)
    contract = description.contract
    if operation_is_persons_act(contract.definition_id, ephemeral_secret_required=contract.ephemeral_secret_required):
        # A credential or access act is the person's own; nothing is submitted.
        return _person_act_refusal(contract, binding.language)
    if _asks_about_other_profiles(contract.definition_id, args["payload"]):
        return _other_profiles_refusal(binding.language)
    args = _with_session_profile(binding, description, args)
    try:
        submission = _submission(client, contract, args, binding.language)
    except _ContractRefusedError as refused:
        # Nothing was submitted, and the wording quotes only the public contract.
        reply = {"outcome": "refused", "code": "invalid_request", "message": str(refused)}
        if faults := _named_field_faults(description, args["payload"], binding.language):
            reply |= _field_faults_refusal(binding, description, faults)
        return reply
    if contract.conflict_scope is OperationConflictScope.DEFINITION_SUBJECT:
        order = SubjectOrder(definition_id, submission.subject_ref)
        if binding.ordered != order:
            return order
    submitted_at = time.monotonic()
    try:
        reply = _submit_runtime(client, contract, submission, args, deadline)
    except FrontendRefusedError as refused:
        if refused.reason != AutomationCustodyCode.INVALID.value:
            raise
        return _invalid_payload_refusal(refused, binding, description, args["payload"])
    except RefusalError as error:
        return _unresolved_submission(error, submission.request_id, definition_id)
    except TimeoutError:
        return _unresolved_submission(RefusalCode.TIMEOUT.value, submission.request_id, definition_id)
    except OSError:
        return _unresolved_submission(RefusalCode.CONNECTION_CLOSED.value, submission.request_id, definition_id)
    return _submitted_response(client, binding, args, reply, deadline, submitted_at)


def _submitted_response(
    client: FrontendClient,
    binding: _Binding,
    args: dict[str, Any],
    reply: OperationSubmitted | OperationRan,
    deadline: float,
    submitted_at: float,
) -> dict[str, Any] | AwaitedSettlement:
    """Retain the receipt while optionally starting and briefly observing the operation.

    A run already carries the start and the first observation; they are answered
    as the separate frames would have answered them. The call's wait counts
    from ``submitted_at``, so a run's settlement wait is part of it. A start
    that is not known is checked against one observation: an operation that
    has already left ``created``, as a replayed submission's has, was started
    before and is waited on like one started now. A wait that the run's own
    observation does not end is handed back to the caller.
    """
    response: dict[str, Any] = {"outcome": "submitted", "receipt": public_value(reply.receipt)}
    if not args.get("start", True):
        return response
    observed = None
    if isinstance(reply, OperationRan) and (acknowledged := reply.acknowledged()) is not None:
        response["start"] = public_value(acknowledged)
        observed = reply.observed()
    elif isinstance(reply, OperationRan) and reply.start_refusal is not None:
        response["start"] = {"outcome": "unresolved", "code": reply.start_refusal.value}
    else:
        # A run whose submission waits for a secret starts it through its own frame, as a submission does.
        response["start"] = _start_submitted_operation(client, reply.receipt.operation_id, deadline)
    if response["start"].get("outcome") == "unresolved" and (
        started := _started_before(client, reply.receipt.operation_id, deadline)
    ):
        response["start"] = _start_of_started(started[1])
        observed = started[0]
        if "idempotency_key" in args:
            # The key named an operation an earlier call created, so nothing ran
            # now: what follows is that operation's record, whatever has changed since.
            response["replayed"] = notice(
                McpNotice.IDEMPOTENCY_KEY_SPENT, binding.language, operation_id=reply.receipt.operation_id
            )
        if started[1].lifecycle is OperationLifecycle.TERMINAL:
            # A settled operation's outcome is known now: answer it, whatever the wait.
            response["completion"] = _settled_completion(client, binding, started, args, deadline)
            return response
    elif "idempotency_key" in args and _held_from_an_earlier_run(client, response, deadline):
        response["start"] = {"outcome": "refused", "code": AccessDenialCode.OPERATION_UNAVAILABLE.value}
        response["replayed"] = notice(
            McpNotice.IDEMPOTENCY_KEY_SPENT_UNREADABLE, binding.language, operation_id=reply.receipt.operation_id
        )
        return response
    if args.get("wait_seconds", 0) and response["start"].get("outcome") != "unresolved":
        until = min(deadline, submitted_at + args["wait_seconds"])
        awaited = AwaitedSettlement(client, response, until, binding, deadline, args)
        if observed is None or (time.monotonic() < until and not awaited.observe(observed)):
            return awaited
    return _naming_view_result_call(response, args)


def _naming_view_result_call(response: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Say how to read, in the view the call named, a result it did not wait to its end for."""
    if VIEW_ARGUMENT in args and response.get("completion", {}).get("outcome") != "reply":
        response |= view_result_call(response["receipt"]["operation_id"], ResultView(args[VIEW_ARGUMENT]))
    return response


def _completion_read(args: dict[str, Any], operation_id: str) -> dict[str, Any]:
    """Ask for a settled operation's result as the call that settles it asked: in the view it named, if any."""
    view = {VIEW_ARGUMENT: args[VIEW_ARGUMENT]} if VIEW_ARGUMENT in args else {}
    return {"result": {"operation_id": operation_id}, **view}


def _invalid_payload_refusal(
    refused: FrontendRefusedError,
    binding: _Binding,
    description: OperationPublicDefinitionDescriptionV1,
    payload: object,
) -> dict[str, Any]:
    """Answer a payload the runtime refused as invalid with all that one corrected call needs.

    The runtime's faults are the validators' own reasons, as the command line
    shows them. They can stop short of every field: a refusal carries a bounded
    number of them, and a rule that fails before the fields are read hides the
    rest. A missing or unknown field they do not name is added from the schema.
    """
    given = [public_value(fault) for fault in refused.request_faults]
    located = {tuple(fault["location"]) for fault in given}
    named = _named_field_faults(description, payload, binding.language)
    faults = [*given, *(fault for fault in named if tuple(fault["location"]) not in located)]
    reply: dict[str, Any] = {"outcome": "refused", "code": refusal_code(refused)}
    if given:
        return reply | {"faults": faults} | _signature_member(binding, description)
    return reply | (
        _field_faults_refusal(binding, description, faults) if faults else _signature_member(binding, description)
    )


def _field_faults_refusal(
    binding: _Binding, description: OperationPublicDefinitionDescriptionV1, faults: list[dict[str, Any]]
) -> dict[str, Any]:
    """Return the members for faults named from the schema alone, saying what they do not cover."""
    return {
        "faults": faults,
        "faults_cover": notice(McpNotice.FAULTS_COVER, binding.language),
        **_signature_member(binding, description),
    }


def _signature_member(binding: _Binding, description: OperationPublicDefinitionDescriptionV1) -> dict[str, str]:
    """Return the one-line payload signature a search row carries, where the operation has one."""
    signature = operation_signature(description, admission=binding.admission)
    return {} if signature is None else {"signature": signature}


def _named_field_faults(
    description: OperationPublicDefinitionDescriptionV1, payload: object, language: str
) -> list[dict[str, Any]]:
    """Name every missing and unknown field of a payload that was refused.

    Which fields the request model requires and which it knows are in the
    schema already described, so they are named from there in fixed words.
    Nothing is refused here: only a refusal already given is explained.
    """
    schema = description.request_json_schema
    properties = schema.get("properties")
    if (
        description.contract.transient_financial_operand is not None
        or not isinstance(payload, dict)
        or not isinstance(properties, dict)
    ):
        return []
    return _payload_field_faults(schema, properties, cast(dict[object, object], payload), language)


def _payload_field_faults(
    schema: dict[str, JsonValue], properties: dict[str, JsonValue], payload: dict[object, object], language: str
) -> list[dict[str, Any]]:
    """Name missing and extra fields using only the described request schema."""
    required = schema.get("required")
    missing = [name for name in required if name not in payload] if isinstance(required, list) else []
    closed = schema.get("additionalProperties") is False
    unknown = sorted(str(name) for name in payload if name not in properties) if closed else []
    return [
        *(
            {"location": [name], "type": "missing", "message": notice(McpNotice.FIELD_REQUIRED, language)}
            for name in missing
        ),
        *(
            {"location": [name], "type": "extra_forbidden", "message": notice(McpNotice.FIELD_UNKNOWN, language)}
            for name in unknown
        ),
    ]


class _ContractRefusedError(ValueError):
    """The call does not fit what its operation's contract declares."""


class _SubjectRefusedError(_ContractRefusedError):
    """The call cannot be given the subject its operation's contract declares."""


def _subject_form(reference: OperationSubjectReferenceV1, language: str) -> str:
    """Say in words where the declared subject comes from."""
    field = ".".join(reference.payload_path)
    if reference.kind is OperationSubjectKind.PROFILE:
        return notice(McpNotice.SUBJECT_PROFILE, language)
    if reference.kind is OperationSubjectKind.FIXED:
        return notice(McpNotice.SUBJECT_FIXED, language, literal=reference.literal)
    if reference.kind is OperationSubjectKind.PAYLOAD_FIELD:
        return notice(McpNotice.SUBJECT_PAYLOAD_FIELD, language, field=field)
    if reference.kind is OperationSubjectKind.PAYLOAD_FIELD_OR_PROFILE:
        return notice(McpNotice.SUBJECT_PAYLOAD_FIELD_OR_PROFILE, language, field=field)
    return notice(McpNotice.SUBJECT_STORED_WORK_UNIT, language, field=field)


def _subject(reference: OperationSubjectReferenceV1, profile_id: UUID, args: dict[str, Any], language: str) -> str:
    """Derive the subject the contract declares, holding a supplied one to it.

    A stored work unit is the one subject the payload cannot yield, so there
    the caller's own value is passed on for the runtime to check.
    """
    supplied = args.get("subject_ref")
    try:
        derived = expected_operation_subject(reference, profile_id=profile_id, payload=args["payload"])
    except ValueError:
        raise _SubjectRefusedError(
            notice(McpNotice.SUBJECT_PAYLOAD_MISSING, language, field=".".join(reference.payload_path))
        ) from None
    if derived is None:
        if not isinstance(supplied, str):
            raise _SubjectRefusedError(
                notice(McpNotice.SUBJECT_REF_REQUIRED, language, subject=_subject_form(reference, language))
            )
        return supplied
    if supplied is not None and supplied != derived:
        raise _SubjectRefusedError(
            notice(McpNotice.SUBJECT_REF_MISMATCH, language, subject=_subject_form(reference, language))
        )
    return derived


def _submission(
    client: FrontendClient, contract: OperationPublicDefinitionContractV1, args: dict[str, Any], language: str
) -> OperationSubmit | OperationFinancialInput:
    """Build the submission the contract calls for: the registered request, or the typed operator input.

    A call that does not fit the contract is refused in words of ``language``.
    """
    payload_json = json.dumps(args["payload"], ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if contract.transient_financial_operand is None:
        return OperationSubmit(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            definition_id=contract.definition_id,
            subject_ref=_subject(contract.subject_reference, client.profile_id, args, language),
            payload_json=payload_json,
            idempotency_key=args.get("idempotency_key"),
        )
    # The payload is the operator input and not the registered request, so the
    # subject cannot be read from it; the runtime holds the supplied one to the input.
    subject_ref = args.get("subject_ref")
    if not isinstance(subject_ref, str):
        subject = _subject_form(contract.subject_reference, language)
        raise _SubjectRefusedError(notice(McpNotice.TYPED_INPUT_SUBJECT_REQUIRED, language, subject=subject))
    if "idempotency_key" in args:
        raise _ContractRefusedError(notice(McpNotice.TYPED_INPUT_IDEMPOTENCY_REFUSED, language))
    return OperationFinancialInput(
        request_id=uuid4(),
        profile_id=client.profile_id,
        session_id=client.session_id,
        definition_id=contract.definition_id,
        subject_ref=subject_ref,
        payload_json=payload_json,
    )


def _unresolved_submission(error: Exception | str, request_id: UUID, definition_id: str) -> dict[str, Any]:
    code = refusal_code(error) if isinstance(error, Exception) else error
    return {
        "outcome": "unresolved",
        "code": code,
        "request_id": str(request_id),
        "definition_id": definition_id,
    }


def _start_submitted_operation(client: FrontendClient, operation_id: str, deadline: float) -> Any:
    try:
        acknowledgement = client.operation(
            OperationControl(
                action="operation_start",
                request_id=uuid4(),
                profile_id=client.profile_id,
                session_id=client.session_id,
                operation_id=operation_id,
            ),
            deadline=deadline,
        )
        if not isinstance(acknowledgement, OperationAcknowledged):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return public_value(acknowledgement)
    except Exception as error:
        # Submission is already durable; a lost start reply must retain its receipt.
        return {"outcome": "unresolved", "code": refusal_code(error)}


def _started_before(
    client: FrontendClient, operation_id: str, deadline: float
) -> tuple[OperationObserved, OperationPublicProjectionV1] | None:
    """Return one observation of an operation that has left ``created``, or ``None`` where that is not shown."""
    try:
        reply = _observation_reply(
            client, {"observation": {"operation_id": operation_id, "after_cursor": 0, "page_limit": 1}}, deadline
        )
    except Exception:
        return None
    if not isinstance(reply, OperationObserved) or not isinstance(reply.observation, OperationObservationSuccessV1):
        return None
    projection = reply.observation.projection
    if projection.operation_id != operation_id or projection.lifecycle is OperationLifecycle.CREATED:
        return None
    return reply, projection


def _held_from_an_earlier_run(client: FrontendClient, response: dict[str, Any], deadline: float) -> bool:
    """Say whether a keyed submission named an operation this runtime holds but may not start or read.

    The runtime refuses both as unavailable for an operation admitted under
    another published authority, as one from before an upgrade was. A start
    this submission's own operation was refused for any other reason, or whose
    answer was lost, is not one.
    """
    unavailable = AccessDenialCode.OPERATION_UNAVAILABLE.value
    start = response["start"]
    if start.get("outcome") != "unresolved" or start.get("code") != unavailable:
        return False
    operation_id = response["receipt"]["operation_id"]
    try:
        _observation_reply(
            client, {"observation": {"operation_id": operation_id, "after_cursor": 0, "page_limit": 1}}, deadline
        )
    except FrontendRefusedError as refused:
        return refusal_code(refused) == unavailable
    except (RefusalError, OSError, TimeoutError):
        return False
    return False


def _start_of_started(projection: OperationPublicProjectionV1) -> dict[str, Any]:
    """Answer a start sent to an operation that left ``created``: a settled refusal is that refusal."""
    if (
        projection.lifecycle is OperationLifecycle.TERMINAL
        and projection.terminal_condition is OperationTerminalCondition.REFUSED
    ):
        start: dict[str, Any] = {"outcome": "refused", "lifecycle": projection.lifecycle.value}
        if projection.refusal_ref is not None:
            start["code"] = projection.refusal_ref
        return start
    return {"outcome": "already_started", "lifecycle": projection.lifecycle.value}


def _settled_completion(
    client: FrontendClient,
    binding: _Binding,
    started: tuple[OperationObserved, OperationPublicProjectionV1],
    args: dict[str, Any],
    deadline: float,
) -> dict[str, Any]:
    """Read a settled operation's result, its refusal's code and words included.

    A failed read still answers how the operation settled: its outcome is known.
    """
    observed, projection = started
    operation_id = projection.operation_id
    try:
        return _result(client, binding, _completion_read(args, operation_id), deadline, observed=observed)
    except Exception:
        # The observation already settled the outcome; only its document went unread.
        settled: dict[str, Any] = {"outcome": "reply"}
        if projection.terminal_condition is not None:
            settled["operation_outcome"] = projection.terminal_condition.value
        if projection.refusal_ref is not None:
            settled["refusal_code"] = projection.refusal_ref
        return settled


def _observation_reply(client: FrontendClient, args: dict[str, Any], deadline: float) -> object:
    request = parse_model(OperationObservationRequestV1, args["observation"])
    return client.operation(
        OperationObserve(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            observation=request,
        ),
        deadline=deadline,
    )


def _refused_with_detail(reply: object) -> str | None:
    """Name the operation an observation shows refused with a refusal document its contract declares.

    Only a refusal code the contract lists in refusal_detail_codes has a
    document the result read releases; any other refusal has no result to read.
    """
    if not isinstance(reply, OperationObserved) or not isinstance(reply.observation, OperationObservationSuccessV1):
        return None
    projection = reply.observation.projection
    if (
        projection.lifecycle is not OperationLifecycle.TERMINAL
        or projection.terminal_condition is not OperationTerminalCondition.REFUSED
        or projection.refusal_ref not in projection.definition_contract.refusal_detail_codes
    ):
        return None
    return projection.operation_id


def _observe_tool(client: FrontendClient, binding: _Binding, args: dict[str, Any], deadline: float) -> dict[str, Any]:
    """Observe an operation, carrying a declared refusal document as completion so no second call is needed.

    A refused operation's observation names its refusal code only; the
    validation messages are in the refusal document. A failed read of that
    document leaves completion out, so the reply still points at result and
    is never mistaken for an outcome that is not known: the observation
    already settled the outcome.
    """
    reply = _observation_reply(client, args, deadline)
    observed: dict[str, Any] = {"outcome": "reply", "reply": public_value(reply)}
    operation_id = _refused_with_detail(reply)
    if operation_id is None:
        return observed
    try:
        completion = _result(
            client,
            binding,
            {"result": {"operation_id": operation_id}},
            deadline,
            observed=reply if isinstance(reply, OperationObserved) else None,
        )
    except Exception:
        return observed
    return {**observed, "completion": completion}


_REVISION_RETRIES: Final = 5
"""How many times a result read follows an operation whose revision moved while it was being read."""


def _followed_read[ReadT](
    client: FrontendClient,
    binding: _Binding,
    named: dict[str, Any],
    deadline: float,
    read: Callable[[OperationResultProjectionRequestV1], ReadT],
    is_stale: Callable[[ReadT], bool],
    *,
    observed: OperationObserved | None = None,
) -> tuple[OperationResultProjectionRequestV1, OperationPublicProjectionV1 | None, ReadT | None]:
    """Read a result at the operation's own revision, following it while it settles.

    The runtime refuses a read as stale only once the operation has settled
    past the revision the read named, as one that is finishing does between
    its observation and the read. Unless the caller named that revision
    itself, the operation is observed again and read at the revision it has
    now. The read is ``None`` when every observation still showed the
    operation unsettled: that, not a revision the caller never named, is the
    state to answer with.
    """
    request, projection = resolve_result_request(client, binding.contracts, named, deadline, observed=observed)
    released = read(request)
    if "terminal_revision" in named:
        return request, projection, released
    for _again in range(_REVISION_RETRIES):
        if not is_stale(released):
            return request, projection, released
        refused = request
        request, projection = resolve_result_request(client, binding.contracts, named, deadline)
        if request == refused and _settled(projection):
            # A settled operation never moves again, so another read would answer the same.
            return request, projection, released
        released = read(request)
    return request, projection, released if _settled(projection) or not is_stale(released) else None


def _settled(projection: OperationPublicProjectionV1 | None) -> bool:
    return projection is not None and projection.lifecycle is OperationLifecycle.TERMINAL


def _result(
    client: FrontendClient,
    binding: _Binding,
    args: dict[str, Any],
    deadline: float,
    *,
    observed: OperationObserved | None = None,
) -> dict[str, Any]:
    """Read a settled result; ``observed`` is the concluded observation a caller has just read.

    The document's own outcome says only that the read succeeded. How the
    operation ended is its observed terminal condition, lifted beside the
    document as ``operation_outcome`` with the refusal code of a refused one,
    so a refused operation is never read as a success. An operation that has
    not settled has its ``lifecycle`` there instead.
    """
    request, projection, released = _followed_read(
        client,
        binding,
        args["result"],
        deadline,
        lambda read: client.read_result_document(read, deadline=deadline),
        is_stale_revision,
        observed=observed,
    )
    document = still_running_document() if released is None else released
    reply: dict[str, Any] = {"outcome": "reply", "document": document}
    if projection is None:
        projection = _concluded_projection(client, request.operation_id, deadline)
    if projection is not None and projection.definition_contract.durability is OperationDurability.EPHEMERAL:
        reply["result_note"] = notice(McpNotice.RESULT_KEPT_BRIEFLY, binding.language)
    if projection is not None and projection.terminal_condition is not None:
        reply["operation_outcome"] = projection.terminal_condition.value
        if projection.terminal_condition is OperationTerminalCondition.REFUSED and projection.refusal_ref is not None:
            reply["refusal_code"] = projection.refusal_ref
            if document.get("outcome") == "success":
                words = released_refusal_words(projection.refusal_ref, binding.language)
                if words is not None:
                    reply |= {"refusal_words": words, "refusal_words_language": binding.language}
    if (record := record_link(request.result_schema.schema_id, document)) is not None:
        reply["record"] = record
    if (code := stopped_operation_code(document)) is not None:
        reply["code"] = code
        if code == OperationResultProjectionRefusalCode.OPERATION_NOT_TERMINAL.value and projection is not None:
            reply["lifecycle"] = projection.lifecycle.value
    detail = stopped_operation_detail(client, request, document, deadline)
    recovery: tuple[str, tuple[str, ...]] | None = None
    if detail is not None:
        reply["error_detail"] = detail
        recovery = stopped_operation_recovery(detail)
        reply["document"] = document_with_refusal_words(document, detail, recovery[1] if recovery else ())
    if recovery is not None:
        reply["recovery_action_id"], operation_ids = recovery
        if operation_ids:
            reply["recovery_operation_ids"] = list(operation_ids)
    elif actions := published_recovery_actions(document):
        reply["recovery_action_ids"] = list(dict.fromkeys(actions))
    definition_id = None if projection is None else projection.definition_id
    view = args.get(VIEW_ARGUMENT)
    if document.get("outcome") == "success" and serves_brief(view, definition_id, document):
        members = brief_view(
            definition_id,
            request.operation_id,
            document,
            binding.language,
            asked=view is not None,
            admits=binding.surface.admits,
        )
        # What the view leaves out is said before the rows it leaves it out of.
        reply = {"outcome": reply["outcome"], VIEW_ARGUMENT: members[VIEW_ARGUMENT], **reply, **members}
    return reply


def _concluded_projection(
    client: FrontendClient, operation_id: str, deadline: float
) -> OperationPublicProjectionV1 | None:
    """Observe the operation once for how it ended; an observation the runtime refuses names nothing."""
    reply = _observation_reply(
        client, {"observation": {"operation_id": operation_id, "after_cursor": 0, "page_limit": 1}}, deadline
    )
    if not isinstance(reply, OperationObserved) or not isinstance(reply.observation, OperationObservationSuccessV1):
        return None
    projection = reply.observation.projection
    return projection if projection.operation_id == operation_id else None


def _result_page(client: FrontendClient, binding: _Binding, args: dict[str, Any], deadline: float) -> dict[str, Any]:
    page = parse_model(ProjectionPageRequest, args["page"])
    _request, _projection, released = _followed_read(
        client,
        binding,
        args["result"],
        deadline,
        lambda read: client.read_result_page(read, page, deadline=deadline),
        is_stale_revision_page,
    )
    if released is None:
        released = project_encoded_page(encode_projection_document(still_running_document()), page)
    return {"outcome": "reply", "page": public_value(released)}


def _review(client: FrontendClient, _binding: _Binding, args: dict[str, Any], deadline: float) -> dict[str, Any]:
    request = parse_model(OperationReviewProjectionRequestV1, args["review"])
    reply = client.operation(
        OperationReview(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            review=request,
        ),
        deadline=deadline,
    )
    return {"outcome": "reply", "reply": public_value(reply)}


def _respond(client: FrontendClient, _binding: _Binding, args: dict[str, Any], deadline: float) -> dict[str, Any]:
    action = args["action"]
    if "reason_code" in args and action != "reject":
        raise ValueError("only rejection accepts a reason code")
    fields = _response_fields(client, args)
    request = _response_request(action, fields, args)
    reply = client.operation(
        OperationManage(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            management=request,
        ),
        deadline=deadline,
    )
    return {"outcome": "reply", "reply": public_value(reply)}


def _response_fields(client: FrontendClient, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "operation_id": args["operation_id"],
        "interaction_id": args["interaction_id"],
        "revision": args["revision"],
        "actor_ref": f"session:{client.session_id}",
    }


def _response_request(action: str, fields: dict[str, Any], args: dict[str, Any]) -> Any:
    if action == "inspect":
        return parse_model(OperationResponseControlRequestV1, fields)
    if action == "apply":
        return parse_model(OperationResponseApplyRequestV1, fields | {"responded_at": now().isoformat()})
    return parse_model(
        OperationResponseRejectRequestV1,
        fields | {"responded_at": now().isoformat(), "reason_code": args.get("reason_code")},
    )


def _control(client: FrontendClient, binding: _Binding, args: dict[str, Any], deadline: float) -> dict[str, Any]:
    action = args["action"]
    operation_id = args["operation_id"]
    if action in {"start", "resume"}:
        try:
            reply = _control_start_or_resume(client, action, operation_id, args, deadline)
        except Exception:
            # The runtime starts only a created operation; one already settled answers how it settled.
            started = _started_before(client, operation_id, deadline)
            if started is None or started[1].lifecycle is not OperationLifecycle.TERMINAL:
                raise
            return {
                "outcome": "reply",
                "start": _start_of_started(started[1]),
                "completion": _settled_completion(client, binding, started, args, deadline),
            }
    else:
        reply = _control_cancel_or_detach(client, action, operation_id, args, deadline)
    return {"outcome": "reply", "reply": public_value(reply)}


def _control_start_or_resume(
    client: FrontendClient, action: str, operation_id: str, args: dict[str, Any], deadline: float
) -> Any:
    if "expected_revision" in args:
        raise ValueError("revision is not used by start or resume")
    return client.operation(
        OperationControl(
            action="operation_start" if action == "start" else "operation_resume",
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            operation_id=operation_id,
        ),
        deadline=deadline,
    )


def _control_cancel_or_detach(
    client: FrontendClient, action: str, operation_id: str, args: dict[str, Any], deadline: float
) -> Any:
    if "expected_revision" not in args:
        raise ValueError("cancel and detach require a revision")
    kind = OperationCancellationRequestV1 if action == "cancel" else OperationDetachRequestV1
    management = parse_model(kind, {"operation_id": operation_id, "expected_revision": args["expected_revision"]})
    return client.operation(
        OperationManage(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            management=management,
        ),
        deadline=deadline,
    )


_ADMITTED_TOOL_HANDLERS: dict[str, _ToolHandler] = {
    "search": _search,
    "describe": _describe,
    "execute": _execute,
    "observe": _observe_tool,
    "result": _result,
    "result_page": _result_page,
    "review": _review,
    "respond": _respond,
    "control": _control,
}
