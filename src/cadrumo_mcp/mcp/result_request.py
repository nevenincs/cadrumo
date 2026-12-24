"""Complete a settled-result request from the operation identity alone, and read why a stopped operation stopped."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import uuid4

from pydantic import JsonValue, ValidationError

from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
    OperationResultProjectionRefusalCode,
    OperationResultProjectionRefusalV1,
    OperationResultProjectionRequestV1,
)
from cadrumo.core.errors.error_codes import get_registered_error_code_by_code
from cadrumo.core.errors.hierarchy import InternalInvariantError
from cadrumo.core.i18n.render import UnmatchedPlaceholderError, tr
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.operation_access import OperationObserve, OperationObserved
from cadrumo_client.contracts.projection_pages import ProjectionPage
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from .operation_contract_cache import OperationContractCache
from .protocol_contract import parse_model
from .served_words import McpNotice, notice

_RUNTIME_SUPPLIED = ("terminal_revision", "definition_contract_digest", "result_schema")


def resolve_result_request(
    client: FrontendClient,
    contracts: OperationContractCache,
    value: dict[str, Any],
    deadline: float,
    *,
    observed: OperationObserved | None = None,
) -> tuple[OperationResultProjectionRequestV1, OperationPublicProjectionV1 | None]:
    """Parse a result request, reading any identifying value the caller left out.

    A caller that names the operation only gets the terminal revision from the
    operation's current observation, and the contract digest and result schema
    from its current contract. Values the caller supplies are never replaced;
    the runtime still checks each of them. ``observed`` is that observation
    when the caller has just read it, so it is not read a second time.

    The operation's projection comes back beside the request whenever an
    observation was read or given, so the caller can say how the operation
    ended; it is ``None`` when the caller supplied every runtime value and no
    observation was given.
    """
    if "operation_id" not in value or all(key in value for key in _RUNTIME_SUPPLIED):
        return parse_model(OperationResultProjectionRequestV1, value), _given_projection(observed)
    request = parse_model(
        OperationObservationRequestV1, {"operation_id": value["operation_id"], "after_cursor": 0, "page_limit": 1}
    )
    reply = (
        observed
        if observed is not None
        else client.operation(
            OperationObserve(
                request_id=uuid4(), profile_id=client.profile_id, session_id=client.session_id, observation=request
            ),
            deadline=deadline,
        )
    )
    if not isinstance(reply, OperationObserved):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    observation = reply.observation
    if not isinstance(observation, OperationObservationSuccessV1):
        raise FrontendRefusedError(observation.code.value)
    projection = observation.projection
    if projection.operation_id != request.operation_id:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    contract = contracts.description(
        client,
        projection.definition_id,
        deadline=deadline,
        digest=projection.definition_contract.definition_contract_digest,
    ).contract
    supplied: dict[str, Any] = {
        "terminal_revision": projection.revision,
        "definition_contract_digest": contract.definition_contract_digest,
    }
    if "result_schema" not in value:
        if contract.result_schema is None:
            raise FrontendRefusedError(OperationResultProjectionRefusalCode.RESULT_PROJECTION_UNAVAILABLE.value)
        supplied["result_schema"] = contract.result_schema.model_dump(mode="json")
    return parse_model(OperationResultProjectionRequestV1, supplied | value), projection


def _given_projection(observed: OperationObserved | None) -> OperationPublicProjectionV1 | None:
    """Return the projection of a successful observation a caller gave, or ``None``."""
    if observed is None or not isinstance(observed.observation, OperationObservationSuccessV1):
        return None
    return observed.observation.projection


def stopped_operation_code(document: dict[str, JsonValue]) -> str | None:
    """Return the closed refusal token of a refused result read, or ``None`` when the read was not refused.

    The token is the document's own registered result-projection refusal, for
    example ``operation_not_successful``, lifted beside it so a caller reads
    the refusal and its recovery from one level. A document whose code is not
    a registered token names none.
    """
    if document.get("outcome") != "refused":
        return None
    code = document.get("code")
    if not isinstance(code, str):
        return None
    try:
        return OperationResultProjectionRefusalCode(code).value
    except ValueError:
        return None


def is_stale_revision(document: dict[str, JsonValue]) -> bool:
    """Say whether a result read was refused because the operation is past the revision it named."""
    return stopped_operation_code(document) == OperationResultProjectionRefusalCode.STALE_OPERATION_REVISION.value


def is_stale_revision_page(page: ProjectionPage) -> bool:
    """Say whether a whole one-page result document is that same refusal."""
    encoded = page.decode()
    if page.offset or len(encoded) != page.total_bytes:
        return False
    try:
        document = json.loads(encoded)
    except ValueError:
        return False
    return isinstance(document, dict) and is_stale_revision(document)


def still_running_document() -> dict[str, JsonValue]:
    """The refusal of a result read of an operation that has not settled, as the runtime itself words it."""
    refusal = OperationResultProjectionRefusalV1(
        code=OperationResultProjectionRefusalCode.OPERATION_NOT_TERMINAL, requested_version=1, diagnostic_ref=None
    )
    return cast(dict[str, JsonValue], refusal.model_dump(mode="json"))


def released_refusal_words(refusal_code: str, language: str) -> str | None:
    """Word a refusal whose result read released a document of its own, from the refusal's registered code.

    That document holds only facts, such as the accounts an import can name,
    and its read succeeds, so without the sentence the reply reads as a
    result that found nothing. A code registered nowhere, or one whose
    sentence names a value only the refusal's own record holds, words nothing.
    """
    try:
        words = tr(get_registered_error_code_by_code(refusal_code).message_key, locale=language)
    except (InternalInvariantError, UnmatchedPlaceholderError):
        return None
    return None if "{" in words else words


def document_with_refusal_words(
    document: dict[str, JsonValue], detail: JsonValue, operation_ids: tuple[str, ...]
) -> dict[str, JsonValue]:
    """Return a stopped operation's document carrying the sentence its detail recorded, in its language.

    The document alone says only that the operation was not successful, so a
    caller that reads no further learns why from it too. The recorded sentence
    is the one a person reads, which names no operation; the document's adds
    the ``operation_ids`` that carry out the recovery.
    """
    if not isinstance(detail, dict):
        return document
    words, language = detail.get("refusal_words"), detail.get("refusal_words_language")
    if not isinstance(words, str) or not isinstance(language, str):
        return document
    if operation_ids:
        recovered_by = notice(McpNotice.REFUSAL_RECOVERED_BY, language, operations=", ".join(operation_ids))
        words = f"{words} {recovered_by}"
    return {**document, "refusal_words": words, "refusal_words_language": language}


def stopped_operation_detail(
    client: FrontendClient,
    request: OperationResultProjectionRequestV1,
    document: dict[str, JsonValue],
    deadline: float,
) -> JsonValue:
    """Return the recorded detail of a refused or failed operation, or ``None`` when there is none to give.

    Such an operation has no result, so its result read says only that it was
    not successful. What it recorded about why (the registered code, the
    message key, the scrubbed context and any typed verdict) is read with the
    same settled-result read under the detail's own schema, which is how the
    command line reads it for the error it prints. An operation that recorded
    none, or a session that may not read it, leaves the code its observation
    already carries.
    """
    if (
        document.get("outcome") != "refused"
        or document.get("code") != OperationResultProjectionRefusalCode.OPERATION_NOT_SUCCESSFUL.value
    ):
        return None
    # Imported on use so that serving the other tools loads none of it.
    from cadrumo.application.operations.error_detail import operation_error_detail_schema

    schema = operation_error_detail_schema()
    if request.result_schema == schema:
        return None
    try:
        detail = client.read_result_document(request.model_copy(update={"result_schema": schema}), deadline=deadline)
    except (FrontendRefusedError, RefusalError):
        return None
    return detail.get("projection") if detail.get("outcome") == "success" else None


def stopped_operation_recovery(detail: JsonValue) -> tuple[str, tuple[str, ...]] | None:
    """Return the action a stopped operation's verdict names as its recovery and the operations that submit it.

    It is the same action the command line prints with the error, lifted out of
    the verdict's text so a caller reads one typed identifier. The registered
    operations beside it are what a caller without a command line executes; an
    action no registered operation carries out names none.
    """
    from cadrumo.application.operations.error_detail import OperationErrorDetailV1

    if not isinstance(detail, dict):
        return None
    try:
        verdict = OperationErrorDetailV1.model_validate_json(json.dumps(detail)).precondition_verdict()
    except ValidationError:
        return None
    if verdict is None or verdict.action is None:
        return None
    return verdict.action.action_id, verdict.target_operation_ids


_VERDICT_FIELDS = frozenset({"failed_condition_id", "evidence", "conditionality"})
"""The members every published precondition verdict carries, by which the walk recognises one."""


def published_recovery_actions(document: dict[str, JsonValue]) -> tuple[str, ...]:
    """Return the recovery actions the verdicts of a succeeded result name, in document order, each once.

    A succeeded operation can still carry verdicts inside its result, such as
    a batch that refused some of its items. Each object of the published projection that reads
    as a precondition verdict counts; any other value names nothing.
    """
    if document.get("outcome") != "success":
        return ()
    found: list[str] = []

    _collect_recovery_actions(document.get("projection"), found)
    return tuple(dict.fromkeys(found))


def _collect_recovery_actions(value: JsonValue, found: list[str]) -> None:
    """Collect the first verdict action at each depth-first projection node."""
    from cadrumo.application.operator_actions.projection import PreconditionVerdictSnapshot

    if isinstance(value, dict):
        if set(value) >= _VERDICT_FIELDS:
            try:
                verdict = PreconditionVerdictSnapshot.model_validate_json(json.dumps(value))
            except ValidationError:
                verdict = None
            if verdict is not None and verdict.action_id is not None:
                found.append(verdict.action_id)
                return
        for member in value.values():
            _collect_recovery_actions(member, found)
    elif isinstance(value, list):
        for member in value:
            _collect_recovery_actions(member, found)
