"""A list result read with ``view=brief`` serves the declared fields of each row and says what it is."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, cast, override
from uuid import uuid4

import pytest
from pydantic import BaseModel, JsonValue

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.invoices.catalogue_read_operation import InvoiceListProjection
from cadrumo.application.ledger.list_operation import LedgerListProjection
from cadrumo.application.operations.contract_manifest import (
    OperationContractManifestEntryV1,
    load_operation_contract_manifest,
)
from cadrumo.application.operations.frontend_requests import OperationObservationSuccessV1, OperationSubmissionReceiptV1
from cadrumo.application.operations.registry_schema_validation import strict_model_json_schema
from cadrumo.application.operations.schema_identity import OperationSchemaIdentityV1
from cadrumo.core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from cadrumo.core.hashing import sha256_hex
from cadrumo.core.operations import OperationLifecycle
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo_client.contracts.operation_access import OperationObserve, OperationRan, OperationRun
from cadrumo_client.contracts.projection_pages import ProjectionPage
from cadrumo_client.transport.frontend_client import FrontendClient

from ..brief_rows import AUTOMATIC_BRIEF_ROWS, BRIEF_ROWS, EFFECT_FIELDS, brief_operations, brief_view
from ..protocol_contract import mcp_tool_catalogue
from ..runtime_adapter import RuntimeMcpAdapter
from ..served_words import McpNotice, notice
from ..server import build_server
from .notices import profile_view_storing_no_language
from .session import connected_server_and_client_session
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_RESULT_MODELS: dict[str, type[BaseModel]] = {
    "ledger.invoice.list": InvoiceListProjection,
    "ledger.list": LedgerListProjection,
}
"""The public result model behind each brief view; the manifest's fingerprint proves the pairing."""

_DAY = f"{filing_year_envelope().horizon}-02-03"

_INVOICE: dict[str, JsonValue] = {
    "invoice_id": sha256_hex(b"brief-invoice"),
    "kind": "issued",
    "invoice_number": "S-1",
    "issued_at": _DAY,
    "counterparty_name": "Cliente sintético",
    "base_total": {"decimal": "100.00"},
    "base_total_eur": {"decimal": "100.00"},
    "iva_total_eur": {"decimal": "21.00"},
    "grand_total_eur": {"decimal": "121.00"},
    "currency": "EUR",
    "invoice_class": "ORDINARIA",
    "rectification_method": None,
    "rectification_direction": None,
    "notes": "only in the whole row",
}
_MOVEMENT: dict[str, JsonValue] = {
    "transaction_id": sha256_hex(b"brief-movement"),
    "date": _DAY,
    "amount": "12.50",
    "currency": "EUR",
    "direction": "OUTFLOW",
    "counterparty": "Proveedor sintético",
    "description": "Compra",
    "business_classification": "BUSINESS",
    "invoice_id": None,
    "notes": "only in the whole row",
}


def _entries() -> Mapping[str, OperationContractManifestEntryV1]:
    return load_operation_contract_manifest().entries


def _document(*items: dict[str, JsonValue], next_cursor: str | None = "after") -> dict[str, JsonValue]:
    return {
        "outcome": "success",
        "definition_contract_digest": "0" * 64,
        "result_projection_version": 1,
        "result_schema": {"schema_id": "x"},
        "projection": {"profile_id": "p", "items": list(items), "next_cursor": next_cursor},
    }


def _movement_row(**changes: JsonValue) -> dict[str, JsonValue]:
    return {"transaction": {**_MOVEMENT, **changes}, "review_status": "pending", "group_label": None}


def _node(schema: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
    """Follow ``path`` through a model's JSON schema; a renamed field on it is a ``KeyError``."""
    definitions = schema.get("$defs", {})

    def resolved(node: dict[str, Any]) -> dict[str, Any]:
        return resolved(definitions[node["$ref"].rpartition("/")[2]]) if "$ref" in node else node

    node = resolved(resolved(schema["properties"]["items"])["items"])
    for name in path:
        node = resolved(node["properties"][name])
    return node


def test_every_declared_field_is_one_of_the_registered_result_row() -> None:
    assert set(BRIEF_ROWS) == set(_RESULT_MODELS)
    for definition_id, brief in BRIEF_ROWS.items():
        declared = _entries()[definition_id].contract.result_schema
        assert declared is not None
        model = _RESULT_MODELS[definition_id]
        assert (
            OperationSchemaIdentityV1.from_model(
                schema_id=declared.schema_id, schema_version=declared.schema_version, model_type=model
            )
            == declared
        )
        schema = strict_model_json_schema(model)
        for path in (*brief.fields, *(EFFECT_FIELDS if brief.corrects else ())):
            assert _node(schema, tuple(path.split("."))), (definition_id, path)
        served = [path.rpartition(".")[2] for path in brief.fields]
        assert len(set(served)) == len(served) and set(brief.cut) <= set(served)


def test_every_operation_the_view_names_for_one_row_takes_the_named_field() -> None:
    for brief in BRIEF_ROWS.values():
        requested = _entries()[brief.row_operation].request_json_schema["properties"]
        assert isinstance(requested, dict) and brief.row_field in requested


class _ListClient(ObservedClient):
    """A lease whose runtime observes one settled operation of a registered contract and releases one document."""

    def __init__(self, definition_id: str, document: dict[str, JsonValue]) -> None:
        super().__init__(uuid4(), auth_registry())
        self.entry = _entries()[definition_id]
        self.document = document

    @override
    def describe(self, definition_id: str, *, deadline: float) -> Any:
        assert definition_id == self.entry.contract.definition_id
        return self.entry.description

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = super()._settled()
        contract = self.entry.contract
        projection = settled.projection.model_copy(
            update={"definition_id": contract.definition_id, "definition_contract": contract}
        )
        return settled.model_copy(update={"projection": projection})


async def _read(
    definition_id: str, document: dict[str, JsonValue], tool: str = "result", **arguments: object
) -> dict[str, Any]:
    client = _ListClient(definition_id, document)
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool(tool, {"result": {"operation_id": observed_operation_id()}, **arguments})
    finally:
        await adapter.close()
    assert called.structured_content is not None
    return called.structured_content


@pytest.mark.anyio
async def test_a_brief_invoice_page_keeps_the_declared_fields_and_says_how_to_read_the_rest() -> None:
    unconverted = {**_INVOICE, "currency": "USD", "base_total_eur": None}
    whole = _document(_INVOICE, unconverted)

    reply = await _read("ledger.invoice.list", whole, view="brief")

    first, second = reply["document"]["projection"]["items"]
    assert first == {name: _INVOICE[name] for name in BRIEF_ROWS["ledger.invoice.list"].fields}
    # An amount with no stored rate stays null; it is not left out and not zero.
    assert second["base_total_eur"] is None and second["currency"] == "USD"
    assert reply["document"] == {
        "outcome": "success",
        "projection": {"profile_id": "p", "items": [first, second], "next_cursor": "after"},
    }
    view = reply["view"]
    assert (view["name"], view["rows_summable"]) == ("brief", False)
    assert view["one_row"] == {"definition_id": "ledger.invoice.view", "field": "invoice_id"}
    assert view["note"] == f"{notice(McpNotice.BRIEF_VIEW, 'en')} {notice(McpNotice.BRIEF_VIEW_INVOICES, 'en')}"
    # The surface admits the registered invoice total, so the agent is sent there instead of adding rows.
    assert view["totals_from"] == "ledger.invoice.totals"
    # The call it names reads the same result whole.
    assert view["full_rows"]["tool"] == "result"
    assert view["full_rows"]["arguments"] == {"result": {"operation_id": observed_operation_id()}, "view": "full"}
    assert (await _read("ledger.invoice.list", whole, view="full"))["document"] == whole


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("method", "direction", "effect"),
    [
        ("diferencia", "minoracion", "reduces"),
        ("diferencia", "aumento", "increases"),
        # The amounts of a substitution are the figures after it, so the row alone does not say what it changes.
        ("sustitucion", "minoracion", "unresolved"),
        ("diferencia", None, "unresolved"),
        (None, None, "unresolved"),
    ],
)
async def test_a_brief_rectificativa_says_which_way_its_unsigned_amounts_count(
    method: str | None, direction: str | None, effect: str
) -> None:
    correction = {
        **_INVOICE,
        "invoice_class": "RECTIFICATIVA",
        "rectification_method": method,
        "rectification_direction": direction,
    }

    reply = await _read("ledger.invoice.list", _document(correction, _INVOICE), view="brief")

    marked, ordinary = reply["document"]["projection"]["items"]
    assert marked["effect"] == effect and marked["grand_total_eur"] == {"decimal": "121.00"}
    assert "effect" not in ordinary


@pytest.mark.anyio
async def test_a_brief_movement_page_cuts_a_long_description_and_marks_the_row() -> None:
    page = _document(_movement_row(description="ñ" * 80), _movement_row(description="ñ" * 81))

    reply = await _read("ledger.list", page, view="brief")

    whole, cut = reply["document"]["projection"]["items"]
    assert whole == {
        **{name: item for name, item in _MOVEMENT.items() if name != "notes"},
        "description": "ñ" * 80,
        "review_status": "pending",
    }
    assert cut == {**whole, "cut": ["description"]}
    assert reply["view"]["one_row"] == {"definition_id": "ledger.view", "field": "transaction_prefix"}
    # A movement total is a registered read; it is never taken from the invoices.
    assert reply["view"]["totals_from"] == "ledger.status"
    assert reply["view"]["note"] == notice(McpNotice.BRIEF_VIEW, "en")


@pytest.mark.parametrize("definition_id", sorted(BRIEF_ROWS))
def test_the_totals_operation_is_registered_and_named_only_where_it_is_admitted(definition_id: str) -> None:
    named = BRIEF_ROWS[definition_id].totals_operation

    open_surface = brief_view(definition_id, "f" * 64, _document(), "en", asked=True, admits=lambda _operation: True)[
        "view"
    ]
    closed = brief_view(definition_id, "f" * 64, _document(), "en", asked=True, admits=lambda _operation: False)["view"]

    assert named in _entries()
    assert open_surface["totals_from"] == named
    assert "totals_from" not in closed and closed["rows_summable"] is False


@pytest.mark.anyio
async def test_a_result_with_no_brief_view_is_served_whole_and_says_so() -> None:
    document: dict[str, JsonValue] = {"outcome": "success", "projection": {"kind": "status"}}

    reply = await _read(AUTH_READ_OPERATION_DEFINITION_ID, document, view="brief")

    assert reply["document"] == document
    assert reply["view"] == {
        "name": "full",
        "note": notice(McpNotice.BRIEF_VIEW_NOT_OFFERED, "en", operations=brief_operations()),
    }


@pytest.mark.anyio
async def test_another_view_and_a_view_of_a_page_are_refused() -> None:
    other = await _read("ledger.list", _document(), view="short")
    paged = await _read("ledger.list", _document(), tool="result_page", page={}, view="brief")

    assert other["outcome"] == "refused" and other["faults"][0]["type"] == "not_a_choice"
    assert paged["outcome"] == "refused" and paged["faults"][0]["type"] == "extra_forbidden"


def _page(definition_id: str, rows: int, *, next_cursor: str | None = "after") -> dict[str, JsonValue]:
    correction: dict[str, JsonValue] = {
        **_INVOICE,
        "invoice_class": "RECTIFICATIVA",
        "rectification_method": "diferencia",
        "rectification_direction": "minoracion",
        "base_total_eur": None,
    }
    row = correction if definition_id == "ledger.invoice.list" else _movement_row()
    return _document(*[row] * rows, next_cursor=next_cursor)


def test_a_page_is_served_whole_up_to_twenty_five_rows() -> None:
    assert AUTOMATIC_BRIEF_ROWS == 25


@pytest.mark.anyio
@pytest.mark.parametrize("definition_id", sorted(BRIEF_ROWS))
async def test_a_page_of_no_more_rows_than_the_limit_is_served_whole_and_unmarked(definition_id: str) -> None:
    page = _page(definition_id, AUTOMATIC_BRIEF_ROWS)

    read = await _read(definition_id, page)
    waited = await _execute(_WaitedClient(definition_id, page))

    assert read["document"] == page and "view" not in read
    assert waited["completion"]["document"]["projection"] == page["projection"]
    assert "view" not in waited["completion"]


@pytest.mark.anyio
@pytest.mark.parametrize("definition_id", sorted(BRIEF_ROWS))
@pytest.mark.parametrize(
    ("next_cursor", "follows"),
    [("after", McpNotice.BRIEF_VIEW_MORE_PAGES), (None, McpNotice.BRIEF_VIEW_LAST_PAGE)],
)
async def test_a_longer_page_is_served_in_brief_and_says_so_before_anything_else(
    definition_id: str, next_cursor: str | None, follows: McpNotice
) -> None:
    rows = AUTOMATIC_BRIEF_ROWS + 1
    page = _page(definition_id, rows, next_cursor=next_cursor)

    read = await _read(definition_id, page)
    waited = (await _execute(_WaitedClient(definition_id, page)))["completion"]
    asked = await _read(definition_id, page, view="brief")

    assert (waited["document"], waited["view"]) == (read["document"], read["view"])
    assert list(read)[:2] == ["outcome", "view"]
    switched = notice(McpNotice.BRIEF_VIEW_AUTOMATIC, "en", rows=rows, limit=AUTOMATIC_BRIEF_ROWS)
    assert str(rows) in switched and str(AUTOMATIC_BRIEF_ROWS) in switched and "view=full" in switched
    # Beside that sentence it is the very view a call can ask for: no sum, the effect, the null and the totals.
    assert read["view"] == {**asked["view"], "note": f"{switched} {notice(follows, 'en')} {asked['view']['note']}"}
    assert read["document"] == asked["document"]
    assert read["view"]["rows_summable"] is False
    assert read["document"]["projection"]["next_cursor"] == next_cursor
    if definition_id == "ledger.invoice.list":
        first = read["document"]["projection"]["items"][0]
        assert first["effect"] == "reduces" and first["base_total_eur"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("definition_id", sorted(BRIEF_ROWS))
async def test_a_call_that_names_the_full_view_gets_every_row_whole(definition_id: str) -> None:
    page = _page(definition_id, AUTOMATIC_BRIEF_ROWS + 1)
    brief = await _read(definition_id, page)

    named = brief["view"]["full_rows"]["arguments"]
    read = await _read(definition_id, page, view=named["view"])
    waited = await _execute(_WaitedClient(definition_id, page), view="full")

    assert read["document"] == page and "view" not in read
    assert waited["completion"]["document"]["projection"] == page["projection"]
    assert "view" not in waited["completion"]


@pytest.mark.anyio
async def test_the_detail_of_a_reply_does_not_choose_the_view_of_its_rows() -> None:
    page = _page("ledger.list", AUTOMATIC_BRIEF_ROWS + 1)

    reply = await _execute(_WaitedClient("ledger.list", page), detail="full")
    whole = await _execute(_WaitedClient("ledger.list", page), detail="full", view="full")

    assert reply["completion"]["view"]["name"] == "brief"
    assert whole["completion"]["document"] == page


@pytest.mark.anyio
async def test_a_result_page_reads_the_whole_document_of_a_long_list() -> None:
    page = _page("ledger.list", AUTOMATIC_BRIEF_ROWS + 1)

    reply = await _read("ledger.list", page, tool="result_page", page={})

    assert reply["outcome"] == "reply" and "view" not in reply
    released = json.loads(ProjectionPage.model_validate(reply["page"]).decode())
    assert released["projection"] == page["projection"]


class _WaitedClient(_ListClient):
    """A lease that runs a list read and observes it settled, or still running."""

    def __init__(
        self, definition_id: str, document: dict[str, JsonValue], *, settles: bool = True, result_is_lost: bool = False
    ) -> None:
        super().__init__(definition_id, document)
        self.settles = settles
        self.result_is_lost = result_is_lost

    @override
    def operation(self, request: Any, *, deadline: float) -> Any:
        if isinstance(request, OperationObserve):
            return super().operation(request, deadline=deadline)
        assert isinstance(request, OperationRun), request
        return OperationRan(
            request_id=request.request_id,
            runtime_boot_id=uuid4(),
            connection_id=uuid4(),
            receipt=OperationSubmissionReceiptV1(operation_id=observed_operation_id(), secret_requirement=None),
            started=True,
            observation=self._settled(),
        )

    @override
    def read_result_document(self, result: Any, *, deadline: float) -> Any:
        if self.result_is_lost:
            raise ConnectionResetError
        return super().read_result_document(result, deadline=deadline)

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        observed = super()._settled()
        if self.settles:
            return observed
        running = {"lifecycle": OperationLifecycle.RUNNING, "terminal_condition": None, "result_ref": None}
        return observed.model_copy(update={"projection": observed.projection.model_copy(update=running)})

    @override
    def read_profile_view(self, page_kinds: tuple[object, ...]) -> Any:
        return profile_view_storing_no_language(page_kinds)


async def _execute(client: _WaitedClient, **arguments: object) -> dict[str, Any]:
    definition_id = client.entry.contract.definition_id
    call = {"definition_id": definition_id, "payload": {"profile_id": str(client.profile_id)}, "wait_seconds": 1}
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool("execute", call | arguments)
    finally:
        await adapter.close()
    assert called.structured_content is not None
    assert called.structured_content["outcome"] == "submitted", called.structured_content
    return called.structured_content


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("definition_id", "row"), [("ledger.invoice.list", _INVOICE), ("ledger.list", _movement_row(description="ñ" * 81))]
)
async def test_a_waited_execute_serves_its_completion_in_the_view_a_result_read_serves(
    definition_id: str, row: dict[str, JsonValue]
) -> None:
    page = _document(row)

    waited = (await _execute(_WaitedClient(definition_id, page), view="brief"))["completion"]
    read = await _read(definition_id, page, view="brief")

    assert (waited["document"], waited["view"]) == (read["document"], read["view"])
    whole = await _execute(_WaitedClient(definition_id, page))
    assert whole["completion"]["document"]["projection"] == page["projection"]
    assert "view" not in whole and "view" not in whole["completion"]


@pytest.mark.anyio
async def test_a_waited_execute_with_no_brief_view_is_served_whole_and_says_so() -> None:
    document: dict[str, JsonValue] = {"outcome": "success", "projection": {"kind": "status"}}

    reply = await _execute(_WaitedClient("ledger.status", document), view="brief")

    assert reply["completion"]["document"] == document
    assert reply["completion"]["view"]["name"] == "full"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("lease", "arguments"),
    [
        pytest.param({"settles": False}, {}, id="still-running"),
        pytest.param({"settles": False}, {"wait_seconds": 0}, id="no-wait"),
        pytest.param({"result_is_lost": True}, {}, id="lost-read"),
    ],
)
@pytest.mark.parametrize("view", ["brief", "full"])
async def test_an_execute_that_served_no_result_names_the_read_that_serves_it_in_the_view_it_asked_for(
    lease: dict[str, bool], arguments: dict[str, object], view: str
) -> None:
    page = _document(_movement_row())

    reply = await _execute(_WaitedClient("ledger.list", page, **lease), view=view, **arguments)

    assert reply.get("completion", {}).get("outcome") != "reply"
    named = reply["view"]["result_call"]
    assert named["tool"] == "result"
    assert named["arguments"] == {"result": {"operation_id": observed_operation_id()}, "view": view}
    assert ("view" in await _read("ledger.list", page, view=named["arguments"]["view"])) is (view == "brief")
    assert "view" not in await _execute(_WaitedClient("ledger.list", page, **lease), **arguments)


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
def test_the_result_tool_names_the_operations_with_a_brief_view_and_no_unregistered_one(language: str) -> None:
    described = next(words for name, words, _schema in mcp_tool_catalogue(language) if name == "result")

    assert "view=brief" in described and brief_operations() in described
    assert "view=full" in described and str(AUTOMATIC_BRIEF_ROWS) in described
    assert "view=brief" in next(words for name, words, _schema in mcp_tool_catalogue(language) if name == "execute")
    assert [name for name in BRIEF_ROWS if name not in _entries()] == []
    unregistered = {brief.totals_operation for brief in BRIEF_ROWS.values()} - set(_entries())
    assert not [name for name in unregistered if name in described]
