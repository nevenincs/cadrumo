"""Registered person-only acts, and the policy table that decides who may run each registered operation.

A person-only act is refused to an agent with ``person_act_required``. The acts
are credentials and secrets, access management and the live AEAT Sede browser,
because each hands over what proves the person's identity or acts in their name
at the tax authority, and the few desktop acts that read a file the person
picks there, write the profile's archive or finish creating the profile.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from functools import cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from cadrumo_client.contracts.service_access import PeerClass

from ...core.operations import OperationFrontendProjection
from ..user_profile.access_contracts import SessionKind
from .contract_manifest import load_operation_contract_manifest
from .person_act_declaration import OperationPersonAct

if TYPE_CHECKING:
    from .operation_definition import OperationDefinition
    from .registry import OperationRegistry


@cache
def declared_persons_acts() -> frozenset[str]:
    """Return every registered operation whose definition declares it a person's act, by definition id.

    Read from the shipped contract manifest, which records each definition's
    declaration and is admitted only while the definitions reproduce it.
    """
    return frozenset(
        entry.contract.definition_id
        for entry in load_operation_contract_manifest().operations
        if entry.person_act is not OperationPersonAct.NONE
    )


def operation_is_persons_act(definition_id: str, *, ephemeral_secret_required: bool) -> bool:
    """Tell from its id, or its public contract, whether an operation is the person's own act.

    A client that holds only public contracts uses this to leave such an act out
    before asking. It reads the same declaration the runtime decides on, so
    every act the runtime refuses to a delegated session is named here; an
    operation that takes an ephemeral secret is always one.
    """
    return ephemeral_secret_required or definition_id in declared_persons_acts()


PERSONS_FRONTENDS: Final = frozenset(
    {OperationFrontendProjection.CLI, OperationFrontendProjection.TUI, OperationFrontendProjection.DESKTOP}
)
"""The frontends a person works in, and the only ones on which a person's act is taken.

Every other frontend is an delegated client's, including one added later: it reaches no
person's act until it is named here.
"""


def is_persons_frontend(frontend: OperationFrontendProjection) -> bool:
    """Tell whether ``frontend`` is one the person works in, where the person's own acts are open."""
    return frontend in PERSONS_FRONTENDS


class OperationPolicyRow(StrEnum):
    """Who may run a registered operation, decided on session kind and verified peer class alone."""

    OPEN = "open"
    """Any admitted session within its scope; the only row a scope of all eligible operations covers."""
    PERSONS_ACT = "persons_act"
    """A ``HUMAN`` session on the desktop application or on a local client the person works in."""
    DESKTOP_PERSONS_ACT = "desktop_persons_act"
    """A ``HUMAN`` session on the verified desktop application, and nothing else."""


_PERSONS_PEERS: Final[Mapping[OperationPolicyRow, frozenset[PeerClass]]] = MappingProxyType(
    {
        OperationPolicyRow.PERSONS_ACT: frozenset({PeerClass.DESKTOP_APPLICATION, PeerClass.LOCAL_CLIENT}),
        OperationPolicyRow.DESKTOP_PERSONS_ACT: frozenset({PeerClass.DESKTOP_APPLICATION}),
    }
)


_DECLARED_ROWS: Final[Mapping[OperationPersonAct, OperationPolicyRow]] = MappingProxyType(
    {
        OperationPersonAct.NONE: OperationPolicyRow.OPEN,
        OperationPersonAct.PERSONS: OperationPolicyRow.PERSONS_ACT,
        OperationPersonAct.DESKTOP_PERSONS: OperationPolicyRow.DESKTOP_PERSONS_ACT,
    }
)


def operation_policy_row(definition: OperationDefinition) -> OperationPolicyRow:
    """Return the one row of a registered operation, read from its definition's declaration alone.

    A definition cannot be built without the declaration, so every operation the
    registry holds has exactly one row and none is open by omission.
    """
    return _DECLARED_ROWS[definition.person_act]


def registered_operation_policy_row(registry: OperationRegistry, definition_id: str) -> OperationPolicyRow:
    """Return the row of one registered operation from its declared act; an unregistered one raises ``KeyError``.

    A manifest-backed registry answers from the manifest, so an access decision
    never composes the operation family it is deciding about.
    """
    return _DECLARED_ROWS[registry.declared_person_act(definition_id)]


def operation_policy_table(registry: OperationRegistry) -> Mapping[str, OperationPolicyRow]:
    """Return the row of every operation the live registry holds, by definition id."""
    return MappingProxyType(
        {definition_id: _DECLARED_ROWS[act] for definition_id, act in registry.declared_person_acts().items()}
    )


def operation_policy_admits(row: OperationPolicyRow, *, kind: SessionKind | None, peer: PeerClass) -> bool:
    """Tell whether a session of ``kind`` on a connection of verified class ``peer`` may run an operation of ``row``.

    ``kind`` is ``None`` for a session of no person kind, such as one a key
    admitted through the door. The frontend a client names is not an input.
    """
    if row is OperationPolicyRow.OPEN:
        return True
    return kind is SessionKind.HUMAN and peer in _PERSONS_PEERS[row]


def eligible_for_outside_agent(row: OperationPolicyRow) -> bool:
    """Tell whether a scope of all eligible operations covers an operation of ``row``."""
    return row is OperationPolicyRow.OPEN


__all__ = [
    "PERSONS_FRONTENDS",
    "OperationPolicyRow",
    "declared_persons_acts",
    "eligible_for_outside_agent",
    "is_persons_frontend",
    "operation_is_persons_act",
    "operation_policy_admits",
    "operation_policy_row",
    "operation_policy_table",
    "registered_operation_policy_row",
]
