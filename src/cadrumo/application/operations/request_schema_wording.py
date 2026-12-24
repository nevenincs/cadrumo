"""The words of a registered request schema, served in the reader's language.

A request schema is a protocol shape, fingerprinted into its operation's
contract and carried by every frame that describes the operation. It carries
no prose: the descriptions pydantic writes from model docstrings and
``Field(description=...)`` are developer documentation in one language, and
the humanised property titles it derives from field names are English too.
:func:`text_free_json_schema` removes both before the schema is fingerprinted.

What a reader sees is worded at the serving edge. Each position a model
documents has a catalogue key derived from the operation's identity and the
position's path. The request itself is worded by the operation's own
description, ``operation.definition.<identity>.description``, the sentence that
says what the operation does for a person; a request model's docstring is
written for developers. Every other position sits under
``operation.definition.<identity>.request``:

- ``field.<name>.description`` words one of the request's fields;
- ``model.<Model>.summary`` and ``model.<Model>.field.<name>.description``
  word a nested model the schema names under ``$defs`` and its fields.

The typed operator input a financial operand's frontend submits in place of
its request is one schema for every such operation, so its words sit once
under :data:`OPERATOR_INPUT_WORDING_PREFIX` with the same paths, ``summary``
wording the input model itself.

:func:`worded_json_schema` fills a copy of a text-free schema with those
words in the reader's language; a position whose key is absent stays bare.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy

from ...core.i18n.render import lookup_translation
from ...core.type_guards import is_object_list, is_str_keyed_dict

#: Where the typed operator input's words sit in every catalogue.
OPERATOR_INPUT_WORDING_PREFIX = "operation.operator_input"

#: The path of a schema's own model, as against a field or a nested model.
_ROOT_SUMMARY = "summary"

#: Keywords whose values are data, never schemas: their members are not walked.
DATA_KEYWORDS = frozenset({"const", "default", "enum", "examples"})

#: Keywords whose values map names to schemas; the names are not keywords.
NAMED_SCHEMA_KEYWORDS = frozenset({"$defs", "dependentSchemas", "patternProperties", "properties"})


def text_free_json_schema(schema: Mapping[str, object]) -> dict[str, object]:
    """Return ``schema`` without its descriptions and its properties' derived titles.

    A model's own ``title`` is its class name, a token a frontend may match,
    so it stays; a property's title only restates its field name in words.
    """
    return _text_free_node(schema, property_node=False)


def described_request_paths(schema: Mapping[str, object]) -> dict[str, str]:
    """Return each documented position of a worded request schema, by key path, with its source text.

    Raises:
        ValueError: A description sits where no key path names it, so it
            could never be served.
    """
    paths: dict[str, str] = {}
    _collect_model(schema, "", paths)
    definitions = schema.get("$defs")
    if is_str_keyed_dict(definitions):
        for name, definition in definitions.items():
            if is_str_keyed_dict(definition):
                _collect_model(definition, f"model.{name}.", paths)
    if _description_count(schema) != len(paths):
        raise ValueError("a request schema describes a position no catalogue key names")
    return paths


def request_wording_prefix(definition_id: str) -> str:
    """Return the catalogue prefix under which an operation's request schema is worded."""
    return f"operation.definition.{definition_id}.request"


def request_description_key(definition_id: str, path: str) -> str:
    """Return the catalogue key that words one documented position of an operation's request."""
    if path == _ROOT_SUMMARY:
        return f"operation.definition.{definition_id}.description"
    return f"{request_wording_prefix(definition_id)}.{path}"


def worded_request_schema(definition_id: str, schema: Mapping[str, object], *, language: str) -> dict[str, object]:
    """Return a copy of a text-free request schema with every keyed position worded in ``language``."""
    return worded_json_schema(
        schema,
        prefix=request_wording_prefix(definition_id),
        language=language,
        summary_key=request_description_key(definition_id, _ROOT_SUMMARY),
    )


def worded_json_schema(
    schema: Mapping[str, object], *, prefix: str, language: str, summary_key: str | None = None
) -> dict[str, object]:
    """Return a copy of a text-free schema with every position keyed under ``prefix`` worded in ``language``.

    ``summary_key``, where given, words the schema's own model in place of the
    ``summary`` key under ``prefix``.
    """
    worded = deepcopy(dict(schema))
    _word_model(worded, prefix, "", language, summary_key=summary_key)
    definitions = worded.get("$defs")
    if is_str_keyed_dict(definitions):
        for name, definition in definitions.items():
            if is_str_keyed_dict(definition):
                _word_model(definition, prefix, f"model.{name}.", language)
    return worded


def _text_free_node(node: Mapping[str, object], *, property_node: bool) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in node.items():
        if (key == "description" or (key == "title" and property_node)) and isinstance(value, str):
            continue
        if key in DATA_KEYWORDS:
            result[key] = deepcopy(value)
        elif key in NAMED_SCHEMA_KEYWORDS and is_str_keyed_dict(value):
            result[key] = {
                name: _text_free_value(member, property_node=key == "properties") for name, member in value.items()
            }
        else:
            result[key] = _text_free_value(value, property_node=False)
    return result


def _text_free_value(value: object, *, property_node: bool) -> object:
    if is_str_keyed_dict(value):
        return _text_free_node(value, property_node=property_node)
    if is_object_list(value):
        return [_text_free_value(member, property_node=False) for member in value]
    return value


def _collect_model(model: Mapping[str, object], prefix: str, paths: dict[str, str]) -> None:
    summary = model.get("description")
    if isinstance(summary, str):
        paths[f"{prefix}summary"] = summary
    properties = model.get("properties")
    if is_str_keyed_dict(properties):
        for name, member in properties.items():
            text = member.get("description") if is_str_keyed_dict(member) else None
            if isinstance(text, str):
                paths[f"{prefix}field.{name}.description"] = text


def _description_count(node: object) -> int:
    if is_object_list(node):
        return sum(_description_count(member) for member in node)
    if not is_str_keyed_dict(node):
        return 0
    count = 0
    for key, value in node.items():
        if key == "description" and isinstance(value, str):
            count += 1
        elif key in NAMED_SCHEMA_KEYWORDS and is_str_keyed_dict(value):
            count += sum(_description_count(member) for member in value.values())
        elif key not in DATA_KEYWORDS:
            count += _description_count(value)
    return count


def _word_model(
    model: dict[str, object], key_prefix: str, prefix: str, language: str, *, summary_key: str | None = None
) -> None:
    summary = lookup_translation(summary_key or f"{key_prefix}.{prefix}{_ROOT_SUMMARY}", locale=language)
    if summary is not None:
        model["description"] = summary
    properties = model.get("properties")
    if not is_str_keyed_dict(properties):
        return
    for name, member in properties.items():
        if not is_str_keyed_dict(member):
            continue
        text = lookup_translation(f"{key_prefix}.{prefix}field.{name}.description", locale=language)
        if text is not None:
            member["description"] = text


__all__ = [
    "DATA_KEYWORDS",
    "NAMED_SCHEMA_KEYWORDS",
    "OPERATOR_INPUT_WORDING_PREFIX",
    "described_request_paths",
    "request_description_key",
    "request_wording_prefix",
    "text_free_json_schema",
    "worded_json_schema",
    "worded_request_schema",
]
