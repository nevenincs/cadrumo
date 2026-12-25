"""List and rank the registered operations an admitted session may use, a page at a time.

The session is shown the operations its scope and its surface keep, read from
the runtime. The person's own acts are never among them.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

from cadrumo.application.operations.definition_wording import served_operation_name
from cadrumo.application.operations.person_acts import operation_is_persons_act
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1
from cadrumo.application.operations.request_schema_wording import request_description_key
from cadrumo.core.i18n.render import lookup_translation
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import MAX_CONNECTION_EXCHANGE_TIMEOUT_SECONDS
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from .operation_contract_cache import OperationContractCache
from .operation_search import rank_operation_names, rank_operations
from .payload_signature import payload_signature
from .protocol_contract import SEARCH_PAGE_DEFAULT, refusal_code
from .runtime_admission import McpAdmission, require_exact_admitted_status
from .surfaces import McpSurface

SESSION_PROFILE_FIELD: Final = "profile_id"
"""The request field a session fills with its own profile when the agent leaves it out."""

_ONE_PROFILE_ADMISSIONS: Final = frozenset({McpAdmission.KEY, McpAdmission.DOOR, McpAdmission.ATTENDED})
"""The admissions that bind a connection to exactly one profile for as long as its session lasts."""

# An operation outside the connection's surface or the session's scope is simply not offered, and
# neither is a person's own act, which the runtime describes to no agent.
_NOT_OFFERED = frozenset(
    {
        AccessDenialCode.FRONTEND_DENIED.value,
        AccessDenialCode.OPERATION_DENIED.value,
        AccessDenialCode.PERSON_ACT_REQUIRED.value,
    }
)
# These refusals concern one operation, so the others are still worth listing.
_UNAVAILABLE_OPERATION = frozenset(
    {
        AccessDenialCode.OPERATION_UNAVAILABLE.value,
        AccessDenialCode.BACKEND_UNAVAILABLE.value,
        AccessDenialCode.PROVIDER_REQUIRED.value,
        AccessDenialCode.RESPONSE_AUTHORITY_REQUIRED.value,
        AccessDenialCode.TRANSACTION_AUTHORITY_REQUIRED.value,
        AccessDenialCode.FRESH_PASSWORD_REQUIRED.value,
        AccessDenialCode.ADMINISTRATION_DENIED.value,
        AccessDenialCode.DISCLOSURE_DENIED.value,
        AccessDenialCode.PERIOD_DENIED.value,
        RefusalCode.INVALID_FRAME.value,
    }
)
# Reading one contract is one exchange with the runtime, and an exchange cut short
# by its deadline closes the connection and the session it holds. A search's own
# budget is therefore checked between reads, and each read is bounded by itself.
_CONTRACT_READ_SECONDS = MAX_CONNECTION_EXCHANGE_TIMEOUT_SECONDS


def search_operations(
    client: FrontendClient,
    contracts: OperationContractCache,
    profile_id: UUID,
    args: dict[str, Any],
    deadline: float,
    surface: McpSurface,
    *,
    admission: McpAdmission,
    language: str,
) -> dict[str, Any]:
    """Return one page of the operations this exact session may describe on its surface, worded in ``language``.

    Without a query the page follows definition ID order and only the page's own
    contracts are read. With a query every contract in scope is needed to rank,
    so the ranked list is paged by position. Leaving an operation out here only
    spares a call the runtime refuses; the runtime holds the connection to its
    surface.
    """
    status = require_exact_admitted_status(client, profile_id=profile_id, admission=admission)
    family = args.get("family", "").strip()
    # Every act declared the person's is known by its id and not even asked about; one this
    # installation does not know is refused at its description and left out there.
    granted = sorted(
        item
        for item in status.effective_scope.operations
        if surface.admits(item) and not operation_is_persons_act(item, ephemeral_secret_required=False)
    )
    scope = [definition_id for definition_id in granted if _in_family(definition_id, family)]
    limit = args.get("limit", SEARCH_PAGE_DEFAULT)
    cursor = args.get("cursor")
    if args.get("query", "").strip():
        query = args["query"].strip()
        if query in scope or args.get("mode") == "names":
            ranked = (query,) if query in scope else rank_operation_names(query, scope)
            return _named_page(client, contracts, ranked, cursor, limit, deadline, admission, language)
        return _ranked_page(client, contracts, scope, args["query"], cursor, limit, deadline, admission, language)
    return _listed_page(client, contracts, scope, cursor, limit, deadline, admission, language)


def _in_family(definition_id: str, family: str) -> bool:
    return not family or definition_id == family or definition_id.startswith(f"{family}.")


def _named_page(
    client: FrontendClient,
    contracts: OperationContractCache,
    ranked: Sequence[str],
    cursor: str | None,
    limit: int,
    deadline: float,
    admission: McpAdmission,
    language: str,
) -> dict[str, Any]:
    """Read only this page's contracts; descriptions remain runtime-authorized."""
    offset = _offset(cursor)
    rows: list[OperationPublicDefinitionDescriptionV1] = []
    unavailable: list[dict[str, str]] = []
    examined = offset
    for definition_id in ranked[offset:]:
        if len(rows) >= limit or (examined > offset and time.monotonic() >= deadline):
            break
        description = _described(client, contracts, definition_id, unavailable)
        examined += 1
        if description is not None:
            rows.append(description)
    page = {**_found(rows, unavailable, admission, language), "search_mode": "names"}
    if examined < len(ranked):
        page["next_cursor"] = str(examined)
    return page


def _listing_candidates(scope: list[str], cursor: str | None) -> list[str]:
    """Admit a lexical listing cursor and retain only identifiers beyond it."""
    if cursor is not None and cursor.isdecimal():
        raise ValueError("cursor does not belong to an unranked listing")
    return [definition_id for definition_id in scope if cursor is None or definition_id > cursor]


def _listed_page(
    client: FrontendClient,
    contracts: OperationContractCache,
    scope: list[str],
    cursor: str | None,
    limit: int,
    deadline: float,
    admission: McpAdmission,
    language: str,
) -> dict[str, Any]:
    pending = _listing_candidates(scope, cursor)
    rows: list[OperationPublicDefinitionDescriptionV1] = []
    unavailable: list[dict[str, str]] = []
    examined = 0
    for definition_id in pending:
        # A late page ends early and resumes from the cache instead of failing.
        if len(rows) >= limit or (examined and time.monotonic() >= deadline):
            break
        description = _described(client, contracts, definition_id, unavailable)
        examined += 1
        if description is not None:
            rows.append(description)
    page = _found(rows, unavailable, admission, language)
    if examined < len(pending):
        page["next_cursor"] = pending[examined - 1]
    return page


def _ranked_page(
    client: FrontendClient,
    contracts: OperationContractCache,
    scope: list[str],
    query: str,
    cursor: str | None,
    limit: int,
    deadline: float,
    admission: McpAdmission,
    language: str,
) -> dict[str, Any]:
    offset = _offset(cursor)
    permitted: list[OperationPublicDefinitionDescriptionV1] = []
    unavailable: list[dict[str, str]] = []
    withheld = _read_missing(client, contracts, scope)
    for definition_id in scope:
        # Contracts already read stay cached, so a retry resumes where this stopped.
        if time.monotonic() >= deadline:
            raise RefusalError(RefusalCode.TIMEOUT)
        code = withheld.get(definition_id)
        if code is not None:
            if _offered_but_unavailable(code):
                unavailable.append({"definition_id": definition_id, "code": code})
            continue
        description = _described(client, contracts, definition_id, unavailable)
        if description is not None:
            permitted.append(description)
    ranked = rank_operations(query, permitted, language=language)
    page = _found(ranked[offset : offset + limit], unavailable, admission, language)
    if offset + limit < len(ranked):
        page["next_cursor"] = str(offset + limit)
    return page


def _read_missing(client: FrontendClient, contracts: OperationContractCache, scope: list[str]) -> dict[str, str]:
    """Read, in one exchange, every contract of the scope not yet remembered.

    The runtime describes those this session may see and withholds the rest
    with the reason one read of it would give; the descriptions are remembered
    as single reads are. One the process already holds is named by its digest
    and, when the runtime answers it unchanged for this session, is served
    without being sent again. Return the withheld reasons by definition.
    """
    missing = tuple(definition_id for definition_id in scope if contracts.remembered(client, definition_id) is None)
    if not missing:
        return {}
    held = contracts.held(client, missing)
    answered = client.describe_each(missing, deadline=time.monotonic() + _CONTRACT_READ_SECONDS, held=held)
    for description in answered.descriptions:
        contracts.remember(client, description)
    contracts.confirm(client, held, answered.unchanged)
    return {item.definition_id: item.code.value for item in answered.withheld}


def _offered_but_unavailable(code: str) -> bool:
    """Whether a withheld definition is listed as unavailable rather than simply not offered."""
    if code in _NOT_OFFERED:
        return False
    if code in _UNAVAILABLE_OPERATION:
        return True
    # A reason that concerns more than one definition refuses the read itself, never one definition.
    raise RefusalError(RefusalCode.INVALID_FRAME)


def _offset(cursor: str | None) -> int:
    if cursor is None:
        return 0
    if not (cursor.isascii() and cursor.isdecimal()):
        raise ValueError("cursor does not belong to a ranked search")
    return int(cursor)


def _described(
    client: FrontendClient,
    contracts: OperationContractCache,
    definition_id: str,
    unavailable: list[dict[str, str]],
) -> OperationPublicDefinitionDescriptionV1 | None:
    try:
        return contracts.description(client, definition_id, deadline=time.monotonic() + _CONTRACT_READ_SECONDS)
    except (FrontendRefusedError, RefusalError) as error:
        code = refusal_code(error)
        if code in _NOT_OFFERED:
            return None
        if code in _UNAVAILABLE_OPERATION:
            unavailable.append({"definition_id": definition_id, "code": code})
            return None
        raise


def fills_session_profile(admission: McpAdmission, description: OperationPublicDefinitionDescriptionV1) -> bool:
    """Whether a payload of this operation, on a session so admitted, takes its profile from the session.

    A key belongs to exactly one profile, and an attended connection is bound
    to the profile its person approved it for, so the session fills the
    request's own ``profile_id`` when the agent leaves it out. A different
    profile stays the runtime's to refuse. Typed operator input is not the registered
    request, so it is left as given.
    """
    properties = description.request_json_schema.get("properties")
    return (
        admission in _ONE_PROFILE_ADMISSIONS
        and description.contract.transient_financial_operand is None
        and isinstance(properties, dict)
        and SESSION_PROFILE_FIELD in properties
    )


def operation_signature(description: OperationPublicDefinitionDescriptionV1, *, admission: McpAdmission) -> str | None:
    """Write the operation's payload on one line for a session so admitted, or None for a typed operator input."""
    if description.contract.transient_financial_operand is not None:
        return None
    filled = fills_session_profile(admission, description)
    return payload_signature(description.request_json_schema, omit={SESSION_PROFILE_FIELD} if filled else ())


def operation_summary(
    description: OperationPublicDefinitionDescriptionV1, *, admission: McpAdmission, language: str
) -> dict[str, Any]:
    """Summarize one operation as a search row: what it is, and the facts that tell it from its neighbours.

    A row is small so that a page of them is cheap to read. ``name`` is what a
    person reads for the operation, in ``language``. The members that
    carry a contract's own value keep the contract's name for it. ``required``
    names the payload's own fields a call must give, as ``describe`` shows the
    request schema to this session, and ``signature`` writes the whole payload
    on one line. An operation that takes a typed operator input in place of its
    registered request has no signature. The whole contract and the request
    schema are what ``describe`` returns.
    """
    contract = description.contract
    row: dict[str, Any] = {"definition_id": contract.definition_id}
    name = served_operation_name(contract.definition_id, language=language)
    if name is not None:
        row["name"] = name
    purpose = _first_paragraph(
        lookup_translation(request_description_key(contract.definition_id, "summary"), locale=language)
    )
    if purpose:
        row["description"] = purpose
    row["subject_kind"] = contract.subject_reference.kind.value
    row["permitted_effects"] = sorted(effect.value for effect in contract.permitted_effects)
    row["interaction_kinds"] = sorted(kind.value for kind in contract.interaction_kinds)
    row["ephemeral_secret_required"] = contract.ephemeral_secret_required
    required = description.request_json_schema.get("required")
    filled = fills_session_profile(admission, description)
    row["required"] = (
        [name for name in required if isinstance(name, str) and not (filled and name == SESSION_PROFILE_FIELD)]
        if isinstance(required, list)
        else []
    )
    signature = operation_signature(description, admission=admission)
    if signature is not None:
        row["signature"] = signature
    return row


def _first_paragraph(text: object) -> str:
    """Return the opening paragraph of a request's own description as one line, or nothing where it has none."""
    if not isinstance(text, str):
        return ""
    return " ".join(text.strip().split("\n\n", 1)[0].split())


def _found(
    descriptions: Sequence[OperationPublicDefinitionDescriptionV1],
    unavailable: list[dict[str, str]],
    admission: McpAdmission,
    language: str,
) -> dict[str, Any]:
    page: dict[str, Any] = {
        "outcome": "found",
        "operations": [
            operation_summary(description, admission=admission, language=language) for description in descriptions
        ],
    }
    if unavailable:
        page["unavailable"] = unavailable
    return page
