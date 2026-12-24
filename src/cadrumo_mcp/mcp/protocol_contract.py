"""Canonical MCP tool schemas and wire-value contracts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from functools import cache
from types import MappingProxyType
from typing import Any, Final, NotRequired, TypedDict, cast

from pydantic import BaseModel, ValidationError

from cadrumo.application.corpus_search.errors import CorpusSearchError
from cadrumo.application.operations.frontend_projection import OperationOutsideApprovalV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationResultProjectionRefusalV1,
)
from cadrumo.core.errors.hierarchy import InternalInvariantError
from cadrumo.core.hashing import canonical_json_bytes, sha256_hex
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from cadrumo.core.operator_notice_messages import operation_notice_message
from cadrumo.domain.calculations.registry.authority_store import AuthorityStoreError
from cadrumo.domain.calculations.registry.errors import (
    AuthorityDescriptorUnavailableError,
    RegistryError,
    RegistryValidationError,
)
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.portals.categories import PortalCategory
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import DISCLOSURE_PAGE_ENTRIES
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalError
from cadrumo_client.contracts.projection_pages import ProjectionPage
from cadrumo_client.contracts.sign_in_outcomes import SignInRefusal
from cadrumo_client.transport.frontend_client_contracts import (
    CustodyRecoveringEffectUnknownError,
    FrontendRefusedError,
)

from .bounded_pages import REPLY_BYTES, ROWS_MAX
from .brief_rows import AUTOMATIC_BRIEF_ROWS, VIEW_ARGUMENT, ResultView, brief_operations
from .reply_detail import DETAIL_ARGUMENT, ReplyDetail
from .served_words import McpNotice, argument_description_key, notice, tool_word, tool_word_key
from .view_register import VIEW_PAGE_MAX


class _FieldSchema(TypedDict):
    """One supported JSON Schema property declaration."""

    type: str
    enum: NotRequired[list[str]]
    minimum: NotRequired[int]
    maximum: NotRequired[int]
    minLength: NotRequired[int]
    maxLength: NotRequired[int]
    pattern: NotRequired[str]
    format: NotRequired[str]
    items: NotRequired[dict[str, object]]


class _ToolSchema(TypedDict):
    """The stable object schema advertised for one tool."""

    type: str
    additionalProperties: bool
    properties: dict[str, _FieldSchema]
    required: list[str]


def _schema(required: Mapping[str, _FieldSchema], optional: Mapping[str, _FieldSchema] | None = None) -> _ToolSchema:
    fields = dict(required)
    fields.update(optional or {})
    return {"type": "object", "additionalProperties": False, "properties": fields, "required": list(required)}


def _without_words(value: object) -> Any:
    """Drop a generated schema's descriptions and titles, which are words; the served schema words its own."""
    if isinstance(value, dict):
        return {
            # Under properties and $defs a key is a name, never a word.
            key: {name: _without_words(member) for name, member in cast(dict[str, object], item).items()}
            if key in {"properties", "$defs"} and isinstance(item, dict)
            else _without_words(item)
            for key, item in cast(dict[str, object], value).items()
            if key not in {"description", "title"}
        }
    if isinstance(value, list):
        return [_without_words(item) for item in cast(list[object], value)]
    return value


def _observation_arguments_schema() -> _ToolSchema:
    """Expose the request fields and keep their JSON Schema references rooted at the tool."""
    observation = _without_words(OperationObservationRequestV1.model_json_schema())
    definitions = observation.pop("$defs", {})
    schema = _schema({"observation": cast(_FieldSchema, observation)}, {"compact": {"type": "boolean"}})
    return cast(_ToolSchema, {**schema, "$defs": definitions})


_TEXT: _FieldSchema = {"type": "string"}
_DOC: _FieldSchema = {"type": "object"}
_FLAG: _FieldSchema = {"type": "boolean"}
_DETAIL: _FieldSchema = {"type": "string", "enum": [detail.value for detail in ReplyDetail]}
_VIEW: _FieldSchema = {"type": "string", "enum": [view.value for view in ResultView]}
SEARCH_PAGE_DEFAULT = 10
"""How many operations a search page holds when the call names no limit: few, so a page is cheap to read."""
SEARCH_PAGE_MAX = 200

_ADMISSION_REFUSALS: Final = frozenset(
    {*(code.value for code in AccessDenialCode), *(code.value for code in AutomationCustodyCode)}
) - {AccessDenialCode.PERSON_ACT_REQUIRED.value, AccessDenialCode.SUBJECT_BUSY.value}


def sign_in_remedy_notice(code: str, facts: Mapping[str, Any] | None = None) -> McpNotice | None:
    """Return the remedy to tell the agent when nothing admits the server and the runtime refused with ``code``.

    Only a refusal of admission sends the agent to the person; a runtime that
    is not running or is draining, or a malformed call, says something else.
    A profile other than the connection's being the one signed in to ends the
    agent session, which only a new one started by the person replaces.
    """
    if code == AccessDenialCode.PROFILE_MISMATCH.value:
        return McpNotice.PROFILE_CHANGED_REMEDY
    if code == AccessDenialCode.PERSON_ACT_REQUIRED.value:
        return McpNotice.PERSON_ACT_REMEDY
    if code == AccessDenialCode.PRIVILEGE_EXPANSION.value:
        return McpNotice.PRIVILEGE_EXPANSION_REMEDY
    if (facts is not None and facts) and "sign_in_keychain" in facts:
        # No sign-in can be followed from this logon, so signing in again would change nothing.
        return McpNotice.KEYCHAIN_REMEDY
    return McpNotice.SIGN_IN_REMEDY if code in _ADMISSION_REFUSALS else None


@dataclass(frozen=True, slots=True)
class ToolHints:
    """What the widest call of one tool can do, as the protocol's tool annotations state it.

    They are hints for a host's own presentation and consent, and decide
    nothing here: the runtime admits or refuses every call on its own
    evidence. A tool is described by what it can do on the widest surface.
    Its title is worded in the served language, by its catalogue key.
    """

    read_only: bool
    """No call changes a record, a session, a stored credential or a file, and none starts work that could."""
    destructive: bool
    """Some call can delete or overwrite; false only where every change adds."""
    idempotent: bool
    """Repeating a call with the same arguments changes nothing further."""
    open_world: bool
    """Some call can contact a host other than this machine."""


def _reads() -> ToolHints:
    """Hints for a tool that only reads what this machine holds."""
    return ToolHints(read_only=True, destructive=False, idempotent=True, open_world=False)


def _acts(*, destructive: bool, open_world: bool) -> ToolHints:
    """Hints for a tool some call of which changes something; no such tool promises that a repeat is harmless."""
    return ToolHints(read_only=False, destructive=destructive, idempotent=False, open_world=open_world)


_DECLARED_TOOLS: Final[tuple[tuple[str, _ToolSchema, ToolHints], ...]] = (
    (
        "status",
        _schema({}, {"disclosures": _DOC, DETAIL_ARGUMENT: _DETAIL}),
        _reads(),
    ),
    (
        "authority",
        _schema(
            {
                "query": {
                    "type": "string",
                    "enum": [
                        "modelos",
                        "support",
                        "describe",
                        "casillas",
                        "casilla",
                        "formulas",
                        "bindings",
                        "categories",
                        "portals",
                        "portal",
                        "auth_providers",
                        "apoderado_scopes",
                    ],
                }
            },
            {
                "modelo": _TEXT,
                "filing_year": {"type": "integer"},
                "period": _TEXT,
                "casilla": _TEXT,
                "as_of": _TEXT,
                "domain": _TEXT,
                "input_kind": {"type": "string", "enum": [kind.value for kind in InputKind]},
                "required": _FLAG,
                "form_number": _TEXT,
                "casilla_number": _TEXT,
                "category": {"type": "string", "enum": [category.value for category in PortalCategory]},
                "portal": _TEXT,
                "limit": {"type": "integer", "minimum": 1, "maximum": ROWS_MAX},
                "cursor": {"type": "integer", "minimum": 0},
            },
        ),
        _reads(),
    ),
    (
        "corpus_search",
        _schema(
            {"query": _TEXT},
            {"limit": {"type": "integer", "minimum": 1, "maximum": 50}, "cursor": {"type": "integer", "minimum": 0}},
        ),
        _reads(),
    ),
    (
        "views",
        _schema(
            {},
            {
                "query": _TEXT,
                "id": _TEXT,
                "link": _TEXT,
                "limit": {"type": "integer", "minimum": 1, "maximum": VIEW_PAGE_MAX},
            },
        ),
        _reads(),
    ),
    (
        "search",
        _schema(
            {},
            {
                "query": _TEXT,
                "family": _TEXT,
                "mode": {"type": "string", "enum": ["names", "semantic"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": SEARCH_PAGE_MAX},
                "cursor": _TEXT,
            },
        ),
        _reads(),
    ),
    (
        "describe",
        _schema(
            {"definition_id": _TEXT},
            {
                "operator_input": _FLAG,
                "vocabulary": _FLAG,
                "vocabulary_limit": {"type": "integer", "minimum": 0, "maximum": 20},
                "vocabulary_cursor": {"type": "integer", "minimum": 0},
            },
        ),
        _reads(),
    ),
    (
        "execute",
        _schema(
            {"definition_id": _TEXT, "payload": _DOC},
            {
                "subject_ref": _TEXT,
                "idempotency_key": _TEXT,
                "start": {"type": "boolean"},
                "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 5},
                VIEW_ARGUMENT: _VIEW,
                DETAIL_ARGUMENT: _DETAIL,
            },
        ),
        # Some registered operation deletes records, and some reads a remote host.
        _acts(destructive=True, open_world=True),
    ),
    (
        "observe",
        _observation_arguments_schema(),
        _reads(),
    ),
    (
        "result",
        _schema({"result": _DOC}, {VIEW_ARGUMENT: _VIEW}),
        _reads(),
    ),
    (
        "result_page",
        _schema({"result": _DOC, "page": _DOC}),
        _reads(),
    ),
    (
        "review",
        _schema({"review": _DOC}),
        # Reading a review applies nothing: the same projection read that serves a result.
        _reads(),
    ),
    (
        "respond",
        _schema(
            {
                "action": {"type": "string", "enum": ["inspect", "apply", "reject"]},
                "operation_id": _TEXT,
                "interaction_id": _TEXT,
                "revision": {"type": "integer", "minimum": 0},
            },
            {"reason_code": _TEXT},
        ),
        # Applying lets the reviewed operation commit, whatever that operation does.
        _acts(destructive=True, open_world=True),
    ),
    (
        "control",
        _schema(
            {"action": {"type": "string", "enum": ["start", "resume", "cancel", "detach"]}, "operation_id": _TEXT},
            {"expected_revision": {"type": "integer", "minimum": 0}},
        ),
        # Starting an operation lets it do whatever execute could have started.
        _acts(destructive=True, open_world=True),
    ),
)
MCP_TOOL_CATALOGUE: Final = tuple(
    (name, tool_word_key(name, "description"), schema) for name, schema, _hints in _DECLARED_TOOLS
)
"""Each tool as it is declared: its name, its description's catalogue key and the schema of its arguments.

What a client is served is :func:`mcp_tool_catalogue` of one language.
"""

MCP_TOOL_HINTS: Final[Mapping[str, ToolHints]] = MappingProxyType(
    {name: hints for name, _arguments, hints in _DECLARED_TOOLS}
)
"""Each tool's hints, declared beside it in the catalogue."""

_TOOL_SCHEMAS = {name: schema for name, _description, schema in MCP_TOOL_CATALOGUE}
MCP_TOOL_NAMES = frozenset(_TOOL_SCHEMAS)

MCP_ARGUMENT_DESCRIPTIONS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType({"observe": ("observation",)})
"""The arguments, by dotted path in each tool's schema, whose description is worded in the served language."""


def _description_values(name: str, language: str) -> dict[str, object]:
    """The numbers and sentences a tool's description names, so none is spliced into its words."""
    if name == "status":
        return {"disclosure_page_entries": DISCLOSURE_PAGE_ENTRIES}
    if name in {"authority", "corpus_search"}:
        return {"reply_kb": REPLY_BYTES // 1000}
    if name == "search":
        return {"page_default": SEARCH_PAGE_DEFAULT, "page_max": SEARCH_PAGE_MAX}
    if name == "result":
        return {"operations": brief_operations(), "rows": AUTOMATIC_BRIEF_ROWS}
    if name == "execute":
        return {"person_act_remedy": notice(McpNotice.PERSON_ACT_REMEDY, language)}
    return {}


def _worded_schema(name: str, schema: _ToolSchema, language: str) -> _ToolSchema:
    """Return a tool's schema with each worded argument's description in ``language``."""
    paths = MCP_ARGUMENT_DESCRIPTIONS.get(name, ())
    if not paths:
        return schema
    properties = dict(schema["properties"])
    for path in paths:
        properties[path] = cast(
            _FieldSchema,
            {**properties[path], "description": tool_word(argument_description_key(name, path), language)},
        )
    return {**schema, "properties": properties}


@cache
def mcp_tool_catalogue(language: str) -> tuple[tuple[str, str, _ToolSchema], ...]:
    """Each tool as it is advertised in ``language``: its name, its description and the schema of its arguments."""
    return tuple(
        (
            name,
            tool_word(description_key, language, **_description_values(name, language)),
            _worded_schema(name, schema, language),
        )
        for name, description_key, schema in MCP_TOOL_CATALOGUE
    )


def tool_title(name: str, language: str) -> str:
    """The title a host shows for one tool, in ``language``."""
    return tool_word(tool_word_key(name, "title"), language)


_KIND_NOTICES: Final[Mapping[str, McpNotice]] = {
    "string": McpNotice.FIELD_NOT_TEXT,
    "object": McpNotice.FIELD_NOT_OBJECT,
    "boolean": McpNotice.FIELD_NOT_BOOLEAN,
    "array": McpNotice.FIELD_NOT_TEXT_LIST,
}
"""What a value of the wrong type is told it must be, by the type its argument declares."""


def _value_fault(value: object, declaration: _FieldSchema) -> _ValueFault | None:
    """Say how a value breaks what its argument declares, with the limits it declares, or ``None``."""
    kind = declaration["type"]
    if kind == "integer":
        return _integer_fault(value, declaration)
    if not _field_type_matches(kind, value):
        return _ValueFault("wrong_type", _KIND_NOTICES[kind], {})
    if "enum" in declaration and value not in declaration["enum"]:
        return _ValueFault("not_a_choice", McpNotice.FIELD_NOT_A_CHOICE, {"choices": declaration["enum"]})
    return None


def _integer_fault(value: object, declaration: _FieldSchema) -> _ValueFault | None:
    limits = {"minimum": declaration.get("minimum", 0)}
    message = McpNotice.FIELD_BELOW_MINIMUM
    if "maximum" in declaration:
        limits["maximum"] = declaration["maximum"]
        message = McpNotice.FIELD_OUT_OF_RANGE
    if not isinstance(value, int) or isinstance(value, bool):
        return _ValueFault("wrong_type", message, limits)
    if limits["minimum"] <= value <= limits.get("maximum", value):
        return None
    return _ValueFault("out_of_range", message, limits)


def _field_type_matches(kind: str, value: object) -> bool:
    if kind == "string":
        return isinstance(value, str)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    return True


@dataclass(frozen=True, slots=True)
class _ValueFault:
    """How one argument's value breaks its declaration: the fault, its sentence and the declared limits."""

    type: str
    message: McpNotice
    limits: Mapping[str, object]


class ToolValuesRefusedError(ValueError):
    """A tool given an argument whose value is not one it takes."""

    def __init__(self, faults: Mapping[str, _ValueFault]) -> None:
        """Hold each argument at fault, by name, with what its declaration allows."""
        super().__init__("invalid tool field")
        self._faults = faults

    def refusal(self, language: str) -> dict[str, Any]:
        """Name each argument at fault and the limits it declares; the value itself is never repeated."""
        return {
            "faults": [
                {
                    "location": [name],
                    "type": fault.type,
                    "message": notice(fault.message, language, field=name, **_worded_limits(fault.limits)),
                    **fault.limits,
                }
                for name, fault in sorted(self._faults.items())
            ]
        }


def _worded_limits(limits: Mapping[str, object]) -> dict[str, object]:
    """The limits as a sentence names them: a list of choices is read out, a number stands as it is."""
    return {key: ", ".join(value) if isinstance(value, list) else value for key, value in limits.items()}


class ToolArgumentsRefusedError(ValueError):
    """A tool given an argument it does not take, or not given one it needs."""

    def __init__(self, *, unknown: frozenset[str], missing: frozenset[str], accepted: frozenset[str]) -> None:
        """Hold the argument names at fault and every name the tool takes."""
        super().__init__("unknown or missing tool field")
        self._unknown = unknown
        self._missing = missing
        self._accepted = accepted

    def refusal(self, language: str) -> dict[str, Any]:
        """Name each argument at fault and every one the tool takes, so the next call can be put right.

        An unknown name is repeated only when some tool declares it: any other
        is the caller's own text.
        """
        faults = [
            {"location": [name], "type": "missing", "message": notice(McpNotice.FIELD_REQUIRED, language)}
            for name in sorted(self._missing)
        ]
        for name in sorted(self._unknown):
            run_for_definition = name == "operation_id" and "definition_id" in self._accepted
            which = McpNotice.DEFINITION_ID_NAMES_OPERATION if run_for_definition else McpNotice.FIELD_UNKNOWN
            location = [name] if name in _DECLARED_ARGUMENTS else []
            faults.append({"location": location, "type": "extra_forbidden", "message": notice(which, language)})
        return {"faults": faults, "arguments": sorted(self._accepted)}


_DECLARED_ARGUMENTS: Final = frozenset(name for schema in _TOOL_SCHEMAS.values() for name in schema["properties"])
"""Every argument name some tool takes."""


def validate_tool_arguments(name: str, args: dict[str, object]) -> None:
    """Reject unknown, absent, or mistyped fields at the MCP wire boundary."""
    schema = _TOOL_SCHEMAS[name]
    properties = schema["properties"]
    unknown, missing = set(args) - set(properties), set(schema["required"]) - set(args)
    if unknown or missing:
        raise ToolArgumentsRefusedError(
            unknown=frozenset(unknown), missing=frozenset(missing), accepted=frozenset(properties)
        )
    faults = {key: fault for key, value in args.items() if (fault := _value_fault(value, properties[key])) is not None}
    if faults:
        raise ToolValuesRefusedError(faults)


def public_value(value: object) -> Any:
    """Return one public JSON value for a typed model or an existing wire value."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


def parse_model[M: BaseModel](model: type[M], value: object) -> M:
    """Parse one MCP object through the model's canonical JSON contract."""
    return model.model_validate_json(canonical_json_bytes(value))


def refusal_code(error: Exception) -> str:
    """Map a typed runtime failure to the stable non-secret MCP refusal code."""
    if isinstance(error, (FrontendRefusedError, RefusalError, AutomationCustodyError)):
        reason = error.reason
        return str(reason.value) if isinstance(reason, Enum) else str(reason)
    if isinstance(error, CorpusSearchError):
        return error.reason
    if isinstance(error, AuthorityDescriptorUnavailableError):
        return "published_authority_unavailable"
    if isinstance(error, RegistryValidationError):
        return "published_authority_query_refused"
    if isinstance(error, (AuthorityStoreError, RegistryError)):
        return "published_authority_invalid"
    if isinstance(error, InternalInvariantError):
        # A port this process failed to compose is a defect here, not an absent runtime.
        return "internal_error"
    if isinstance(error, (ValidationError, ValueError, TypeError, KeyError)):
        return "invalid_request"
    return "runtime_unavailable"


def sign_in_refusal_facts(sign_in: SignInRefusal | None) -> dict[str, Any]:
    """Return a sign-in refusal's public facts by the names the command line reports them under.

    They are the typed reason, the receipt binding when the sign-in no longer
    belongs to this login or generation, and the seconds a throttle has left.
    None is a secret or an identifier.
    """
    if sign_in is None:
        return {}
    facts: dict[str, Any] = {"sign_in_reason": str(sign_in.reason)}
    if sign_in.binding is not None:
        facts["sign_in_binding"] = sign_in.binding.value
    if sign_in.keychain is not None:
        facts["sign_in_keychain"] = sign_in.keychain.value
    if sign_in.remaining_seconds is not None:
        facts["seconds"] = sign_in.remaining_seconds
    return facts


def refusal_facts(error: Exception) -> dict[str, Any]:
    """Return the public facts a refusal carries beside its code, so no sign-in refusal collapses to it.

    A busy subject also names the unsettled operation that holds it, when it began and the latest instant
    it frees the subject, for the person to follow. A refusal the runtime words as a sentence carries that
    sentence's catalogue key as message_key, as the command line words it. A change the lost worker was
    serving reports its unknown effect, and its operation when named, so it is not repeated.
    """
    if isinstance(error, FrontendRefusedError):
        facts = sign_in_refusal_facts(error.sign_in)
        if error.holder_operation_id is not None:
            facts["holder_operation_id"] = error.holder_operation_id
        if error.holder_started_at is not None:
            facts["holder_started_at"] = error.holder_started_at.isoformat()
        if error.holder_releases_by is not None:
            facts["holder_releases_by"] = error.holder_releases_by.isoformat()
        if error.translated_message is not None:
            facts["message_key"] = error.translated_message
        if isinstance(error, CustodyRecoveringEffectUnknownError):
            facts["effect"] = OperationEffect.UNKNOWN.value
            if error.operation_id is not None:
                facts["operation_id"] = error.operation_id
        return facts
    return {}


def _result_object(value: object) -> dict[str, Any] | None:
    """Narrow an adapter-owned JSON result to its object shape."""
    if not isinstance(value, dict):
        return None
    return cast(dict[str, Any], value)


def _page_contains_canonical_refusal(page: dict[str, Any]) -> bool:
    try:
        released = ProjectionPage.model_validate(page)
        if released.offset:
            return False
        encoded = released.decode()
        if len(encoded) != released.total_bytes or sha256_hex(encoded) != released.document_digest:
            return False
        refusal = OperationResultProjectionRefusalV1.model_validate_json(encoded)
        return canonical_json_bytes(refusal.model_dump(mode="json")) == encoded
    except (ValueError, TypeError):
        return False


def _reply_contains_refusal(reply: dict[str, Any]) -> bool:
    if reply.get("kind") == "access_refusal":
        return True
    for key in ("observation", "document"):
        envelope = _result_object(reply.get(key))
        if envelope is not None and envelope.get("outcome") == "refused":
            return True
    return False


_EXECUTE_STEPS: Final = ("start", "completion")
"""The steps an execute reply reports beside its receipt, each with an outcome of its own."""

UNKNOWN_OUTCOME_MEMBER: Final = "unknown_outcome"
"""The member that tells the caller an effect is not known, not to repeat the call, and how to read it."""

TELL_PERSON_MEMBER: Final = "tell_person"
"""The member that says what to tell the person now, while the operation waits for them outside Cadrumo."""

type UnknownOutcomeNotice = tuple[McpNotice, dict[str, object]]
"""The notice that says what to do about an effect that is not known, and the values it names."""


def _observed_projection(value: dict[str, Any]) -> dict[str, Any] | None:
    """Return the operation projection of a successful observation reply, if that is what this is."""
    reply = _result_object(value.get("reply"))
    observation = None if reply is None else _result_object(reply.get("observation"))
    return None if observation is None else _result_object(observation.get("projection"))


def _unresolved_notice(value: dict[str, Any]) -> UnknownOutcomeNotice:
    """Name which retained identity can recover a reply whose effect is not known."""
    if "operation_id" in value:
        return McpNotice.UNRESOLVED_OPERATION, {}
    if "definition_id" in value:
        return McpNotice.UNRESOLVED_REQUEST, {}
    return McpNotice.UNRESOLVED_UNIDENTIFIED, {}


def unknown_outcome_notice(value: dict[str, Any]) -> UnknownOutcomeNotice | None:
    """Say which notice tells what to do about a reply whose effect is not known, or ``None`` where it is settled.

    A repeat of a call that may already have committed can commit it twice,
    so each notice names what the reply kept to read the outcome by instead:
    the operation, or the request alone.
    """
    if value.get("outcome") == "unresolved":
        return _unresolved_notice(value)
    unsettled = [
        step
        for step in _EXECUTE_STEPS
        if (taken := _result_object(value.get(step))) is not None and taken.get("outcome") == "unresolved"
    ]
    if unsettled:
        return McpNotice.UNSETTLED_STEPS, {"steps": ", ".join(unsettled)}
    projection = _observed_projection(value)
    if projection is None:
        return None
    if projection.get("lifecycle") == OperationLifecycle.SETTLING.value:
        return McpNotice.SETTLING, {}
    if projection.get("effect") == OperationEffect.UNKNOWN.value:
        return McpNotice.EFFECT_UNKNOWN, {}
    return None


def outside_approval_words(value: dict[str, Any], language: str) -> str | None:
    """Word what to tell the person while an observed operation waits for their approval outside Cadrumo.

    The deadline is told in this computer's local time, which is the person's
    own; the projection keeps the exact instant. A notice no frontend prompts
    for has no words.
    """
    projection = _observed_projection(value)
    approval = None if projection is None else _result_object(projection.get("outside_approval"))
    if approval is None:
        return None
    waiting = OperationOutsideApprovalV1.model_validate_json(canonical_json_bytes(approval))
    prompt = operation_notice_message(waiting.notice_code, waiting.display_code, language=language)
    if prompt is None:
        return None
    until = waiting.expires_at.astimezone().strftime("%H:%M:%S")
    return notice(McpNotice.OUTSIDE_APPROVAL_WAITING, language, prompt=prompt, until=until)


def has_refusal(value: dict[str, Any]) -> bool:
    """Classify only explicit wire refusals and complete canonical refusal pages.

    An outcome that is not known is no refusal: marking it as an error
    invites the caller to repeat a call that may already have committed.
    """
    if value.get("outcome") == "refused":
        return True
    # A result read succeeds for a refused operation too; how the operation ended is lifted beside it.
    if value.get("operation_outcome") == OperationTerminalCondition.REFUSED.value:
        return True
    for step in _EXECUTE_STEPS:
        taken = _result_object(value.get(step))
        if taken is not None and has_refusal(taken):
            return True
    if value.get("outcome") not in {"reply", "submitted"}:
        return False
    reply = _result_object(value.get("reply"))
    if reply is not None and _reply_contains_refusal(reply):
        return True
    document = _result_object(value.get("document"))
    if document is not None:
        return str(document.get("outcome")) == "refused"
    page = _result_object(value.get("page"))
    return page is not None and _page_contains_canonical_refusal(page)
