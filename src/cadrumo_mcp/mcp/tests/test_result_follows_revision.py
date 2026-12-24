"""A result read of an operation that is finishing follows it instead of answering a stale revision."""

from __future__ import annotations

from typing import Any, cast, override
from uuid import uuid4

import pytest
from pydantic import JsonValue

from cadrumo.application.operations.frontend_requests import (
    OperationObservationSuccessV1,
    OperationResultProjectionRefusalCode,
    OperationResultProjectionRefusalV1,
    OperationResultProjectionRequestV1,
)
from cadrumo.core.operations import OperationLifecycle
from cadrumo_client.contracts.projection_pages import (
    ProjectionPage,
    ProjectionPageRequest,
    encode_projection_document,
    project_encoded_page,
)
from cadrumo_client.transport.frontend_client import FrontendClient

from ..runtime_adapter import RuntimeMcpAdapter
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_SETTLED_REVISION = 4


class _FinishingClient(ObservedClient):
    """A runtime whose operation settles between its first observation and the read that follows it."""

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = super()._settled()
        if len(self.observations) > 1:
            return settled
        finishing = settled.projection.model_copy(
            update={
                "revision": _SETTLED_REVISION - 1,
                "lifecycle": OperationLifecycle.SETTLING,
                "terminal_condition": None,
                "result_ref": None,
            }
        )
        return OperationObservationSuccessV1(projection=finishing, event_page=settled.event_page)

    def _document(self, result: OperationResultProjectionRequestV1) -> dict[str, JsonValue]:
        if result.terminal_revision == _SETTLED_REVISION:
            return {"outcome": "success", "projection": {"read": True}}
        refusal = OperationResultProjectionRefusalV1(
            code=OperationResultProjectionRefusalCode.STALE_OPERATION_REVISION, requested_version=1, diagnostic_ref=None
        )
        return cast(dict[str, JsonValue], refusal.model_dump(mode="json"))

    @override
    def read_result_document(
        self, result: OperationResultProjectionRequestV1, *, deadline: float
    ) -> dict[str, JsonValue]:
        self.document_requests.append(result)
        return self._document(result)

    @override
    def read_result_page(
        self, result: OperationResultProjectionRequestV1, page: ProjectionPageRequest, *, deadline: float
    ) -> ProjectionPage:
        return project_encoded_page(encode_projection_document(self._document(result)), page)


class _NeverSettledClient(_FinishingClient):
    """A runtime whose every observation still finds the operation finishing, at a revision its reads have passed."""

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = ObservedClient._settled(self)
        finishing = settled.projection.model_copy(
            update={
                "revision": len(self.observations),
                "lifecycle": OperationLifecycle.SETTLING,
                "terminal_condition": None,
                "result_ref": None,
            }
        )
        return OperationObservationSuccessV1(projection=finishing, event_page=settled.event_page)

    @override
    def _document(self, result: OperationResultProjectionRequestV1) -> dict[str, JsonValue]:
        refusal = OperationResultProjectionRefusalV1(
            code=OperationResultProjectionRefusalCode.STALE_OPERATION_REVISION, requested_version=1, diagnostic_ref=None
        )
        return cast(dict[str, JsonValue], refusal.model_dump(mode="json"))


async def _call(client: _FinishingClient, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        return await adapter.call(tool, arguments)
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_a_result_read_as_the_operation_settles_answers_its_result() -> None:
    client = _FinishingClient(uuid4(), auth_registry())

    reply = await _call(client, "result", {"result": {"operation_id": observed_operation_id()}})

    assert reply["document"] == {"outcome": "success", "projection": {"read": True}}
    assert reply["operation_outcome"] == "succeeded"
    assert [read.terminal_revision for read in client.document_requests] == [_SETTLED_REVISION - 1, _SETTLED_REVISION]


@pytest.mark.anyio
async def test_a_result_page_read_as_the_operation_settles_answers_its_page() -> None:
    client = _FinishingClient(uuid4(), auth_registry())

    reply = await _call(
        client,
        "result_page",
        {
            "result": {"operation_id": observed_operation_id()},
            "page": ProjectionPageRequest().model_dump(mode="json"),
        },
    )

    assert b'"read":true' in ProjectionPage.model_validate(reply["page"]).decode()


@pytest.mark.anyio
async def test_a_revision_the_caller_names_itself_is_never_replaced() -> None:
    client = _FinishingClient(uuid4(), auth_registry())

    reply = await _call(
        client,
        "result",
        {"result": {"operation_id": observed_operation_id(), "terminal_revision": _SETTLED_REVISION - 1}},
    )

    assert reply["code"] == "stale_operation_revision"
    assert len(client.document_requests) == 1


@pytest.mark.anyio
async def test_a_result_of_an_operation_that_goes_on_finishing_says_it_is_settling_never_that_it_is_stale() -> None:
    client = _NeverSettledClient(uuid4(), auth_registry())

    reply = await _call(client, "result", {"result": {"operation_id": observed_operation_id()}})

    assert (reply["code"], reply["lifecycle"]) == ("operation_not_terminal", "settling")
    assert reply["document"]["code"] == "operation_not_terminal"
    assert "operation_outcome" not in reply


@pytest.mark.anyio
async def test_a_result_page_of_an_operation_that_goes_on_finishing_is_never_refused_as_stale() -> None:
    client = _NeverSettledClient(uuid4(), auth_registry())

    reply = await _call(
        client,
        "result_page",
        {
            "result": {"operation_id": observed_operation_id()},
            "page": ProjectionPageRequest().model_dump(mode="json"),
        },
    )

    decoded = ProjectionPage.model_validate(reply["page"]).decode()
    assert b"operation_not_terminal" in decoded and b"stale" not in decoded
