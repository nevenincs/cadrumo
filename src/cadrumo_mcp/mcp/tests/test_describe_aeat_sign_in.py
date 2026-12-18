"""Describing a live AEAT read says that it may sign in, and with which providers.

A read through the profile's AEAT session reuses any session it can prove and
otherwise signs in with the configured provider, which for Cl@ve Movil asks the
person to approve it on the phone. The agent learns that from the contract it
is described, never from prose about one operation, and learns from the execute
tool's description what the member means. The contracts are the shipped ones.
"""

from __future__ import annotations

import pytest

from cadrumo.application.live.filed_read_operation import FILED_DISCOVER_DEFINITION_ID
from cadrumo.application.live.justificante_read_operation import JUSTIFICANTE_LIST_DEFINITION_ID
from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest
from cadrumo.core.auth_provider import AuthProviderKind
from cadrumo.core.operator_progress import AEAT_SIGN_IN_PHASE_CODE

from ..admitted_operations import described_reply
from ..protocol_contract import mcp_tool_catalogue

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def _described(definition_id: str) -> dict[str, object]:
    entries = {entry.contract.definition_id: entry for entry in load_operation_contract_manifest().operations}
    reply = described_reply(entries[definition_id].description, language="en")
    contract = reply["description"]["contract"]
    assert isinstance(contract, dict)
    return {str(member): value for member, value in contract.items()}


def test_a_read_through_the_aeat_session_declares_every_provider_it_may_sign_in_with() -> None:
    contract = _described(FILED_DISCOVER_DEFINITION_ID)

    providers = contract["aeat_sign_in"]
    assert isinstance(providers, list)
    assert sorted(providers) == sorted(kind.value for kind in AuthProviderKind)
    assert contract["ephemeral_secret_required"] is False


def test_a_read_of_stored_captures_declares_no_sign_in() -> None:
    contract = _described(JUSTIFICANTE_LIST_DEFINITION_ID)

    assert "aeat_sign_in" not in contract


def test_the_execute_tool_says_what_the_member_means_in_every_language() -> None:
    for language in ("en", "es", "ca", "hu"):
        descriptions = {name: description for name, description, _schema in mcp_tool_catalogue(language)}
        execute = next(description for name, description in descriptions.items() if name.endswith("execute"))
        assert "aeat_sign_in" in execute
        assert "clave_movil" in execute
        assert AEAT_SIGN_IN_PHASE_CODE in execute
