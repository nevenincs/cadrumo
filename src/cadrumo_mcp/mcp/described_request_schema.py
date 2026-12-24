"""The request schema an agent is shown: the registered one, stated in fewer words.

A registered request schema serves several frontends and is fingerprinted into
its operation's contract. An agent pays for every byte ``describe`` returns
and only composes a payload from it, so what says nothing about which payloads
the operation takes is left out here: the marks a frontend's form reads, the
class names pydantic titles a model with, the null default of a field that may
be left out, and a minimum length the field's own pattern already implies. A
value that may be null is stated as one type list in place of two branches.

The schema shown accepts and refuses exactly the payloads the registered one
does. A null type therefore always stays: some operations read a field left
out and a field sent as null differently.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

from pydantic import JsonValue

from cadrumo.application.operations.form_field_annotation import OPERATION_FORM_FIELD_SCHEMA_KEY
from cadrumo.application.operations.request_schema_wording import DATA_KEYWORDS, NAMED_SCHEMA_KEYWORDS
from cadrumo.core.models import OPERATION_FILLED_BY_SCHEMA_KEY

#: What a schema tells the frontends that build a form from it: over this protocol the caller states every field.
_FRONTEND_KEYWORDS: Final = frozenset({OPERATION_FILLED_BY_SCHEMA_KEY, OPERATION_FORM_FIELD_SCHEMA_KEY})

#: Members that hold data rather than a schema. A discriminator maps tag values, which are not keywords.
_DATA_MEMBERS: Final = DATA_KEYWORDS | {"discriminator"}

#: Keywords that constrain values of one type and pass every other, so a null beside them stays accepted.
_TYPE_BOUND_KEYWORDS: Final = frozenset(
    {
        "type",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "items",
        "prefixItems",
        "minItems",
        "maxItems",
        "uniqueItems",
    }
)

_NULL_BRANCH: Final[JsonValue] = {"type": "null"}


def described_request_schema(schema: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Return a copy of a registered request schema without what does not bear on which payloads it accepts."""
    required = schema.get("required")
    required_names = required if isinstance(required, list) else []
    shown: dict[str, JsonValue] = {}
    for key, value in schema.items():
        if key in _FRONTEND_KEYWORDS or (key == "title" and isinstance(value, str)):
            continue
        if key in _DATA_MEMBERS:
            shown[key] = value
        elif key in NAMED_SCHEMA_KEYWORDS and isinstance(value, dict):
            shown[key] = {
                name: _described_member(member, omissible=key == "properties" and name not in required_names)
                for name, member in value.items()
            }
        else:
            shown[key] = _described_value(value)
    if _pattern_implies_minimum_length(shown):
        del shown["minLength"]
    return _with_null_as_a_type(shown)


def _described_value(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return described_request_schema(value)
    return [_described_value(member) for member in value] if isinstance(value, list) else value


def _described_member(value: JsonValue, *, omissible: bool) -> JsonValue:
    shown = _described_value(value)
    if omissible and isinstance(shown, dict) and "default" in shown and shown["default"] is None:
        del shown["default"]
    return shown


def _pattern_implies_minimum_length(schema: Mapping[str, JsonValue]) -> bool:
    """Return whether a minimum length of one refuses only the empty text, which the pattern refuses too."""
    pattern = schema.get("pattern")
    return schema.get("minLength") == 1 and isinstance(pattern, str) and re.search(pattern, "") is None


def _with_null_as_a_type(schema: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """State ``anyOf: [X, null]`` as X with null among its types, where that accepts the same values."""
    branches = schema.get("anyOf")
    if not isinstance(branches, list) or len(branches) != 2 or _NULL_BRANCH not in branches:
        return schema
    stated = branches[1] if branches[0] == _NULL_BRANCH else branches[0]
    if not isinstance(stated, dict) or not stated.keys() <= _TYPE_BOUND_KEYWORDS or stated.keys() & schema.keys():
        return schema
    stated_type = stated.get("type")
    if not isinstance(stated_type, str) or stated_type == "null":
        return schema
    others = {key: value for key, value in schema.items() if key != "anyOf"}
    return {**stated, "type": [stated_type, "null"], **others}


__all__ = ["described_request_schema"]
