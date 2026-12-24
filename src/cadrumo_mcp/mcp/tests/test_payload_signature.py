"""The one-line payload signature says what a request schema says, and no more than fits on the line."""

from __future__ import annotations

from collections.abc import Iterator
from enum import StrEnum
from typing import Literal
from uuid import UUID

import pytest
from pydantic import BaseModel, JsonValue, TypeAdapter, create_model

from ..payload_signature import SIGNATURE_MAX, payload_signature

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


class _Kind(StrEnum):
    FIRST = "first"
    SECOND = "second"


class _Row(BaseModel):
    amount: str


class _Request(BaseModel):
    limit: int | None = None
    profile_id: UUID
    kind: _Kind
    fixed: Literal["only"] = "only"
    rows: tuple[_Row, ...]
    nullable: str | None
    flag: bool = False


def _schema(model: type[BaseModel]) -> dict[str, JsonValue]:
    return TypeAdapter(dict[str, JsonValue]).validate_python(model.model_json_schema())


def test_required_fields_come_first_and_an_optional_one_is_marked() -> None:
    assert payload_signature(_schema(_Request)) == (
        "profile_id: uuid, kind: 'first'|'second', rows: [object], nullable: str|null, "
        "limit?: int, fixed?: 'only', flag?: bool"
    )


def test_a_field_the_session_fills_is_left_out() -> None:
    assert "profile_id" not in payload_signature(_schema(_Request), omit={"profile_id"})


def test_a_request_without_fields_has_an_empty_signature() -> None:
    assert payload_signature(_schema(create_model("Empty"))) == ""


def _wide(count: int) -> Iterator[str]:
    return (f"field_number_{index}" for index in range(count))


def test_a_long_request_is_cut_after_a_whole_field_with_its_required_fields_kept() -> None:
    properties: dict[str, JsonValue] = {name: {"type": "integer"} for name in _wide(40)}
    schema: dict[str, JsonValue] = {
        "properties": {**properties, "needed": {"type": "string"}},
        "required": ["needed"],
    }

    line = payload_signature(schema)

    assert len(line) <= SIGNATURE_MAX
    *shown, cut = line.split(", ")
    assert cut == "…"
    assert shown[0] == "needed: str"
    assert shown[1:] == [f"{name}?: int" for name in _wide(len(shown) - 1)]


def test_a_long_choice_is_cut_after_a_whole_value_and_leaves_room_for_the_next_field() -> None:
    values = [f"value_{index}" for index in range(40)]
    schema: dict[str, JsonValue] = {
        "properties": {"choice": {"enum": list(values)}, "after": {"type": "string"}},
        "required": ["choice", "after"],
    }

    choice, after = payload_signature(schema).split(", ")

    *shown, cut = choice.removeprefix("choice: ").split("|")
    assert cut == "…"
    assert shown == [f"'{value}'" for value in values[: len(shown)]]
    assert after == "after: str"
