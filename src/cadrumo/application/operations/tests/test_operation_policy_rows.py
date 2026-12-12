"""Who may run an operation of each policy row, decided on session kind and verified peer class alone."""

from __future__ import annotations

import pytest

from cadrumo_client.contracts.service_access import PeerClass

from ...user_profile.access_contracts import SessionKind
from ..person_acts import OperationPolicyRow, eligible_for_outside_agent, operation_policy_admits

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_KINDS: tuple[SessionKind | None, ...] = (*SessionKind, None)
"""Every session kind, and ``None`` for a session of no person kind such as a key-admitted one."""

_ADMITTED: dict[OperationPolicyRow, set[tuple[SessionKind | None, PeerClass]]] = {
    OperationPolicyRow.OPEN: {(kind, peer) for kind in _KINDS for peer in PeerClass},
    OperationPolicyRow.PERSONS_ACT: {
        (SessionKind.HUMAN, PeerClass.DESKTOP_APPLICATION),
        (SessionKind.HUMAN, PeerClass.LOCAL_CLIENT),
    },
    OperationPolicyRow.DESKTOP_PERSONS_ACT: {(SessionKind.HUMAN, PeerClass.DESKTOP_APPLICATION)},
}
"""The admitted pairs of each row, written out by hand from the rule rather than read from the code."""


def test_every_row_has_its_expected_admissions() -> None:
    assert set(_ADMITTED) == set(OperationPolicyRow)


@pytest.mark.parametrize("row", list(OperationPolicyRow))
@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("peer", list(PeerClass))
def test_the_table_admits_exactly_its_pairs(row: OperationPolicyRow, kind: SessionKind | None, peer: PeerClass) -> None:
    assert operation_policy_admits(row, kind=kind, peer=peer) is ((kind, peer) in _ADMITTED[row])


@pytest.mark.parametrize(
    "kind",
    [SessionKind.ATTENDED, SessionKind.API_KEY, None],
    ids=["service tree or attended", "automation key", "key admitted"],
)
@pytest.mark.parametrize("row", [OperationPolicyRow.PERSONS_ACT, OperationPolicyRow.DESKTOP_PERSONS_ACT])
def test_no_session_but_the_persons_takes_a_persons_act_on_any_peer(
    row: OperationPolicyRow, kind: SessionKind | None
) -> None:
    assert not any(operation_policy_admits(row, kind=kind, peer=peer) for peer in PeerClass)


@pytest.mark.parametrize("peer", [PeerClass.DOOR, PeerClass.SERVICE, PeerClass.SERVICE_TREE])
@pytest.mark.parametrize("row", [OperationPolicyRow.PERSONS_ACT, OperationPolicyRow.DESKTOP_PERSONS_ACT])
def test_a_human_session_on_a_peer_that_is_not_the_persons_takes_no_persons_act(
    row: OperationPolicyRow, peer: PeerClass
) -> None:
    assert not operation_policy_admits(row, kind=SessionKind.HUMAN, peer=peer)


def test_the_desktop_acts_are_refused_to_a_human_session_on_the_command_line() -> None:
    """A command-line or TUI process is a local client, whatever frontend it names."""
    assert not operation_policy_admits(
        OperationPolicyRow.DESKTOP_PERSONS_ACT, kind=SessionKind.HUMAN, peer=PeerClass.LOCAL_CLIENT
    )
    assert operation_policy_admits(
        OperationPolicyRow.DESKTOP_PERSONS_ACT, kind=SessionKind.HUMAN, peer=PeerClass.DESKTOP_APPLICATION
    )


def test_only_open_operations_are_eligible_for_an_outside_agent() -> None:
    assert {row for row in OperationPolicyRow if eligible_for_outside_agent(row)} == {OperationPolicyRow.OPEN}
