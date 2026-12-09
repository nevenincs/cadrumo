"""Registered person-only acts, and the policy table that decides who may run each registered operation."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_client.contracts.view_stream import SEDE_VIEW_DEFINITION_ID

from ...core.operations import OperationFrontendProjection
from ..user_profile.access_contracts import SessionKind

if TYPE_CHECKING:
    from .registry import OperationPublicDefinitionContractV1, OperationRegistry

ACCESS_ADMINISTRATION_OPERATIONS: Final = frozenset(
    {
        "user-profile.automation-approve",
        "user-profile.automation-decline",
        "user-profile.automation-inventory",
        "user-profile.automation-renew",
        "user-profile.automation-request",
        "user-profile.automation-rotate",
        "user-profile.automation-scope",
    }
)
"""The registered operations that administer who may reach the profile, by definition id."""

PERSON_DRIVEN_OPERATIONS: Final = frozenset({SEDE_VIEW_DEFINITION_ID})
"""The registered operations the person drives with their own hands, by definition id.

No delegated client discovers, submits or runs them: the person's input is the
operation, and only the desktop window displays and drives it.
"""


def operation_is_persons_act(definition_id: str, *, ephemeral_secret_required: bool) -> bool:
    """Tell whether a registered operation is the person's own act and not an delegated client operation."""
    return (
        ephemeral_secret_required
        or definition_id in ACCESS_ADMINISTRATION_OPERATIONS
        or definition_id in PERSON_DRIVEN_OPERATIONS
    )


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


DESKTOP_PERSONS_ACTS: Final = frozenset[str]()
"""The key, switch, bind, port, clock and session acts, by definition id.

Each is the signed-in person's act in the desktop application alone: it exists
on no command line, in no TUI and on no agent surface. Each such act is named
here when it is registered.
"""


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


def operation_policy_row(contract: OperationPublicDefinitionContractV1) -> OperationPolicyRow:
    """Return the one row of a registered operation, read from its public contract.

    A row is derived and never listed per operation, so every operation the
    registry holds has exactly one, including one an upgrade adds, which is
    open unless it is a person's act.
    """
    if contract.definition_id in DESKTOP_PERSONS_ACTS or contract.definition_id in PERSON_DRIVEN_OPERATIONS:
        return OperationPolicyRow.DESKTOP_PERSONS_ACT
    if operation_is_persons_act(contract.definition_id, ephemeral_secret_required=contract.ephemeral_secret_required):
        return OperationPolicyRow.PERSONS_ACT
    return OperationPolicyRow.OPEN


def operation_policy_table(registry: OperationRegistry) -> Mapping[str, OperationPolicyRow]:
    """Return the row of every operation the live registry holds, by definition id."""
    return MappingProxyType(
        {
            definition.definition_id: operation_policy_row(registry.lookup_public_contract(definition.definition_id))
            for definition in registry.definitions
        }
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
    "ACCESS_ADMINISTRATION_OPERATIONS",
    "DESKTOP_PERSONS_ACTS",
    "PERSONS_FRONTENDS",
    "PERSON_DRIVEN_OPERATIONS",
    "OperationPolicyRow",
    "eligible_for_outside_agent",
    "is_persons_frontend",
    "operation_is_persons_act",
    "operation_policy_admits",
    "operation_policy_row",
    "operation_policy_table",
]
