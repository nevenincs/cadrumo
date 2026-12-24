"""Describing the profile patch names every answer it may set, as the command line's help does.

The patch's request schema says only that a question id is text. The ids are
the questions of the setup flow, which is built from the published tax
authority, and the command line turns each one into an option. The vocabulary
a described contract carries is held here to that same flow and to the patch's
own reading of an answer, and the contracts described are the real registered
ones.
"""

from __future__ import annotations

import json
from contextlib import suppress
from types import SimpleNamespace
from typing import Any, NoReturn, cast
from uuid import UUID, uuid4

import pytest

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.auth.read_operation import build_auth_read_definition, build_auth_read_registration
from cadrumo.application.invoices.catalogue_add_operation import (
    build_invoice_add_definition,
    build_invoice_add_registration,
)
from cadrumo.application.invoices.document_attach_operation import (
    build_invoice_document_attach_definition,
    build_invoice_document_attach_registration,
)
from cadrumo.application.invoices.figures_preview_operation import (
    build_invoice_figures_preview_definition,
    build_invoice_figures_preview_registration,
)
from cadrumo.application.ledger.batch_update_operation import (
    build_ledger_batch_update_definition,
    build_ledger_batch_update_preview_definition,
    build_ledger_batch_update_preview_registration,
    build_ledger_batch_update_registration,
)
from cadrumo.application.ledger.classify_operation import (
    build_ledger_classify_definition,
    build_ledger_classify_registration,
)
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1, OperationRegistry
from cadrumo.application.user_profile.operations import (
    USER_PROFILE_OPERATION_DEFINITIONS,
    build_user_profile_operation_registrations,
)
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
    PROFILE_PATCH_OPERATION_DEFINITION_ID,
)
from cadrumo.application.user_profile.view_operation import PROFILE_VIEW_OPERATION_DEFINITION_ID
from cadrumo.application.wizard import catalogue as wizard_catalogue
from cadrumo.application.wizard.catalogue import build_setup_flow
from cadrumo.application.wizard.errors import WizardValidationError
from cadrumo.application.wizard.persistence import profile_values_from_patch
from cadrumo.application.workflow.errors import WorkflowInputMismatchError
from cadrumo.core.config import override_settings
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.time.clock import today_madrid
from cadrumo.domain.calculations.registry import iva_category_catalogue
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.errors import RegistryError
from cadrumo.domain.calculations.registry.invoice_legal_classification import (
    resolve_invoice_legal_classification_catalogue,
)
from cadrumo.domain.calculations.registry.iva_category_catalogue import resolve_iva_category_catalogue
from cadrumo_client.transport.frontend_client import FrontendClient

from .. import payload_vocabulary as vocabulary_module
from .. import runtime_adapter as runtime_adapter_module
from ..admitted_operations import _Binding, _with_session_profile, described_reply
from ..operation_contract_cache import OperationContractCache
from ..payload_vocabulary import payload_vocabulary
from ..protocol_contract import mcp_tool_catalogue
from ..runtime_adapter import RuntimeMcpAdapter
from ..runtime_admission import McpAdmission
from ..served_words import McpNotice, notice
from ..surfaces import DEFAULT_MCP_SURFACE, MCP_SURFACES
from .admitted_lease import AdmittedLease

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]


def _unused_ports(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("a contract description must not construct executor ports")


class _DescribingClient:
    """An admitted lease whose runtime describes the real profile operations and one plain read."""

    def __init__(self, profile_id: UUID) -> None:
        auth = build_auth_read_definition(_unused_ports)
        self._registry = OperationRegistry(
            definitions=(auth, *USER_PROFILE_OPERATION_DEFINITIONS),
            public_registrations=(
                build_auth_read_registration(auth),
                *build_user_profile_operation_registrations(USER_PROFILE_OPERATION_DEFINITIONS),
            ),
        )
        self.profile_id = profile_id
        self.frontend = OperationFrontendProjection.EXTERNAL_CLIENT
        self.session_id = uuid4()

    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        assert deadline > 0
        return self._registry.describe_public_definition(definition_id)

    def read_profile_view(self, page_kinds: tuple[object, ...]) -> SimpleNamespace:
        # The profile's language, read through its registered read-only view, which stores none here.
        return SimpleNamespace(items=lambda _kind: (), record_revision=1, content_digest="0" * 64)

    def close(self) -> None:
        return None


async def _describe(definition_id: str, **options: int) -> dict[str, Any]:
    client = _DescribingClient(uuid4())
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        with override_settings(cadrumo_output_language="en"):
            return await adapter.call("describe", {"definition_id": definition_id, **options})
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_default_description_keeps_the_patch_schema_visible_without_dumping_the_catalogue() -> None:
    patch = await _describe(PROFILE_PATCH_OPERATION_DEFINITION_ID)
    field = await _describe(PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID)
    read = await _describe(AUTH_READ_OPERATION_DEFINITION_ID)

    assert patch["outcome"] == field["outcome"] == read["outcome"] == "described"
    assert "payload_vocabulary" not in field and "payload_vocabulary" not in read
    # The default names the argument that serves the vocabulary; that argument alone says how to page it.
    assert "payload_vocabulary" not in patch and patch["on_request"] == ["vocabulary"]
    assert "on_request" not in field and "on_request" not in read
    vocabulary = (await _describe(PROFILE_PATCH_OPERATION_DEFINITION_ID, vocabulary=True))["payload_vocabulary"]
    assert vocabulary["path"] == "values[].question_id"
    assert vocabulary["saved_answers_source"] == {"definition_id": "user-profile.view", "page_kind": "questions"}
    assert "questions" not in vocabulary
    assert len(canonical_json_bytes(patch)) < 8_000
    # The schema itself still says only that the id is text, which is why the list rides beside it.
    question_id = patch["description"]["request_json_schema"]["$defs"]["ProfilePatchValue"]["properties"]["question_id"]
    assert "enum" not in question_id
    schema = patch["description"]["request_json_schema"]
    assert "values" in schema["properties"]
    # A session belongs to one profile, so it is never asked for the profile's id.
    assert {"expected_revision", "expected_content_digest"} <= set(schema["required"])
    assert "profile_id" not in schema["required"]
    # The call was served under English settings, and a profile that stores no language takes them.
    assert schema["properties"]["profile_id"]["description"].endswith(notice(McpNotice.SESSION_PROFILE_NOTE, "en"))


@pytest.mark.anyio
async def test_a_key_session_is_shown_the_profile_read_without_a_required_profile_id() -> None:
    view = await _describe(PROFILE_VIEW_OPERATION_DEFINITION_ID)
    shown = view["description"]["request_json_schema"]
    registered = (
        _DescribingClient(uuid4()).describe(PROFILE_VIEW_OPERATION_DEFINITION_ID, deadline=1).request_json_schema
    )

    required = registered["required"]
    assert isinstance(required, list) and "profile_id" in required
    assert "profile_id" not in shown.get("required", [])
    assert "profile_id" in shown["properties"]


@pytest.mark.parametrize("admission", list(McpAdmission))
def test_a_session_fills_only_a_missing_profile_id_with_its_own_profile(admission: McpAdmission) -> None:
    profile_id, other, key_id = uuid4(), uuid4(), uuid4()
    description = _DescribingClient(profile_id).describe(PROFILE_VIEW_OPERATION_DEFINITION_ID, deadline=1)
    binding = _Binding(profile_id, OperationContractCache(), MCP_SURFACES[DEFAULT_MCP_SURFACE], admission, lambda: "en")
    call = {"definition_id": PROFILE_VIEW_OPERATION_DEFINITION_ID, "payload": {"page_kind": "questions"}}

    filled = _with_session_profile(binding, description, call)
    named = {**call, "payload": {"page_kind": "questions", "profile_id": str(other)}}
    # The id embedded in the key names the key, not its profile; given as one, it is not mistaken for it.
    keyed = {**call, "payload": {"page_kind": "questions", "profile_id": str(key_id)}}

    assert filled["payload"] == {"page_kind": "questions", "profile_id": str(profile_id)}
    assert call["payload"] == {"page_kind": "questions"}
    # A different profile is passed on as given, for the runtime to refuse as profile_mismatch.
    assert _with_session_profile(binding, description, named) == named
    assert _with_session_profile(binding, description, keyed) == keyed


@pytest.mark.anyio
@pytest.mark.parametrize("admission", [McpAdmission.KEY, McpAdmission.DOOR])
async def test_a_key_session_status_names_its_profile_and_nothing_of_the_key(
    admission: McpAdmission, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_id, key_id = uuid4(), uuid4()
    lease = AdmittedLease(profile_id)
    opened: list[UUID] = []

    async def open_credential_client(*, credential_reference: UUID, **_binding: object) -> AdmittedLease:
        opened.append(credential_reference)
        return lease

    monkeypatch.setattr(runtime_adapter_module, "open_installed_credential_client", open_credential_client)
    if admission is McpAdmission.DOOR:
        # The door is handed the client its key admitted, and never the key.
        adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, lease), door=True)
    else:
        adapter = RuntimeMcpAdapter(profile_id=profile_id, client=None)
        await adapter.bootstrap_reference(key_id)
    try:
        assert adapter.admission is admission
        reply = await adapter.call("status", {})
    finally:
        await adapter.close()

    assert opened == ([key_id] if admission is McpAdmission.KEY else [])
    assert reply["outcome"] == "status" and reply["authenticated"] is True and reply["session"] == admission.value
    # A door reply names the profile beside the session; a key reply names it in the runtime's own status.
    named = reply["profile_id"] if admission is McpAdmission.DOOR else reply["status"]["profile_id"]
    assert named == str(profile_id)
    if admission is McpAdmission.DOOR:
        assert "status" not in reply
    else:
        assert "profile_id" not in reply and reply["status"]["session_id"] == str(lease.session_id)
    shown = json.dumps(reply)
    assert str(key_id) not in shown
    assert not {"key", "key_id", "credential_reference", "secret"} & set(reply)


@pytest.mark.anyio
async def test_optional_vocabulary_pages_retain_complete_question_meanings_and_choices() -> None:
    questions: dict[str, Any] = {}
    cursor = 0
    generation = None
    while True:
        patch = await _describe(PROFILE_PATCH_OPERATION_DEFINITION_ID, vocabulary_limit=20, vocabulary_cursor=cursor)
        vocabulary = patch["payload_vocabulary"]
        assert len(canonical_json_bytes(vocabulary["questions"])) <= 8_000
        assert len(canonical_json_bytes(patch)) < 16_000
        assert "unavailable" not in vocabulary
        assert generation is None or generation == vocabulary["logical_generation"]
        generation = vocabulary["logical_generation"]
        for question in vocabulary["questions"]:
            assert question["question_id"] not in questions
            questions[question["question_id"]] = question
        if vocabulary["next_cursor"] is None:
            break
        assert vocabulary["next_cursor"] > cursor
        cursor = vocabulary["next_cursor"]
    assert len(questions) == vocabulary["total"] > 20
    for question in questions.values():
        assert question["meaning"].strip() and isinstance(question["required"], bool)
        # A meaning is the sentence a person reads, never the key it is looked up by.
        assert not question["meaning"].startswith("wizard.")
    assert questions["tax-id"]["meaning"] and "choices" not in questions["tax-id"]
    regime = questions["iva-regime"]["choices"]
    assert len(regime) > 1 and all(choice["value"] and choice["meaning"].strip() for choice in regime)


def test_the_vocabulary_is_the_flow_the_command_line_is_built_from_and_the_patch_reads_answers_by() -> None:
    with override_settings(cadrumo_output_language="en"):
        listed: list[str] = []
        cursor = 0
        while True:
            vocabulary = payload_vocabulary(
                PROFILE_PATCH_OPERATION_DEFINITION_ID, {}, language="en", limit=20, cursor=cursor
            )
            assert vocabulary is not None and "unavailable" not in vocabulary
            listed.extend(question["question_id"] for question in vocabulary["questions"])
            if vocabulary["next_cursor"] is None:
                break
            assert vocabulary["next_cursor"] > cursor
            cursor = vocabulary["next_cursor"]

    with bundled_indexed_authority().operation() as operation:
        flow = build_setup_flow(operation)
        assert vocabulary["logical_generation"] == operation.generation.logical_generation
        stored = {
            question.id
            for question in flow.answerable_questions()
            if (question.profile_key is not None and question.profile_key)
        }
        asked_only = {
            question.id
            for section in flow.sections
            for question in section.questions
            if not (question.profile_key is not None and question.profile_key)
        }
        # The patch's own reading of an answer knows every listed id, and refuses one that is not a question.
        for question_id in listed:
            # A blank may be refused as a value for that question; it is never refused as an unknown one.
            with suppress(WizardValidationError):
                profile_values_from_patch(flow, {question_id: ""}, authority=operation)
        with pytest.raises(WorkflowInputMismatchError):
            profile_values_from_patch(flow, {"synthetic-not-a-question": "x"}, authority=operation)

    assert set(listed) == stored and len(listed) == len(stored)
    assert not asked_only & set(listed)


@pytest.mark.anyio
async def test_a_vocabulary_that_cannot_be_read_does_not_withhold_the_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unpublished(_operation: object) -> NoReturn:
        raise RegistryError("synthetic: the published authority cannot be read")

    # Only the flow fails to build, so the contract itself is still described.
    monkeypatch.setattr(wizard_catalogue, "build_setup_flow", unpublished)

    patch = await _describe(PROFILE_PATCH_OPERATION_DEFINITION_ID, vocabulary_limit=10)

    assert patch["outcome"] == "described" and patch["description"]["request_json_schema"]
    assert patch["payload_vocabulary"] == {
        "path": "values[].question_id",
        "unavailable": "published_authority_invalid",
    }
    read = _DescribingClient(uuid4()).describe(AUTH_READ_OPERATION_DEFINITION_ID, deadline=1)
    assert (
        vocabulary_module.payload_vocabulary(read.contract.definition_id, read.request_json_schema, language="en")
        is None
    )


def test_the_describe_tool_says_where_the_question_ids_are() -> None:
    (described,) = [description for name, description, _schema in mcp_tool_catalogue("en") if name == "describe"]

    assert "payload_vocabulary" in described and PROFILE_PATCH_OPERATION_DEFINITION_ID in described


def test_oversized_question_preserves_the_bound_without_a_nonadvancing_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        vocabulary_module,
        "profile_questions",
        lambda _language: {
            "path": "values[].question_id",
            "logical_generation": "test",
            "questions": [{"help": "x" * 9_000}],
        },
    )
    page = payload_vocabulary(PROFILE_PATCH_OPERATION_DEFINITION_ID, {}, language="en", limit=20)
    assert page is not None
    assert page["questions"] == [] and page["next_cursor"] is None
    assert page["unavailable"] == "question_exceeds_page_limit"
    assert page["saved_answers_source"]["definition_id"] == "user-profile.view"


_IVA_CATEGORY_PATHS = {
    "ledger.invoice.add": ["iva_category"],
    "ledger.invoice.preview": ["iva_category"],
    "ledger.classify.single": ["patch.iva_category"],
    "ledger.update.batch": ["rows[].properties.iva_category"],
    "ledger.update.batch.preview": ["rows[].properties.iva_category"],
}


@pytest.fixture(scope="module")
def shipped_registry() -> OperationRegistry:
    """The registered contracts whose requests carry an IVA category, as the application declares them."""
    invoice_add = build_invoice_add_definition(_unused_ports)
    invoice_preview = build_invoice_figures_preview_definition(_unused_ports)
    classify = build_ledger_classify_definition(_unused_ports)
    batch = build_ledger_batch_update_definition(_unused_ports)
    batch_preview = build_ledger_batch_update_preview_definition(_unused_ports)
    return OperationRegistry(
        definitions=(classify, invoice_add, invoice_preview, batch, batch_preview),
        # A registry holds its registrations in definition ID order.
        public_registrations=(
            build_ledger_classify_registration(classify),
            build_invoice_add_registration(invoice_add),
            build_invoice_figures_preview_registration(invoice_preview),
            build_ledger_batch_update_registration(batch),
            build_ledger_batch_update_preview_registration(batch_preview),
        ),
    )


@pytest.mark.parametrize(("definition_id", "paths"), sorted(_IVA_CATEGORY_PATHS.items()))
def test_a_described_request_that_names_an_iva_category_points_to_where_it_does(
    shipped_registry: OperationRegistry, definition_id: str, paths: list[str]
) -> None:
    description = shipped_registry.describe_public_definition(definition_id)

    default = described_reply(description, language="en")
    reply = described_reply(description, language="en", vocabulary=True)

    # The default description only names the argument that serves what the schema cannot enumerate.
    assert "payload_vocabulary" not in default and default["on_request"] == ["vocabulary"]
    assert "on_request" not in reply
    # Without a page asked for, it says where the category goes and how to page the list.
    vocabulary = reply["payload_vocabulary"]
    assert {key: vocabulary[key] for key in ("iva_category_paths", "next_cursor")} == {
        "iva_category_paths": paths,
        "next_cursor": 0,
    }
    # A batch row states its rate as a fraction, so only an invoice's own short vocabularies are listed.
    assert ("accepted_values" in vocabulary) == definition_id.startswith("ledger.invoice.")


@pytest.mark.parametrize("language", ["en", "es"])
def test_a_described_invoice_lists_every_accepted_classification_value_and_line_rate(
    shipped_registry: OperationRegistry, language: str
) -> None:
    reply = described_reply(
        shipped_registry.describe_public_definition("ledger.invoice.add"), language=language, vocabulary=True
    )

    vocabulary = reply["payload_vocabulary"]
    listed = {item["field"]: item for item in vocabulary["accepted_values"]}
    assert vocabulary["accepted_values_as_of"] == today_madrid().isoformat()
    # RD 1619/2012 arts. 6, 7 and 15 name the three classes and the two ways of stating a correction.
    assert [value["token"] for value in listed["invoice_class"]["values"]] == [
        "ORDINARIA",
        "SIMPLIFICADA",
        "RECTIFICATIVA",
    ]
    assert [value["token"] for value in listed["rectification_method"]["values"]] == ["diferencia", "sustitucion"]
    assert [value["token"] for value in listed["rectification_direction"]["values"]] == ["minoracion", "aumento"]
    assert listed["iva_rate"]["paths"] == ["lines[].iva_rate"]
    assert {"RATE_21", "EXEMPT", "NOT_SUBJECT"} <= {value["token"] for value in listed["iva_rate"]["values"]}
    with bundled_indexed_authority().operation() as operation:
        catalogue = resolve_invoice_legal_classification_catalogue(authority=operation)
    for field, definitions in catalogue.stated_vocabularies.items():
        assert listed[field]["paths"] == [field]
        assert [value["token"] for value in listed[field]["values"]] == [str(item.token) for item in definitions]
        for value, item in zip(listed[field]["values"], definitions, strict=True):
            assert value["meaning"].strip()
            # The authority words its descriptions in English only; what is served is the reader's own language.
            assert value["meaning"] != item.description
    assert len(canonical_json_bytes(vocabulary)) < 8_000


def test_a_described_document_request_leaves_its_folder_to_the_caller() -> None:
    attach = build_invoice_document_attach_definition(_unused_ports)
    registry = OperationRegistry(
        definitions=(attach,), public_registrations=(build_invoice_document_attach_registration(attach),)
    )
    description = registry.describe_public_definition(attach.definition_id)

    schema = described_reply(description, language="en")["description"]["request_json_schema"]

    folder = schema["properties"]["source_directory"]
    # No desktop host fills a field over this protocol, so the mark it reads is not served.
    assert "x-cadrumo-filled-by" in json.dumps(description.request_json_schema)
    assert "x-cadrumo-filled-by" not in json.dumps(schema)
    assert "source_directory" not in schema["required"]
    assert "absolute" in folder["description"]


@pytest.mark.parametrize("language", ["en", "es"])
def test_iva_category_pages_list_every_token_the_authority_declares_with_what_it_means(
    shipped_registry: OperationRegistry, language: str
) -> None:
    description = shipped_registry.describe_public_definition("ledger.classify.single")
    listed: dict[str, str] = {}
    cursor = 0
    while True:
        reply = described_reply(description, language=language, vocabulary_limit=20, vocabulary_cursor=cursor)
        vocabulary = reply["payload_vocabulary"]
        assert "unavailable" not in vocabulary and vocabulary["iva_category_paths"] == ["patch.iva_category"]
        assert len(canonical_json_bytes(vocabulary["iva_categories"])) <= 8_000
        for category in vocabulary["iva_categories"]:
            assert category["token"] not in listed
            listed[category["token"]] = category["meaning"]
        if vocabulary["next_cursor"] is None:
            break
        assert vocabulary["next_cursor"] > cursor
        cursor = vocabulary["next_cursor"]

    with bundled_indexed_authority().operation() as operation:
        catalogue = resolve_iva_category_catalogue(effective_date=today_madrid(), authority=operation)
        assert vocabulary["logical_generation"] == operation.generation.logical_generation
    assert vocabulary["as_of"] == today_madrid().isoformat()
    assert list(listed) == [str(token) for token in catalogue.all_categories] and vocabulary["total"] == len(listed)
    # Every token the request model checks a payload against is accepted by it.
    for token in listed:
        assert catalogue.require(token) == token
    for meaning in listed.values():
        assert meaning.strip() and not meaning.startswith("desktop.")


def test_an_iva_category_meaning_is_worded_in_the_reply_language(shipped_registry: OperationRegistry) -> None:
    description = shipped_registry.describe_public_definition("ledger.invoice.add")

    def meanings(language: str) -> dict[str, str]:
        page = described_reply(description, language=language, vocabulary_limit=20)["payload_vocabulary"]
        return {category["token"]: category["meaning"] for category in page["iva_categories"]}

    english, spanish = meanings("en"), meanings("es")

    assert english.keys() == spanish.keys()
    assert english["domestic_general"] != spanish["domestic_general"]


def test_an_iva_category_vocabulary_that_cannot_be_read_does_not_withhold_the_contract(
    shipped_registry: OperationRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unpublished(**_scope: object) -> NoReturn:
        raise RegistryError("synthetic: the published authority cannot be read")

    monkeypatch.setattr(iva_category_catalogue, "resolve_iva_category_catalogue", unpublished)
    description = shipped_registry.describe_public_definition("ledger.update.batch")

    reply = described_reply(description, language="en", vocabulary_limit=5)

    assert reply["outcome"] == "described" and reply["description"]["request_json_schema"]
    assert reply["payload_vocabulary"] == {
        "iva_category_paths": ["rows[].properties.iva_category"],
        "unavailable": "published_authority_invalid",
    }
