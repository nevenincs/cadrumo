"""The key acts are the signed-in person's on the desktop alone, and no outside agent learns of them."""

from __future__ import annotations

import pytest

from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest
from cadrumo.application.operations.person_act_declaration import OperationPersonAct
from cadrumo.application.operations.person_acts import (
    OperationPolicyRow,
    eligible_for_outside_agent,
    operation_is_persons_act,
    operation_policy_admits,
)
from cadrumo.application.user_profile.access_contracts import SessionKind
from cadrumo.application.user_profile.api_key_administration import (
    API_KEY_ADD_DEFINITION_ID,
    API_KEY_DISPLAY_DEFINITION_ID,
    API_KEY_LIST_DEFINITION_ID,
    API_KEY_REMOVE_DEFINITION_ID,
)
from cadrumo_client.contracts.service_access import PeerClass

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_KEY_ACTS = frozenset(
    {API_KEY_ADD_DEFINITION_ID, API_KEY_LIST_DEFINITION_ID, API_KEY_DISPLAY_DEFINITION_ID, API_KEY_REMOVE_DEFINITION_ID}
)


def test_every_key_act_ships_as_the_desktop_persons_act_and_stays_off_every_agent_surface() -> None:
    shipped = {
        entry.contract.definition_id: entry
        for entry in load_operation_contract_manifest().operations
        if entry.contract.definition_id in _KEY_ACTS
    }
    assert shipped.keys() == _KEY_ACTS
    for definition_id, entry in shipped.items():
        assert entry.person_act is OperationPersonAct.DESKTOP_PERSONS
        assert not entry.contract.ephemeral_secret_required
        # MCP discovery and admission leave out every act this answers for.
        assert operation_is_persons_act(definition_id, ephemeral_secret_required=False)

    row = OperationPolicyRow.DESKTOP_PERSONS_ACT
    assert not eligible_for_outside_agent(row)
    assert operation_policy_admits(row, kind=SessionKind.HUMAN, peer=PeerClass.DESKTOP_APPLICATION)
    for peer in PeerClass:
        for kind in (*SessionKind, None):
            if (kind, peer) != (SessionKind.HUMAN, PeerClass.DESKTOP_APPLICATION):
                assert not operation_policy_admits(row, kind=kind, peer=peer)
