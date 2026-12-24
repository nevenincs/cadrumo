"""Every registered operation's search row signs its payload from its own request schema."""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import cache

import pytest

from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1
from cadrumo_mcp.mcp.operation_discovery import operation_summary
from cadrumo_mcp.mcp.payload_signature import SIGNATURE_MAX
from cadrumo_mcp.mcp.runtime_admission import McpAdmission
from dev.operation_contract_manifest.tests.test_operation_catalogue import production_operation_registry

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_FIELD = re.compile(r"(?:^|, )(\w+)(\??): ")


@cache
def _descriptions() -> Mapping[str, OperationPublicDefinitionDescriptionV1]:
    registry = production_operation_registry()
    ids = (item.contract.definition_id for item in registry.public_registrations)
    return {definition_id: registry.describe_public_definition(definition_id) for definition_id in ids}


def _signature(definition_id: str) -> object:
    row = operation_summary(_descriptions()[definition_id], admission=McpAdmission.ATTENDED, language="en")
    return row["signature"]


def test_every_signature_names_the_schemas_own_fields_and_fits_the_line() -> None:
    signed = 0
    for definition_id, description in _descriptions().items():
        row = operation_summary(description, admission=McpAdmission.ATTENDED, language="en")
        if description.contract.transient_financial_operand is not None:
            # What the caller gives is the typed operator input, not this registered request.
            assert "signature" not in row, definition_id
            continue
        signed += 1
        line = row["signature"]
        assert isinstance(line, str) and len(line) <= SIGNATURE_MAX, definition_id
        schema = description.request_json_schema
        required = schema.get("required", [])
        properties = schema["properties"]
        assert isinstance(required, list) and isinstance(properties, dict)
        order = [*required, *(name for name in properties if name not in required)]
        expected = [(name, "" if name in required else "?") for name in order if name != "profile_id"]
        shown = _FIELD.findall(line)
        # A cut line shows the leading fields and says that it was cut; a whole one shows them all.
        assert shown == expected[: len(shown)], definition_id
        assert line.endswith(", …") if len(shown) < len(expected) else not line.endswith(", …"), definition_id
    assert signed > 0


@pytest.mark.parametrize(
    ("definition_id", "signature"),
    [
        ("modelo.compare", "modelo: str, years: [int]"),
        ("live.verify.tgvi", "nif?: str, expected?: 'valid'|'invalid'|'unknown'"),
    ],
)
def test_a_small_request_is_signed_whole(definition_id: str, signature: str) -> None:
    assert _signature(definition_id) == signature


def test_a_large_request_is_cut_and_still_names_what_must_be_given() -> None:
    line = _signature("ledger.add")

    assert isinstance(line, str)
    assert line.startswith(
        "booked_date: str, amount: str, direction: 'INCOMING'|'OUTGOING'|'INTERNAL_TRANSFER', description: str, "
    )
    assert line.endswith(", …")
