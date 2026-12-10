"""Keep the network door's default port equal in the package declaration and the runtime's switch record."""

from __future__ import annotations

import re

import pytest

from cadrumo_client.contracts.service_access import DOOR_PORT_DEFAULT, DOOR_SWITCH_DEFAULT
from dev.packaging.native.application_environment import load, parse
from dev.packaging.native.environment_declaration_primitives import DECLARATION, ApplicationEnvironmentError
from dev.paths import REPO_ROOT

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def test_the_declared_door_port_is_the_switch_records_default() -> None:
    assert load(REPO_ROOT).components["mcp_door_port"] == DOOR_PORT_DEFAULT
    assert DOOR_SWITCH_DEFAULT.port == DOOR_PORT_DEFAULT
    assert not DOOR_SWITCH_DEFAULT.on


@pytest.mark.parametrize("port", ["11434", "80", "49152", "23743", "23744", '"23745"'])
def test_a_privileged_ephemeral_publisher_or_local_ai_door_port_is_refused(port: str) -> None:
    text = (REPO_ROOT / DECLARATION).read_text(encoding="utf-8")
    declared = re.search(r"^mcp_door_port = .*$", text, flags=re.MULTILINE)
    assert declared is not None
    with pytest.raises(ApplicationEnvironmentError, match="mcp_door_port"):
        parse(text.replace(declared.group(0), f"mcp_door_port = {port}"))
