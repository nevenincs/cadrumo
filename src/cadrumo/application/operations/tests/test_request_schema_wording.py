"""A request schema serves no prose of its own; every documented position is worded by key in every language."""

from __future__ import annotations

import pytest

from cadrumo.application.modelo.edit_operator_input import ModeloEditOperatorInputV2
from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest
from cadrumo.application.operations.registry_schema_validation import (
    strict_model_input_json_schema,
    worded_model_input_json_schema,
)
from cadrumo.application.operations.request_schema_wording import (
    OPERATOR_INPUT_WORDING_PREFIX,
    described_request_paths,
    request_description_key,
    text_free_json_schema,
    worded_json_schema,
    worded_request_schema,
)
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import locale_map, lookup_translation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_LANGUAGES = tuple(language.value for language in OutputLanguage)


def _served_keys() -> frozenset[str]:
    manifest = load_operation_contract_manifest()
    request_keys = {
        request_description_key(entry.contract.definition_id, path)
        for entry in manifest.operations
        for path in entry.request_described_paths
    }
    operator_paths = described_request_paths(worded_model_input_json_schema(ModeloEditOperatorInputV2))
    return frozenset(request_keys | {f"{OPERATOR_INPUT_WORDING_PREFIX}.{path}" for path in operator_paths})


def test_every_served_description_is_worded_in_every_language() -> None:
    keys = _served_keys()
    assert len(keys) > 900
    unworded = sorted(
        (language, key)
        for language in _LANGUAGES
        for key in keys
        if not (lookup_translation(key, locale=language) or "").strip()
    )
    assert unworded == []


def test_no_catalogue_words_a_position_no_schema_serves() -> None:
    served = _served_keys()
    for language in _LANGUAGES:
        worded = {
            key
            for key in locale_map(language)
            if key.startswith(f"{OPERATOR_INPUT_WORDING_PREFIX}.")
            or (key.startswith("operation.definition.") and ".request." in key)
        }
        assert sorted(worded - served) == [], language


def test_the_manifest_carries_no_prose_and_its_words_come_from_the_catalogue() -> None:
    manifest = load_operation_contract_manifest()
    entry = manifest.entries["ledger.add"]
    assert described_request_paths(entry.request_json_schema) == {}
    assert "field.iva_rate.description" in entry.request_described_paths
    for language in _LANGUAGES:
        worded = worded_request_schema("ledger.add", entry.request_json_schema, language=language)
        properties = worded["properties"]
        assert isinstance(properties, dict)
        iva_rate = properties["iva_rate"]
        assert isinstance(iva_rate, dict)
        assert iva_rate["description"] == lookup_translation(
            request_description_key("ledger.add", "field.iva_rate.description"), locale=language
        )
        assert worded["description"] == lookup_translation(
            request_description_key("ledger.add", "summary"), locale=language
        )
    assert entry.request_json_schema == text_free_json_schema(entry.request_json_schema)


def test_the_operator_input_is_served_without_prose_and_worded_by_its_own_keys() -> None:
    schema = strict_model_input_json_schema(ModeloEditOperatorInputV2)
    assert described_request_paths(schema) == {}
    worded = worded_json_schema(schema, prefix=OPERATOR_INPUT_WORDING_PREFIX, language=OutputLanguage.ES.value)
    assert worded["description"] == lookup_translation(
        f"{OPERATOR_INPUT_WORDING_PREFIX}.summary", locale=OutputLanguage.ES.value
    )


def test_stripping_keeps_data_and_field_names_and_model_titles() -> None:
    schema = {
        "title": "Request",
        "description": "Prose.",
        "type": "object",
        "properties": {
            "description": {"title": "Description", "type": "string", "description": "A field called description."},
            "kind": {"enum": ["a"], "default": {"description": "data, not prose"}, "title": "Kind"},
        },
        "$defs": {"Nested": {"title": "Nested", "description": "Model prose.", "type": "object", "properties": {}}},
    }
    assert text_free_json_schema(schema) == {
        "title": "Request",
        "type": "object",
        "properties": {
            "description": {"type": "string"},
            "kind": {"enum": ["a"], "default": {"description": "data, not prose"}},
        },
        "$defs": {"Nested": {"title": "Nested", "type": "object", "properties": {}}},
    }
    assert described_request_paths(schema) == {
        "summary": "Prose.",
        "field.description.description": "A field called description.",
        "model.Nested.summary": "Model prose.",
    }


def test_a_description_no_key_can_name_is_refused() -> None:
    schema = {"type": "object", "properties": {"x": {"anyOf": [{"type": "string", "description": "Unkeyable."}]}}}
    with pytest.raises(ValueError, match="no catalogue key names"):
        described_request_paths(schema)


def test_no_operation_words_the_language_list_for_a_caller() -> None:
    """How a language is added is a developer's note; the tags are served without it."""
    served = 0
    for entry in load_operation_contract_manifest().operations:
        definitions = entry.request_json_schema.get("$defs", {})
        assert isinstance(definitions, dict)
        served += OutputLanguage.__name__ in definitions
        assert not [path for path in entry.request_described_paths if OutputLanguage.__name__ in path]
    assert served
