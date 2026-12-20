"""A one-shot read says its result is kept only briefly, and a later read of a forgotten one is refused with that reason."""

from __future__ import annotations

from typing import Any, cast, override
from uuid import uuid4

import pytest
from pydantic import JsonValue

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.operations.frontend_requests import OperationResultProjectionRequestV1
from cadrumo.core.operations import OperationDurability
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.projection_pages import ProjectionPage, ProjectionPageRequest
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ..runtime_adapter import RuntimeMcpAdapter
from ..served_words import McpNotice, notice
from .test_result_page_tool import ObservedClient, _settled_request, auth_registry, observed_operation_id

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


class _DurabilityClient(ObservedClient):
    """A lease whose runtime observes the settled operation under a contract of the given durability."""

    def __init__(self, profile_id: Any, durability: OperationDurability) -> None:
        super().__init__(profile_id, auth_registry())
        self.durability = durability

    @override
    def _settled(self) -> Any:
        settled = super()._settled()
        contract = settled.projection.definition_contract.model_copy(update={"durability": self.durability})
        projection = settled.projection.model_copy(update={"definition_contract": contract})
        return settled.model_copy(update={"projection": projection})


class _UnavailableClient(ObservedClient):
    """A lease whose runtime no longer holds the operation: every read of it is refused as unavailable."""

    def __init__(self, profile_id: Any) -> None:
        super().__init__(profile_id, auth_registry())

    @override
    def operation(self, request: Any, *, deadline: float) -> Any:
        raise FrontendRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE.value)

    @override
    def read_result_document(
        self, result: OperationResultProjectionRequestV1, *, deadline: float
    ) -> dict[str, JsonValue]:
        raise FrontendRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE.value)

    @override
    def read_result_page(
        self, result: OperationResultProjectionRequestV1, page: ProjectionPageRequest, *, deadline: float
    ) -> ProjectionPage:
        raise FrontendRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE.value)


async def _result_of(durability: OperationDurability) -> dict[str, Any]:
    profile_id = uuid4()
    client = _DurabilityClient(profile_id, durability)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    complete = _settled_request(client.registry).model_dump(mode="json")
    try:
        return await adapter.call("result", {"result": complete})
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_the_result_of_a_one_shot_read_says_it_is_kept_only_briefly() -> None:
    reply = await _result_of(OperationDurability.EPHEMERAL)

    assert "result_retained" not in reply
    assert reply["result_note"] == notice(McpNotice.RESULT_KEPT_BRIEFLY, "en")
    assert reply["operation_outcome"] == "succeeded"


@pytest.mark.anyio
@pytest.mark.parametrize("durability", [OperationDurability.RECORDED, OperationDurability.RESUMABLE])
async def test_the_result_of_a_kept_operation_says_nothing_about_retention(durability: OperationDurability) -> None:
    reply = await _result_of(durability)

    assert "result_retained" not in reply and "result_note" not in reply
    assert reply["operation_outcome"] == "succeeded"


async def _called(client: ObservedClient, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        return await adapter.call(tool, arguments)
    finally:
        await adapter.close()


_OPERATION = observed_operation_id()
_RESULT_READS = [
    ("result", {"result": {"operation_id": _OPERATION}}),
    ("observe", {"observation": {"operation_id": _OPERATION, "after_cursor": 0, "page_limit": 8}}),
]


@pytest.mark.anyio
@pytest.mark.parametrize(("tool", "arguments"), _RESULT_READS)
async def test_a_later_read_of_a_forgotten_operation_is_refused_with_the_reason_it_is_no_longer_held(
    tool: str, arguments: dict[str, Any]
) -> None:
    refused = await _called(_UnavailableClient(uuid4()), tool, arguments)

    assert refused["outcome"] == "refused" and refused["code"] == AccessDenialCode.OPERATION_UNAVAILABLE.value
    assert refused["remedy"] == notice(McpNotice.RESULT_NO_LONGER_HELD, "en")


@pytest.mark.anyio
async def test_a_result_page_of_a_forgotten_operation_is_refused_with_the_reason_it_is_no_longer_held() -> None:
    client = _UnavailableClient(uuid4())
    complete = _settled_request(client.registry).model_dump(mode="json")
    page = ProjectionPageRequest().model_dump(mode="json")

    refused = await _called(client, "result_page", {"result": complete, "page": page})

    assert refused["code"] == AccessDenialCode.OPERATION_UNAVAILABLE.value
    assert refused["remedy"] == notice(McpNotice.RESULT_NO_LONGER_HELD, "en")


@pytest.mark.anyio
async def test_another_tool_refused_as_unavailable_is_not_told_its_result_was_forgotten() -> None:
    client = _UnavailableClient(uuid4())

    refused = await _called(
        client, "execute", {"definition_id": AUTH_READ_OPERATION_DEFINITION_ID, "payload": {"kind": "status"}}
    )

    assert refused["outcome"] == "refused"
    assert refused.get("remedy") != notice(McpNotice.RESULT_NO_LONGER_HELD, "en")


def test_the_two_notices_are_worded_as_a_detail_and_a_remedy() -> None:
    assert notice(McpNotice.RESULT_KEPT_BRIEFLY, "en")[0].islower()
    assert notice(McpNotice.RESULT_NO_LONGER_HELD, "en")[0].isupper()
