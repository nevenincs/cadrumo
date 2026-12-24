"""A described request schema accepts and refuses exactly the payloads the registered one does.

``describe`` serves a request schema without what only a frontend's form reads
and without what a payload never turns on. Whatever is left out, an agent composes its payload from what it is shown, so
the served schema and the registered one are each held to the same table of
payloads by a JSON Schema validator, never to one another's text. The
contracts are the shipped ones.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from functools import cache
from typing import Any, Final
from uuid import UUID

import pytest
from jsonschema import Draft202012Validator
from pydantic import JsonValue

from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest
from cadrumo.application.operations.form_field_annotation import OPERATION_FORM_FIELD_SCHEMA_KEY
from cadrumo.core.decimal.grammar import DECIMAL_TEXT_MAX_LENGTH
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.models import OPERATION_FILLED_BY_SCHEMA_KEY

from ..admitted_operations import described_reply
from ..described_request_schema import described_request_schema

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_PROFILE: Final = str(UUID(int=1))
_DIGEST: Final = "a" * 64
_DATE: Final = "0001-01-31"

#: A complete payload of each operation, which every case below changes in one place.
_COMPLETE: Final[Mapping[str, Mapping[str, object]]] = {
    "ledger.add": {
        "profile_id": _PROFILE,
        "booked_date": _DATE,
        "amount": "12.50",
        "direction": "OUTGOING",
        "description": "Compra",
    },
    "ledger.invoice.add": {
        "profile_id": _PROFILE,
        "kind": "issued",
        "counterparty_name": "Cliente",
        "counterparty_country": "ES",
        "invoice_number": "1",
        "issued_at": _DATE,
        "currency": "EUR",
    },
    "ledger.list": {"profile_id": _PROFILE},
    "ledger.update": {
        "profile_id": _PROFILE,
        "transaction_id": "a",
        "patch": {"amount": "84.50"},
        "patch_fields": ["amount"],
    },
    "user-profile.patch": {"profile_id": _PROFILE, "expected_revision": 1, "expected_content_digest": _DIGEST},
}

_LINE: Final = {
    "description": "Servicio",
    "quantity": {"decimal": "1"},
    "unit_price": {"decimal": "10.00"},
    "subtotal": {"decimal": "10.00"},
    "iva_rate": "RATE_21",
    "iva_amount": {"decimal": "2.10"},
}

#: The fields of each operation, the values each accepts and the values each refuses.
_VALUES: Final[Mapping[str, Mapping[str, tuple[tuple[object, ...], tuple[object, ...]]]]] = {
    "ledger.add": {
        "amount": (
            ("0", "12", "-1", "1" * DECIMAL_TEXT_MAX_LENGTH),
            ("", "12,50", "1.", "abc", None, 12, "1" * (DECIMAL_TEXT_MAX_LENGTH + 1)),
        ),
        "booked_date": ((_DATE, "x" * 16), ("", "x" * 17, None, 1)),
        "direction": (("INCOMING", "OUTGOING", "INTERNAL_TRANSFER"), ("incoming", "", None)),
        "description": (("x", "x" * 4096), ("", "   ", "x" * 4097, None)),
        "business_classification": (
            ("BUSINESS", "PERSONAL", "MIXED", "NOT_YET_PROCESSED"),
            ("business", "", None),
        ),
        "output_language": (("es", "en", "ca", "hu"), ("fr", "ES", "", None)),
        "value_date": ((None, _DATE), ("", "x" * 17, 1)),
        "category_id": ((None, "x", "x" * 256), ("", "x" * 257, 1)),
        "iva_rate": ((None, "0.21"), ("", "21%", 0.21)),
        "taxable_base": ((None, "-1.00"), ("", "1,00", [])),
        "counterparty": ((None, "", "x" * 4096), ("x" * 4097, 1)),
        "counterparty_country": ((None, "ES"), ("", "E", "ESP", 1)),
        "counterparty_identification_state": ((None, "FR"), ("", "FRA", 1)),
        "irpf_category": ((None, "", "x" * 4096), ("x" * 4097, False)),
        "currency": (("EUR", "x" * 16), ("", "x" * 17, None)),
        "attachment_ids": (([], ["a"], ["a", "b"]), ([""], ["x" * 257], [None], "a", None)),
        "notes": (("", "x" * 4096), ("x" * 4097, None)),
        "own_account_id": ((None,), ("", 1)),
        "actor": ((None, "", "x" * 64), ("x" * 65, 1)),
        "profile_id": ((_PROFILE,), (None, 1)),
    },
    "ledger.invoice.add": {
        "kind": (("issued", "received"), ("other", "", None)),
        "currency": (("EUR",), ("eur", "EURO", "", None)),
        "counterparty_country": (("ES",), ("E", "ESP", None)),
        "operation_type": ((None, *"EHMSTRAIDC"), ("X", "e", "")),
        "iva_category": ((None, "x", "x" * 128), ("", "x" * 129)),
        "operation_date": ((None, _DATE), (1, [])),
        "taxable_base": ((None, {"decimal": "10.00"}), ("10.00", {"decimal": ""}, {"decimal": "1", "x": 1}, {})),
        "art_80_tres_obligations_attested": ((None, True, False), ("true", 1)),
        "business_premises_lease": (
            (None, {}, {"referencia_catastral": None}, {"situacion_inmueble": "1"}),
            ({"situacion_inmueble": ""}, {"referencia_catastral": "x" * 33}, {"other": 1}, []),
        ),
        "lines": (
            ([], [_LINE], [{**_LINE, "key": None}]),
            (
                None,
                [{}],
                [{**_LINE, "iva_rate": ""}],
                [{**_LINE, "iva_rate": None}],
                [{**_LINE, "key": ""}],
                [{**_LINE, "description": "x" * 4097}],
                [{**_LINE, "other": 1}],
            ),
        ),
    },
    "ledger.update": {
        "patch": (
            (
                *({"amount": amount} for amount in ("84.50", "84.5", "84", "0.50")),
                {"iva_rate": "0.210", "taxable_base": "-84.50", "iva_amount": None},
            ),
            tuple({"amount": amount} for amount in ("84,50", "84.", ".5", "+84.5", "8.4e1", "", 84.5)),
        ),
    },
    "ledger.list": {
        "sort_by": (
            (
                None,
                "date",
                "value_date",
                "amount",
                "description",
                "created_at",
                "modified_at",
                "classified_at",
                "lifecycle_state",
                "classification",
            ),
            ("Date", "", 1),
        ),
        "sort_order": (("asc", "desc"), ("ASC", "", None)),
        "limit": ((1, 500), (0, 501, None, "1", 1.5)),
        "cursor": ((None, "x", "x" * 512), ("", "x" * 513)),
        "filters": (([], ["a"]), (None, "a", [1])),
        "group": ((None, ""), (1,)),
        "by_group": ((True, False), (None, "true", 1)),
    },
    "user-profile.patch": {
        "expected_revision": ((1, 2), (0, None, "1")),
        "expected_content_digest": ((_DIGEST,), ("a" * 63, "A" * 64, "a" * 65, "", None)),
        "colegio_concertado": ((None, True), ("true", 0)),
        "values": (
            ([], [{"question_id": "q", "value": ""}]),
            (
                None,
                [{"question_id": "", "value": "v"}],
                [{"question_id": "x" * 129, "value": "v"}],
                [{"question_id": "q", "value": None}],
                [{"question_id": "q"}],
                [{"question_id": "q", "value": "v"}] * 257,
            ),
        ),
    },
}


@cache
def _registered(definition_id: str) -> dict[str, Any]:
    return dict(load_operation_contract_manifest().entries[definition_id].request_json_schema)


@cache
def _served(definition_id: str) -> dict[str, Any]:
    description = load_operation_contract_manifest().entries[definition_id].description
    schema = described_reply(description, language="en")["description"]["request_json_schema"]
    assert isinstance(schema, dict)
    return schema


def _payloads(definition_id: str) -> Iterator[tuple[object, bool]]:
    """Yield each payload of the table with whether the operation's request takes its shape."""
    complete = _COMPLETE[definition_id]
    yield dict(complete), True
    yield {**complete, "unknown_field": "x"}, False
    yield [], False
    for required in complete:
        yield {name: value for name, value in complete.items() if name != required}, False
    for name, (accepted, refused) in _VALUES[definition_id].items():
        yield from (({**complete, name: value}, True) for value in accepted)
        yield from (({**complete, name: value}, False) for value in refused)


@pytest.mark.parametrize("definition_id", sorted(_VALUES))
def test_the_served_schema_takes_and_refuses_what_the_registered_one_does(definition_id: str) -> None:
    registered, served = (Draft202012Validator(read(definition_id)) for read in (_registered, _served))
    for payload, accepted in _payloads(definition_id):
        assert registered.is_valid(payload) is accepted, payload
        assert served.is_valid(payload) is accepted, payload


#: Values each field of each operation is tried with, beside the ones its own limits suggest.
_PROBES: Final = (
    None,
    True,
    0,
    1,
    -1,
    1.5,
    "",
    " ",
    "a",
    "1",
    "-1.5",
    "a:b",
    _DATE,
    _PROFILE,
    _DIGEST,
    [],
    [None],
    [""],
    ["a"],
    [1],
    {},
    {"decimal": "1"},
    {"decimal": ""},
    {"decimal": None},
    {"unknown_field": 1},
)


def _limits(schema: object) -> Iterator[object]:
    """Yield the values at and just past every limit a schema states, and every member it enumerates."""
    if isinstance(schema, list):
        for member in schema:
            yield from _limits(member)
    if not isinstance(schema, dict):
        return
    for keyword, value in schema.items():
        if keyword in {"minLength", "maxLength"}:
            yield from ("1" * length for length in (value - 1, value, value + 1) if length >= 0)
        elif keyword in {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}:
            yield from (value - 1, value, value + 1)
        elif keyword == "enum":
            yield from value
        else:
            yield from _limits(value)


def _fields(schema: Mapping[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """Return every field of the request and of each model it names, with the definitions it may refer to."""
    models = {"": schema, **schema.get("$defs", {})}
    return {
        (model, name): {**field, "$defs": schema.get("$defs", {})}
        for model, declared in models.items()
        for name, field in declared.get("properties", {}).items()
    }


def test_every_field_of_every_shipped_operation_takes_and_refuses_the_same_values() -> None:
    verdicts = {True: 0, False: 0}
    for definition_id in load_operation_contract_manifest().entries:
        registered, served = _fields(_registered(definition_id)), _fields(_served(definition_id))
        assert served.keys() == registered.keys(), definition_id
        for place, field in registered.items():
            before, after = Draft202012Validator(field), Draft202012Validator(served[place])
            stated = {key: value for key, value in field.items() if key != "$defs"}
            for value in (*_PROBES, *_limits(stated)):
                accepted = before.is_valid(value)
                verdicts[accepted] += 1
                assert after.is_valid(value) is accepted, (definition_id, place, value)
    assert min(verdicts.values()) > 1_000


def test_a_schema_is_shown_without_what_no_payload_turns_on() -> None:
    registered: dict[str, JsonValue] = {
        "title": "Request",
        "type": "object",
        "properties": {
            "title": {"type": "string", "minLength": 1, "pattern": r"\S"},
            "note": {"anyOf": [{"type": "string", "maxLength": 9}, {"type": "null"}], "default": None},
        },
        "required": ["title"],
        "$defs": {"Nested": {"title": "Nested", "type": "string"}},
    }

    assert described_request_schema(registered) == {
        "type": "object",
        "properties": {
            "title": {"type": "string", "pattern": r"\S"},
            "note": {"type": ["string", "null"], "maxLength": 9},
        },
        "required": ["title"],
        "$defs": {"Nested": {"type": "string"}},
    }


@pytest.mark.parametrize(
    "stated",
    [
        # A null these would admit beside a type list is not among their values.
        {"anyOf": [{"type": "string", "enum": ["a"]}, {"type": "null"}]},
        {"anyOf": [{"type": "string", "const": "a"}, {"type": "null"}]},
        {"anyOf": [{"$ref": "#/$defs/Nested"}, {"type": "null"}]},
        {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]},
        # The outer limit binds both branches; the inner one binds its own.
        {"anyOf": [{"type": "string", "maxLength": 9}, {"type": "null"}], "maxLength": 3},
        # The pattern takes the empty text, which the minimum length refuses.
        {"type": "string", "minLength": 1, "pattern": "^[0-9]*$"},
        {"type": "string", "minLength": 2, "pattern": r"\S"},
        # A default that is a value tells an agent what leaving the field out means.
        {"type": "string", "default": "EUR"},
        # A tag's value may be any word, a keyword's name among them.
        {"discriminator": {"propertyName": "kind", "mapping": {"title": "#/$defs/Nested"}}, "oneOf": []},
    ],
)
def test_what_bears_on_the_payload_is_shown_as_registered(stated: dict[str, JsonValue]) -> None:
    registered: dict[str, JsonValue] = {"type": "object", "properties": {"field": stated}}

    assert described_request_schema(registered) == registered


def test_a_required_field_keeps_the_null_default_it_states() -> None:
    registered: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"field": {"default": None}},
        "required": ["field"],
    }

    assert described_request_schema(registered) == registered


def test_no_described_operation_serves_what_only_a_form_reads() -> None:
    marks = (OPERATION_FORM_FIELD_SCHEMA_KEY, OPERATION_FILLED_BY_SCHEMA_KEY)
    marked = {mark: 0 for mark in marks}
    for definition_id in load_operation_contract_manifest().entries:
        for mark in marks:
            marked[mark] += mark in json.dumps(_registered(definition_id))
            assert mark not in json.dumps(_served(definition_id)), definition_id
    # The registered schemas still carry them for the frontends that build a form.
    assert all(marked.values())


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_a_described_movement_keeps_every_field_and_its_words(language: OutputLanguage) -> None:
    entry = load_operation_contract_manifest().entries["ledger.add"]
    served = described_reply(entry.description, language=language.value)["description"]["request_json_schema"]

    assert list(served["properties"]) == list(_registered("ledger.add")["properties"])
    assert served["additionalProperties"] is False
    worded = {name for name, field in served["properties"].items() if field.get("description")}
    assert {"category_id", "irpf_category", "iva_rate"} <= worded
