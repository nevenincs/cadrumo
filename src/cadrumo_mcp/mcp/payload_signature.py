"""Write an operation's request schema as one short line: its fields, which may be left out, and their types.

A search row carries the line so that a small request can be composed without
reading the whole schema first. It is generated from the registered request
schema and from nothing else, so it can say less than the schema does but never
something different: a nested object is only ``object``, and a line that would
be too long ends in an ellipsis. ``describe`` returns the schema itself.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Final

from pydantic import JsonValue

SIGNATURE_MAX: Final = 200
"""The most characters one signature takes in a search row."""

_CHOICES_MAX: Final = 60
"""The most characters the listed values of one choice take, so one long list leaves room for the other fields."""

_ELLIPSIS: Final = "…"
_ANY: Final = "any"
_NULL: Final = "null"
_SCALARS: Final[Mapping[str, str]] = {
    "string": "str",
    "integer": "int",
    "number": "number",
    "boolean": "bool",
    "object": "object",
    "null": _NULL,
}
_FORMATS: Final[Mapping[str, str]] = {"uuid": "uuid", "date": "date", "date-time": "datetime"}

type _Schema = Mapping[str, JsonValue]


def payload_signature(schema: _Schema, *, omit: Collection[str] = ()) -> str:
    """Return the request's fields as one line, such as ``period: str, limit?: int``.

    The fields a call must give come first and ``?`` marks one it may leave
    out, each group in the schema's own order. ``omit`` names fields the
    session fills itself. A line longer than :data:`SIGNATURE_MAX` is cut
    after a whole field and ends in an ellipsis.
    """
    properties = _mapping(schema.get("properties"))
    definitions = _mapping(schema.get("$defs"))
    required = schema.get("required")
    needed = [name for name in required if isinstance(name, str)] if isinstance(required, list) else []
    fields = [
        *(f"{name}: {_type(properties[name], definitions)}" for name in needed if name not in omit),
        *(
            f"{name}?: {_type(declared, definitions, optional=True)}"
            for name, declared in properties.items()
            if name not in needed and name not in omit
        ),
    ]
    return _joined(fields, ", ", SIGNATURE_MAX)


def _joined(parts: list[str], separator: str, limit: int) -> str:
    """Join whole parts up to ``limit`` characters, ending in an ellipsis where any is left out."""
    line = separator.join(parts)
    while len(line) > limit:
        parts = parts[:-1]
        line = separator.join([*parts, _ELLIPSIS])
    return line


def _mapping(value: JsonValue | None) -> _Schema:
    empty: dict[str, JsonValue] = {}
    return value if isinstance(value, dict) else empty


def _type(declared: JsonValue, definitions: _Schema, *, optional: bool = False) -> str:
    """Name one declaration's type; an optional field's ``null`` is left out, since leaving the field out says it."""
    node = _mapping(declared)
    reference = node.get("$ref")
    if isinstance(reference, str):
        return _type(definitions[reference.rsplit("/", 1)[-1]], definitions, optional=optional)
    alternatives = node.get("anyOf", node.get("oneOf"))
    if isinstance(alternatives, list):
        named = dict.fromkeys(_type(item, definitions) for item in alternatives)
        if optional and len(named) > 1:
            named.pop(_NULL, None)
        return "|".join(named)
    if "const" in node:
        return _value(node["const"])
    choices = node.get("enum")
    if isinstance(choices, list):
        return _joined([_value(choice) for choice in choices], "|", _CHOICES_MAX)
    kind = node.get("type")
    if kind == "array":
        return f"[{_type(node['items'], definitions) if 'items' in node else _ANY}]"
    if not isinstance(kind, str):
        return _ANY
    return _FORMATS.get(str(node.get("format")), _SCALARS[kind])


def _value(value: JsonValue) -> str:
    """Write a fixed value so that it cannot be read as the name of a type."""
    return f"'{value}'" if isinstance(value, str) else str(value)
