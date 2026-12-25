"""MCP operation discovery ranks only admitted, describable registered contracts."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, NoReturn, cast, override
from uuid import UUID, uuid4

import pytest

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.auth.read_operation import build_auth_read_definition, build_auth_read_registration
from cadrumo.application.command_search.index import CommandDoc, CommandIndex
from cadrumo.application.ledger.attachment_mutation_operation import (
    LEDGER_ATTACH_OPERATION_DEFINITION_ID,
    LEDGER_DETACH_OPERATION_DEFINITION_ID,
    build_ledger_attach_definition,
    build_ledger_attach_registration,
    build_ledger_detach_definition,
    build_ledger_detach_registration,
)
from cadrumo.application.operations.person_acts import declared_persons_acts
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1, OperationRegistry
from cadrumo.core.config import override_settings
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import lookup_translation
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessScope
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import DEFAULT_TIMEOUT_POLICY
from cadrumo_client.contracts.operation_access import (
    OperationContractHeld,
    OperationContractsReply,
    OperationContractWithheld,
)
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError
from cadrumo_mcp.mcp.access_scope import surface_scope
from cadrumo_mcp.mcp.surfaces import DEFAULT_MCP_SURFACE, MCP_SURFACES

from .. import admitted_operations, operation_contract_cache, operation_search
from .. import runtime_adapter as mcp_runtime
from ..operation_contract_cache import OperationContractCache, PublicOperationDescriptions
from ..operation_discovery import operation_summary
from ..runtime_adapter import RuntimeMcpAdapter
from ..runtime_admission import McpAdmission
from ..served_words import McpNotice
from ..server import build_server
from .admitted_lease import admitted_access_status, public_descriptions
from .notices import default_notice, integer_refusal, text_refusal
from .session import connected_server_and_client_session

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_DENIED_DEFINITION_ID = "modelo.calculate"


def _unused_ports(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("contract description must not construct executor ports")


def operation_search_tool_registry() -> OperationRegistry:
    """Compose real public contracts whose request schemas carry distinct vocabulary."""
    auth = build_auth_read_definition(_unused_ports)
    attach = build_ledger_attach_definition(_unused_ports)
    detach = build_ledger_detach_definition(_unused_ports)
    return OperationRegistry(
        definitions=(auth, attach, detach),
        public_registrations=(
            build_auth_read_registration(auth),
            build_ledger_attach_registration(attach),
            build_ledger_detach_registration(detach),
        ),
    )


class AdmittedClient:
    """One exact MCP lease whose runtime admits every description but one."""

    def __init__(
        self,
        profile_id: UUID,
        registry: OperationRegistry,
        *,
        failure: str | None = None,
        refusals: dict[str, str] | None = None,
    ) -> None:
        self.profile_id = profile_id
        self.failure = failure
        self.refusals = {} if refusals is None else refusals
        self.frontend = OperationFrontendProjection.EXTERNAL_CLIENT
        self.session_id = uuid4()
        self.registry = registry
        self.described: list[str] = []
        self.held: list[tuple[OperationContractHeld, ...]] = []
        self.permitted_reads = 0
        self.closed = False
        operations = {definition.definition_id for definition in registry.definitions} | {_DENIED_DEFINITION_ID}
        self._status = admitted_access_status(
            profile_id, self.session_id, expires_at=now() + timedelta(minutes=5), operations=frozenset(operations)
        )

    def status(self) -> SimpleNamespace:
        return SimpleNamespace(status=self._status)

    def read_profile_view(self, page_kinds: tuple[object, ...]) -> SimpleNamespace:
        # The profile's language, read through its registered read-only view, which stores none here.
        return SimpleNamespace(items=lambda _kind: (), record_revision=1, content_digest="0" * 64)

    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        assert deadline > 0
        self.described.append(definition_id)
        return self._authorized(definition_id)

    def _authorized(self, definition_id: str) -> OperationPublicDefinitionDescriptionV1:
        if self.failure is not None:
            raise FrontendRefusedError(self.failure)
        if definition_id == _DENIED_DEFINITION_ID:
            raise FrontendRefusedError("operation_denied")
        if definition_id in self.refusals:
            raise FrontendRefusedError(self.refusals[definition_id])
        return self.registry.describe_public_definition(definition_id)

    def describe_each(
        self, definition_ids: tuple[str, ...], *, deadline: float, held: tuple[OperationContractHeld, ...] = ()
    ) -> OperationContractsReply:
        """Answer as the runtime's one-exchange read does: each definition described, unchanged or withheld."""
        assert deadline > 0
        self.permitted_reads += 1
        self.held.append(held)
        digests = {item.definition_id: item.definition_contract_digest for item in held}
        descriptions: list[OperationPublicDefinitionDescriptionV1] = []
        withheld: list[OperationContractWithheld] = []
        unchanged: list[str] = []
        for definition_id in definition_ids:
            try:
                description = AdmittedClient._authorized(self, definition_id)
            except FrontendRefusedError as refused:
                self.described.append(definition_id)
                if self.failure is not None:
                    raise
                withheld.append(
                    OperationContractWithheld(definition_id=definition_id, code=AccessDenialCode(refused.reason))
                )
                continue
            if digests.get(definition_id) == description.contract.definition_contract_digest:
                unchanged.append(definition_id)
            else:
                self.described.append(definition_id)
                descriptions.append(description)
        return OperationContractsReply(
            request_id=uuid4(),
            runtime_boot_id=uuid4(),
            connection_id=uuid4(),
            descriptions=tuple(descriptions),
            withheld=tuple(withheld),
            unchanged=tuple(unchanged),
        )

    def operation(self, request: object, *, deadline: float) -> NoReturn:
        assert deadline > 0
        raise TimeoutError("synthetic transport timeout")

    def subscribe_session_retirement(self, receive: object) -> None:
        """The runtime retires no lease of this double."""

    def subscribe_lifecycle_notices(self, receive: object) -> None:
        """The runtime sends this double no lifecycle notice."""

    def close(self) -> None:
        self.closed = True


def _definition_ids(result: dict[str, object]) -> list[str]:
    assert result["outcome"] == "found"
    operations = cast("list[dict[str, object]]", result["operations"])
    return [str(contract["definition_id"]) for contract in operations]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "query,mode", [(LEDGER_ATTACH_OPERATION_DEFINITION_ID, "semantic"), ("ledger attach", "names")]
)
async def test_name_search_describes_only_the_selected_page(query: str, mode: str) -> None:
    profile_id = uuid4()
    client = AdmittedClient(profile_id, operation_search_tool_registry())
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            found = await sdk.call_tool("search", {"query": query, "mode": mode, "limit": 1})
        assert found.structured_content is not None
        assert _definition_ids(found.structured_content) == [LEDGER_ATTACH_OPERATION_DEFINITION_ID]
        assert client.described == [LEDGER_ATTACH_OPERATION_DEFINITION_ID]
    finally:
        await adapter.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("query", "expected"),
    (
        # Request field vocabulary, not the definition id, carries these terms.
        ("purchase invoice", [LEDGER_ATTACH_OPERATION_DEFINITION_ID]),
        ("diagnostics", [AUTH_READ_OPERATION_DEFINITION_ID]),
        # A definition-id term outranks the shared ledger term.
        ("ledger detach", [LEDGER_DETACH_OPERATION_DEFINITION_ID, LEDGER_ATTACH_OPERATION_DEFINITION_ID]),
        (AUTH_READ_OPERATION_DEFINITION_ID, [AUTH_READ_OPERATION_DEFINITION_ID]),
        # Ranking matches whole terms and stems; a fragment is not a match.
        ("loc", []),
    ),
)
async def test_search_ranks_admitted_contracts_with_the_command_ranker(query: str, expected: list[str]) -> None:
    profile_id = uuid4()
    registry = operation_search_tool_registry()
    client = AdmittedClient(profile_id, registry)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            found = await sdk.call_tool("search", {"query": query})
        assert found.is_error is False
        result = found.structured_content
        assert result is not None
        assert _definition_ids(result) == expected
        operations = cast("list[dict[str, object]]", result["operations"])
        for row in operations:
            contract = registry.lookup_public_contract(str(row["definition_id"]))
            # A row repeats the contract's own values under the contract's own names.
            assert row["permitted_effects"] == sorted(effect.value for effect in contract.permitted_effects)
            assert row["interaction_kinds"] == sorted(kind.value for kind in contract.interaction_kinds)
            assert row["ephemeral_secret_required"] is contract.ephemeral_secret_required
            assert row["subject_kind"] == contract.subject_reference.kind.value
        if query == AUTH_READ_OPERATION_DEFINITION_ID:
            assert client.described == [AUTH_READ_OPERATION_DEFINITION_ID]
            assert client.permitted_reads == 0
        else:
            assert sorted(client.described) == sorted(
                {definition.definition_id for definition in registry.definitions} | {_DENIED_DEFINITION_ID}
            )
            # Ranking needs every contract in scope: one exchange reads them all.
            assert client.permitted_reads == 1
    finally:
        await adapter.close()
    assert client.closed


@pytest.mark.anyio
@pytest.mark.parametrize("args", ({}, {"query": "  "}))
async def test_search_without_query_lists_every_describable_admitted_contract(args: dict[str, object]) -> None:
    profile_id = uuid4()
    registry = operation_search_tool_registry()
    client = AdmittedClient(profile_id, registry)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call("search", args)
    finally:
        await adapter.close()
    assert _definition_ids(result) == sorted(definition.definition_id for definition in registry.definitions)
    assert _DENIED_DEFINITION_ID not in _definition_ids(result)


@pytest.mark.anyio
async def test_search_refuses_when_a_description_fails_for_a_reason_other_than_scope() -> None:
    profile_id = uuid4()
    client = AdmittedClient(profile_id, operation_search_tool_registry(), failure="session_expired")
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call("search", {"query": "ledger"})
    finally:
        await adapter.close()
    # The session ended, so the answer sends the agent to the person.
    assert result == {
        "outcome": "refused",
        "code": "session_expired",
        "remedy": default_notice(McpNotice.SIGN_IN_REMEDY),
    }


class _SlowConnectionClient(AdmittedClient):
    """A runtime connection whose contract reads take time and close it when cut short.

    The transport closes a connection whose exchange outlives its deadline, and
    the session goes with it; this double keeps that rule.
    """

    def __init__(self, profile_id: UUID, registry: OperationRegistry, *, read_seconds: float) -> None:
        super().__init__(profile_id, registry)
        self.read_seconds = read_seconds
        self.cut: list[str] = []

    def _require_open(self) -> None:
        if self.cut:
            raise RefusalError(RefusalCode.CONNECTION_CLOSED)

    @override
    def status(self) -> SimpleNamespace:
        self._require_open()
        return super().status()

    @override
    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        self._require_open()
        time.sleep(self.read_seconds)
        if time.monotonic() > deadline:
            self.cut.append(definition_id)
            raise RefusalError(RefusalCode.TIMEOUT)
        return super().describe(definition_id, deadline=deadline)

    @override
    def describe_each(
        self, definition_ids: tuple[str, ...], *, deadline: float, held: tuple[OperationContractHeld, ...] = ()
    ) -> OperationContractsReply:
        self._require_open()
        time.sleep(self.read_seconds)
        if time.monotonic() > deadline:
            self.cut.extend(definition_ids)
            raise RefusalError(RefusalCode.TIMEOUT)
        return super().describe_each(definition_ids, deadline=deadline, held=held)


@pytest.mark.anyio
async def test_a_search_out_of_time_keeps_the_session_and_resumes_from_what_it_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A search longer than its budget refuses after its read, and a retry finishes from the cache."""
    profile_id = uuid4()
    client = _SlowConnectionClient(profile_id, operation_search_tool_registry(), read_seconds=0.06)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        with monkeypatch.context() as budget:
            # The one read of every contract already reaches past the budget.
            budget.setattr(admitted_operations, "TIMEOUT", 0.05)
            late = await adapter.call("search", {"query": "ledger"})
        assert client.cut == []
        assert late == {"outcome": "refused", "code": RefusalCode.TIMEOUT.value}
        found = await adapter.call("search", {"query": "ledger"})
    finally:
        await adapter.close()
    assert client.cut == []
    assert sorted(_definition_ids(found)) == [
        LEDGER_ATTACH_OPERATION_DEFINITION_ID,
        LEDGER_DETACH_OPERATION_DEFINITION_ID,
    ]
    assert "session" not in found
    # Contracts read before the refusal are not read again.
    # Only the operation the runtime does not offer, never remembered, is asked about again.
    assert client.permitted_reads == 2
    assert [client.described.count(definition_id) for definition_id in _PERMITTED_IDS] == [1, 1, 1]
    assert client.described.count(_DENIED_DEFINITION_ID) == 2


_PERMITTED_IDS = sorted(
    (AUTH_READ_OPERATION_DEFINITION_ID, LEDGER_ATTACH_OPERATION_DEFINITION_ID, LEDGER_DETACH_OPERATION_DEFINITION_ID)
)


@pytest.fixture(autouse=True)
def _process_descriptions(monkeypatch: pytest.MonkeyPatch) -> PublicOperationDescriptions:
    """Give each test a process of its own, whose sessions share only what it read."""
    descriptions = PublicOperationDescriptions()
    monkeypatch.setattr(operation_contract_cache, "PROCESS_DESCRIPTIONS", descriptions)
    return descriptions


async def _all_pages(adapter: RuntimeMcpAdapter, args: dict[str, object]) -> list[dict[str, object]]:
    """Follow next_cursor from the first page until the runtime stops offering one."""
    pages: list[dict[str, object]] = []
    page = await adapter.call("search", args)
    while True:
        assert page["outcome"] == "found"
        pages.append(page)
        cursor = page.get("next_cursor")
        if cursor is None:
            return pages
        assert len(pages) <= len(_PERMITTED_IDS) + 1
        page = await adapter.call("search", args | {"cursor": cursor})


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("query", "expected"),
    (
        ("", _PERMITTED_IDS),
        ("ledger", [LEDGER_ATTACH_OPERATION_DEFINITION_ID, LEDGER_DETACH_OPERATION_DEFINITION_ID]),
    ),
)
async def test_search_pages_are_disjoint_and_cover_the_scope_in_stable_order(query: str, expected: list[str]) -> None:
    profile_id = uuid4()
    client = AdmittedClient(profile_id, operation_search_tool_registry())
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        whole = await adapter.call("search", {"query": query})
        pages = await _all_pages(adapter, {"query": query, "limit": 1})
        again = await _all_pages(adapter, {"query": query, "limit": 1})
    finally:
        await adapter.close()
    assert "next_cursor" not in whole and "unavailable" not in whole
    assert sorted(_definition_ids(whole)) == expected
    paged = [_definition_ids(page) for page in pages]
    assert all(len(ids) <= 1 for ids in paged)
    assert "next_cursor" in pages[0]
    covered = [definition_id for ids in paged for definition_id in ids]
    assert len(covered) == len(set(covered))
    assert covered == _definition_ids(whole)
    assert [_definition_ids(page) for page in again] == paged


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("family", "expected"),
    (
        ("ledger", [LEDGER_ATTACH_OPERATION_DEFINITION_ID, LEDGER_DETACH_OPERATION_DEFINITION_ID]),
        (LEDGER_ATTACH_OPERATION_DEFINITION_ID, [LEDGER_ATTACH_OPERATION_DEFINITION_ID]),
        ("auth", [AUTH_READ_OPERATION_DEFINITION_ID]),
        # A family is a whole dotted segment, not a leading fragment.
        ("led", []),
        ("  ", _PERMITTED_IDS),
    ),
)
async def test_search_family_narrows_the_scope_before_any_contract_is_read(family: str, expected: list[str]) -> None:
    profile_id = uuid4()
    client = AdmittedClient(profile_id, operation_search_tool_registry())
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call("search", {"family": family})
    finally:
        await adapter.close()
    assert _definition_ids(result) == expected
    assert set(client.described) - {_DENIED_DEFINITION_ID} == set(expected)
    assert (_DENIED_DEFINITION_ID in client.described) == (not family.strip())


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("args", "refusal"),
    (
        ({"limit": 0}, lambda: integer_refusal("search", "limit")),
        ({"limit": 201}, lambda: integer_refusal("search", "limit")),
        ({"limit": True}, lambda: integer_refusal("search", "limit", "wrong_type")),
        ({"cursor": 7}, lambda: text_refusal("cursor")),
        # A listing cursor names a definition; a ranked cursor is a position. Either is text, as declared.
        ({"cursor": "7"}, lambda: {"outcome": "refused", "code": "invalid_request"}),
        (
            {"query": "ledger", "cursor": LEDGER_ATTACH_OPERATION_DEFINITION_ID},
            lambda: {"outcome": "refused", "code": "invalid_request"},
        ),
    ),
)
async def test_search_refuses_malformed_paging_before_reading_any_contract(
    args: dict[str, object], refusal: Callable[[], dict[str, object]]
) -> None:
    profile_id = uuid4()
    client = AdmittedClient(profile_id, operation_search_tool_registry())
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call("search", args)
    finally:
        await adapter.close()
    assert result == refusal()
    assert client.described == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("query", "expected"),
    (
        ("", [AUTH_READ_OPERATION_DEFINITION_ID, LEDGER_DETACH_OPERATION_DEFINITION_ID]),
        ("ledger", [LEDGER_DETACH_OPERATION_DEFINITION_ID]),
    ),
)
async def test_search_reports_one_unavailable_operation_and_lists_the_rest(query: str, expected: list[str]) -> None:
    profile_id = uuid4()
    refusals = {LEDGER_ATTACH_OPERATION_DEFINITION_ID: "backend_unavailable"}
    client = AdmittedClient(profile_id, operation_search_tool_registry(), refusals=refusals)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call("search", {"query": query})
    finally:
        await adapter.close()
    assert _definition_ids(result) == expected
    assert result["unavailable"] == [
        {"definition_id": LEDGER_ATTACH_OPERATION_DEFINITION_ID, "code": "backend_unavailable"}
    ]


@pytest.mark.anyio
async def test_search_still_fails_whole_when_the_session_is_refused_for_one_operation() -> None:
    profile_id = uuid4()
    refusals = {LEDGER_DETACH_OPERATION_DEFINITION_ID: "session_inactive"}
    client = AdmittedClient(profile_id, operation_search_tool_registry(), refusals=refusals)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call("search", {})
    finally:
        await adapter.close()
    # The session ended, so the answer sends the agent to the person.
    assert result == {
        "outcome": "refused",
        "code": "session_inactive",
        "remedy": default_notice(McpNotice.SIGN_IN_REMEDY),
    }


@pytest.mark.anyio
async def test_search_rows_carry_what_selects_an_operation_without_the_request_schema() -> None:
    profile_id = uuid4()
    client = AdmittedClient(profile_id, operation_search_tool_registry())
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call("search", {})
    finally:
        await adapter.close()
    operations = cast("list[dict[str, object]]", result["operations"])
    assert len(operations) == len(_PERMITTED_IDS)
    summary = {"definition_id", "name", "description", "subject_kind", "permitted_effects", "interaction_kinds"}
    for row in operations:
        # A row is a summary and nothing else: the contract and the request schema are left to describe.
        assert set(row) == summary | {"ephemeral_secret_required", "required", "signature"}
        assert isinstance(row["description"], str) and row["description"] and "\n" not in row["description"]
        # Each of these three addresses the admitted profile, and the row says so.
        assert row["subject_kind"] == "profile"
    read = next(row for row in operations if row["definition_id"] == AUTH_READ_OPERATION_DEFINITION_ID)
    assert read["permitted_effects"] == ["none", "unknown", "updated"] and read["interaction_kinds"] == []
    assert read["ephemeral_secret_required"] is False
    registered = {
        item.contract.definition_id: item.request_json_schema
        for item in map(operation_search_tool_registry().describe_public_definition, _PERMITTED_IDS)
    }
    for row in operations:
        # The fields a call must give, as describe shows them to this session, which fills profile_id itself.
        required = registered[str(row["definition_id"])]["required"]
        assert isinstance(required, list) and "profile_id" in required
        assert row["required"] == [name for name in required if name != "profile_id"]


@pytest.mark.parametrize("admission", list(McpAdmission))
def test_a_search_row_names_the_fields_the_session_must_give(admission: McpAdmission) -> None:
    description = operation_search_tool_registry().describe_public_definition(LEDGER_ATTACH_OPERATION_DEFINITION_ID)
    required = description.request_json_schema["required"]
    assert isinstance(required, list) and "profile_id" in required and len(required) > 1

    row = operation_summary(description, admission=admission, language="en")

    assert row["required"] == [name for name in required if name != "profile_id"]
    assert row["signature"] == (
        "transaction_id: str, purchase_invoice_evidence_id?: str, attachment_ids?: [str], actor?: str, "
        "output_language?: 'es'|'en'|'ca'|'hu'"
    )


@pytest.mark.anyio
@pytest.mark.parametrize("language", [language.value for language in OutputLanguage])
async def test_search_and_describe_serve_the_operations_name_in_the_sessions_language(language: str) -> None:
    profile_id = uuid4()
    client = AdmittedClient(profile_id, operation_search_tool_registry())
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    # The profile stores no language here, so the settings default words the session.
    with override_settings(cadrumo_output_language=language):
        try:
            async with connected_server_and_client_session(build_server(adapter)) as sdk:
                found = (await sdk.call_tool("search", {})).structured_content
                described = {
                    definition_id: (
                        await sdk.call_tool("describe", {"definition_id": definition_id})
                    ).structured_content
                    for definition_id in _PERMITTED_IDS
                }
        finally:
            await adapter.close()

    authored = {
        definition_id: lookup_translation(f"operation.definition.{definition_id}.name", locale=language)
        for definition_id in _PERMITTED_IDS
    }
    assert None not in authored.values()
    assert found is not None
    rows = cast("list[dict[str, object]]", found["operations"])
    assert {row["definition_id"]: row["name"] for row in rows} == authored
    assert {key: (reply or {})["name"] for key, reply in described.items()} == authored
    # The name is wording beside the registered contract, which stays as registered.
    for definition_id, reply in described.items():
        registered = client.registry.lookup_public_contract(definition_id).definition_contract_digest
        assert reply is not None and reply["description"]["contract"]["definition_contract_digest"] == registered


class _WideScopeClient(AdmittedClient):
    """An admitted lease whose scope is many registered operations, each described from the shipped contracts."""

    def __init__(self, profile_id: UUID, scope: list[str]) -> None:
        super().__init__(profile_id, operation_search_tool_registry())
        wide = self._status.effective_scope.model_copy(update={"operations": frozenset(scope)})
        self._status = self._status.model_copy(update={"effective_scope": wide})

    @override
    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        assert deadline > 0
        self.described.append(definition_id)
        return public_descriptions()[definition_id]


@pytest.mark.anyio
async def test_a_search_that_names_no_limit_returns_a_page_of_ten_and_the_rest_by_cursor() -> None:
    """The page is small by default and no operation in scope is out of reach, the person's acts excepted."""
    profile_id = uuid4()
    granted = sorted(public_descriptions())
    in_scope = [definition_id for definition_id in granted if definition_id not in declared_persons_acts()]
    assert in_scope != granted, "no person's act in scope; nothing shows it is left out"
    assert len(in_scope) > 10, "too few operations to fill more than one page"
    client = _WideScopeClient(profile_id, granted)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    listed: list[str] = []
    try:
        first = await adapter.call("search", {})
        page = first
        while True:
            listed.extend(row["definition_id"] for row in page["operations"])
            if "next_cursor" not in page:
                break
            page = await adapter.call("search", {"cursor": page["next_cursor"]})
        widest = await adapter.call("search", {"limit": 200})
    finally:
        await adapter.close()

    assert [row["definition_id"] for row in first["operations"]] == in_scope[:10]
    assert first["next_cursor"] == in_scope[9]
    assert listed == in_scope
    assert [row["definition_id"] for row in widest["operations"]] == in_scope and "next_cursor" not in widest


@pytest.mark.anyio
async def test_search_and_execute_read_each_contract_once_per_session_while_describe_reads_afresh() -> None:
    profile_id = uuid4()
    client = AdmittedClient(profile_id, operation_search_tool_registry())
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        await adapter.call("search", {})
        await adapter.call("search", {"query": "ledger"})
        submitted = await adapter.call(
            "execute",
            {
                "definition_id": AUTH_READ_OPERATION_DEFINITION_ID,
                "subject_ref": f"profile:{profile_id}",
                "payload": {"kind": "status"},
            },
        )
        assert submitted["outcome"] == "unresolved"
        assert [client.described.count(definition_id) for definition_id in _PERMITTED_IDS] == [1, 1, 1]
        # An operation the runtime does not offer is never remembered, so every search asks again.
        assert client.described.count(_DENIED_DEFINITION_ID) == 2
        described = await adapter.call("describe", {"definition_id": LEDGER_ATTACH_OPERATION_DEFINITION_ID})
        assert described["outcome"] == "described"
        assert client.described.count(LEDGER_ATTACH_OPERATION_DEFINITION_ID) == 2
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_reauthentication_starts_a_fresh_description_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    profile_id = uuid4()
    registry = operation_search_tool_registry()
    original = AdmittedClient(profile_id, registry)
    replacement = AdmittedClient(profile_id, registry)

    async def admit(
        *,
        profile_id: UUID,
        credential_reference: UUID,
        frontend: OperationFrontendProjection,
        timeout: float,
        scope: AccessScope,
    ) -> FrontendClient:
        assert timeout == DEFAULT_TIMEOUT_POLICY.timeout_seconds
        assert scope == surface_scope(MCP_SURFACES[DEFAULT_MCP_SURFACE])
        return cast(FrontendClient, replacement)

    monkeypatch.setattr(mcp_runtime, "open_installed_credential_client", admit)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, original))
    try:
        await adapter.call("search", {})
        await adapter.bootstrap_reference(uuid4())
        assert adapter.client is replacement
        await adapter.call("search", {})
    finally:
        await adapter.close()
    assert sorted(original.described) == sorted(replacement.described)
    assert sorted(set(replacement.described)) == sorted({*_PERMITTED_IDS, _DENIED_DEFINITION_ID})


@pytest.mark.anyio
async def test_a_reopened_session_searches_warm_and_is_served_only_what_its_runtime_session_permits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session opened after another retired names what the process holds; its runtime still decides each one."""
    profile_id = uuid4()
    registry = operation_search_tool_registry()
    built: list[int] = []
    build = operation_search.build_command_index

    def counted(docs: Iterable[CommandDoc]) -> CommandIndex:
        built.append(1)
        return build(docs)

    monkeypatch.setattr(operation_search, "build_command_index", counted)
    monkeypatch.setattr(operation_search, "_INDEXES", operation_search._OperationIndexes())
    retired = AdmittedClient(profile_id, registry)
    narrower = AdmittedClient(
        profile_id, registry, refusals={LEDGER_DETACH_OPERATION_DEFINITION_ID: "operation_denied"}
    )
    same = AdmittedClient(profile_id, registry)
    found: list[dict[str, Any]] = []
    for client in (retired, narrower, same):
        adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
        try:
            found.append(await adapter.call("search", {"query": "ledger"}))
        finally:
            await adapter.close()
    first, narrowed, again = ([row["definition_id"] for row in page["operations"]] for page in found)
    assert first == again
    assert sorted(first) == [LEDGER_ATTACH_OPERATION_DEFINITION_ID, LEDGER_DETACH_OPERATION_DEFINITION_ID]
    # The runtime withheld one the process holds, so it is not served though its description is at hand.
    assert narrowed == [LEDGER_ATTACH_OPERATION_DEFINITION_ID]
    digests = {item: registry.lookup_public_contract(item).definition_contract_digest for item in _PERMITTED_IDS}
    for client in (narrower, same):
        assert [{item.definition_id: item.definition_contract_digest for item in held} for held in client.held] == [
            digests
        ]
    # Nothing held is sent again; the runtime only looked afresh at what it withheld.
    assert same.described == [_DENIED_DEFINITION_ID]
    assert narrower.described == [LEDGER_DETACH_OPERATION_DEFINITION_ID, _DENIED_DEFINITION_ID]
    # The reopened session with the same permitted set ranks over the index already built.
    assert len(built) == 2


def test_contract_cache_is_not_shared_across_sessions_or_profiles() -> None:
    registry = operation_search_tool_registry()
    profile_id = uuid4()
    first = AdmittedClient(profile_id, registry)
    other_session = AdmittedClient(profile_id, registry)
    other_profile = AdmittedClient(uuid4(), registry)
    cache = OperationContractCache()
    for client in (first, first, other_session, other_session, other_profile, other_profile, first):
        cache.description(cast(FrontendClient, client), AUTH_READ_OPERATION_DEFINITION_ID, deadline=1.0)
    assert first.described == [AUTH_READ_OPERATION_DEFINITION_ID] * 2
    assert other_session.described == [AUTH_READ_OPERATION_DEFINITION_ID]
    assert other_profile.described == [AUTH_READ_OPERATION_DEFINITION_ID]


def test_contract_cache_reads_again_when_the_runtime_reports_another_digest() -> None:
    registry = operation_search_tool_registry()
    client = AdmittedClient(uuid4(), registry)
    cache = OperationContractCache()
    reader = cast(FrontendClient, client)
    definition_id = AUTH_READ_OPERATION_DEFINITION_ID
    current = registry.lookup_public_contract(definition_id).definition_contract_digest
    cache.description(reader, definition_id, deadline=1.0)
    cache.description(reader, definition_id, deadline=1.0, digest=current)
    assert client.described == [definition_id]
    cache.description(reader, definition_id, deadline=1.0, digest="0" * 64)
    assert client.described == [definition_id] * 2


def test_contract_cache_forgets_an_operation_the_runtime_now_refuses() -> None:
    registry = operation_search_tool_registry()
    client = AdmittedClient(uuid4(), registry)
    cache = OperationContractCache()
    reader = cast(FrontendClient, client)
    definition_id = LEDGER_ATTACH_OPERATION_DEFINITION_ID
    cache.description(reader, definition_id, deadline=1.0)
    client.refusals[definition_id] = "operation_denied"
    with pytest.raises(FrontendRefusedError):
        cache.description(reader, definition_id, deadline=1.0, fresh=True)
    with pytest.raises(FrontendRefusedError):
        cache.description(reader, definition_id, deadline=1.0)
    assert client.described == [definition_id] * 3
