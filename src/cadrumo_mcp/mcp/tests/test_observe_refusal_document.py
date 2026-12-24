"""An observation of an operation refused with a declared refusal document carries that document.

A refused operation's observation names only its refusal code; the messages
that say why are in the refusal document the result read releases. An agent
that observes rather than waits gets that document as completion in the same
reply. The runtime here is a lease over the real ledger add contract, whose
refusal detail code is its validation refusal; the observe handler, the result
read and the guidance under test are the server's own.
"""

from __future__ import annotations

from typing import Any, NoReturn, cast, override
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from cadrumo.application.ledger.add_operation import build_ledger_add_definition, build_ledger_add_registration
from cadrumo.application.ledger.ledger_add_contracts import (
    LEDGER_ADD_OPERATION_DEFINITION_ID,
    LEDGER_ADD_VALIDATION_REFUSAL_CODE,
)
from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
    OperationResultProjectionRequestV1,
)
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.errors.error_codes import get_registered_error_code_by_code
from cadrumo.core.i18n.render import output_language, tr
from cadrumo.core.operations import OperationTerminalCondition
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ..operation_guidance import operation_guidance
from ..protocol_contract import UNKNOWN_OUTCOME_MEMBER
from ..runtime_adapter import RuntimeMcpAdapter
from ..server import build_server
from .session import connected_server_and_client_session
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_UNDECLARED_CODE = "REFUSED_LEDGER_ADD_SOMETHING_ELSE"
_REFUSAL_DOCUMENT: dict[str, JsonValue] = {
    "outcome": "success",
    "projection": {
        "outcome": "refused",
        "refusal": {"code": LEDGER_ADD_VALIDATION_REFUSAL_CODE, "messages": ["amount: must not be zero"]},
    },
}


def _unused_ports(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("contract description must not construct executor ports")


def _ledger_add_registry() -> OperationRegistry:
    """The ledger add contract beside the settled read the observed lease is built on."""
    settled = auth_registry()
    definition = build_ledger_add_definition(_unused_ports, _unused_ports, _unused_ports)
    return OperationRegistry(
        definitions=(*settled.definitions, definition),
        public_registrations=(*settled.public_registrations, build_ledger_add_registration(definition)),
    )


class _RefusedClient(ObservedClient):
    """A lease whose runtime observes one ledger add settled refused under the code a test names."""

    def __init__(self, profile_id: UUID, *, refusal_ref: str, read_fails: bool = False) -> None:
        super().__init__(profile_id, _ledger_add_registry())
        self.document = _REFUSAL_DOCUMENT
        self.refusal_ref = refusal_ref
        self.read_fails = read_fails

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = super()._settled()
        contract = self.registry.lookup_public_contract(LEDGER_ADD_OPERATION_DEFINITION_ID)
        projection = OperationPublicProjectionV1.model_validate(
            settled.projection.model_dump()
            | {
                "definition_id": LEDGER_ADD_OPERATION_DEFINITION_ID,
                "definition_contract": contract,
                "close_policy": contract.close_policy,
                "cancellation": contract.cancellation,
                "terminal_condition": OperationTerminalCondition.REFUSED,
                "result_ref": None,
                "refusal_ref": self.refusal_ref,
            }
        )
        return OperationObservationSuccessV1(projection=projection, event_page=settled.event_page)

    @override
    def read_result_document(
        self, result: OperationResultProjectionRequestV1, *, deadline: float
    ) -> dict[str, JsonValue]:
        if self.read_fails:
            self.document_requests.append(result)
            raise FrontendRefusedError("disclosure_denied")
        return super().read_result_document(result, deadline=deadline)


async def _observe(client: _RefusedClient, *, compact: bool = False) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    """Observe the operation, then read its result, through the real server; return both documents."""
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    request = OperationObservationRequestV1(operation_id=observed_operation_id(), after_cursor=0, page_limit=1)
    arguments: dict[str, object] = {"observation": request.model_dump(mode="json")}
    if compact:
        arguments["compact"] = True
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            observed = await sdk.call_tool("observe", arguments)
            result = await sdk.call_tool("result", {"result": {"operation_id": observed_operation_id()}})
    finally:
        await adapter.close()
    assert observed.structured_content is not None and result.structured_content is not None
    return observed.is_error is True, observed.structured_content, result.structured_content


@pytest.mark.anyio
@pytest.mark.parametrize("compact", [False, True], ids=["full", "compact"])
async def test_a_declared_refusal_is_observed_with_its_refusal_document_and_no_further_read(compact: bool) -> None:
    client = _RefusedClient(uuid4(), refusal_ref=LEDGER_ADD_VALIDATION_REFUSAL_CODE)

    is_error, observed, result = await _observe(client, compact=compact)

    # The read of the refusal document succeeds; the operation it reads was refused, so the call is an error.
    assert observed["outcome"] == "reply" and is_error is True
    projection = observed["reply"]["observation"]["projection"]
    assert projection["terminal_condition"] == "refused"
    assert projection["refusal_ref"] == LEDGER_ADD_VALIDATION_REFUSAL_CODE
    assert (
        observed["completion"]
        == result
        == {
            "outcome": "reply",
            "document": _REFUSAL_DOCUMENT,
            "operation_outcome": "refused",
            "refusal_code": LEDGER_ADD_VALIDATION_REFUSAL_CODE,
            "refusal_words": tr(
                get_registered_error_code_by_code(LEDGER_ADD_VALIDATION_REFUSAL_CODE).message_key,
                locale=output_language(),
            ),
            "refusal_words_language": output_language(),
        }
    )
    assert "next_call" not in observed and UNKNOWN_OUTCOME_MEMBER not in observed
    assert len(client.document_requests) == 2


@pytest.mark.anyio
async def test_a_refusal_the_contract_declares_no_document_for_reads_nothing_more() -> None:
    client = _RefusedClient(uuid4(), refusal_ref=_UNDECLARED_CODE)

    _is_error, observed, _result = await _observe(client)

    assert "completion" not in observed
    assert observed["next_call"]["tool"] == "result"
    # Only the explicit result call read a document.
    assert len(client.document_requests) == 1


@pytest.mark.anyio
async def test_a_lost_refusal_document_read_leaves_the_observation_pointing_at_result() -> None:
    client = _RefusedClient(uuid4(), refusal_ref=LEDGER_ADD_VALIDATION_REFUSAL_CODE, read_fails=True)

    _is_error, observed, _result = await _observe(client)

    assert "completion" not in observed and UNKNOWN_OUTCOME_MEMBER not in observed
    assert observed["next_call"]["tool"] == "result"
    assert observed["reply"]["observation"]["projection"]["terminal_condition"] == "refused"


def test_an_observed_completion_needs_no_next_call_and_an_unread_one_keeps_it() -> None:
    projection = {"operation_id": "o", "lifecycle": "terminal", "pending_interaction": {"disposition": "none"}}
    observed: dict[str, Any] = {
        "outcome": "reply",
        "reply": {"observation": {"outcome": "success", "projection": projection}},
    }

    assert operation_guidance("observe", observed)["next_call"]["tool"] == "result"
    completed = {**observed, "completion": {"outcome": "reply", "document": {"outcome": "success"}}}
    assert "next_call" not in operation_guidance("observe", completed)
    unread = {**observed, "completion": {"outcome": "unresolved", "code": "connection_closed"}}
    assert operation_guidance("observe", unread)["next_call"]["tool"] == "result"
