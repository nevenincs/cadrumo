"""Every command that submits a registered profile operation is routed to the profile connection.

A command whose handler submits a registered operation reaches it only through the
runtime's profile connection. Left out of ``PROFILE_CONNECTION_KEYS``, the command is
instead admitted against a local session that an operator's process does not hold,
and every operator is refused. The commands and the operations they submit are
read from the generated command-operation table and the command graph.
"""

from __future__ import annotations

import pytest

from cadrumo_client.contracts.command_ports import ProfileAuthenticationPosture

from ..command_operation_table import COMMAND_OPERATION_ROWS
from ..command_specs import COMMAND_GRAPH
from ..profile_authentication_gate import PROFILE_CONNECTION_KEYS
from ..profile_authentication_policy import profile_authentication_posture

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _commands_submitting_profile_operations() -> dict[str, tuple[str, ...]]:
    """Return each command key that resumes a profile session and submits an operation, with its path."""
    commands: dict[str, tuple[str, ...]] = {}
    for path, operation in COMMAND_OPERATION_ROWS:
        if operation is None:
            continue
        spec = COMMAND_GRAPH.resolve_path((COMMAND_GRAPH.root().token, *path))
        if profile_authentication_posture(COMMAND_GRAPH.node(spec.key)) is ProfileAuthenticationPosture.RESUME_FALLBACK:
            commands[spec.key] = path
    return commands


def test_every_command_submitting_a_profile_operation_uses_the_profile_connection() -> None:
    commands = _commands_submitting_profile_operations()

    unrouted = sorted(" ".join(path) for key, path in commands.items() if key not in PROFILE_CONNECTION_KEYS)

    assert unrouted == [], unrouted


def test_the_ledger_commands_are_among_those_checked() -> None:
    paths = set(_commands_submitting_profile_operations().values())

    assert ("app", "ledger", "evidence", "verify") in paths
    assert ("app", "ledger", "evidence", "release") in paths
    assert ("app", "ledger", "detach") in paths
