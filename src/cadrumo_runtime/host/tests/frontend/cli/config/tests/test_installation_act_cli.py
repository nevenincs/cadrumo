"""``config installation act`` runs one read against the real runtime and prints the served document as plain text.

The command connects through the real client and transport to the acts the
installed runtime composes for itself, over a fresh storage root.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from cadrumo.core.i18n.render import tr
from cadrumo.entrypoints.installation.texts import worded_in
from cadrumo.tests.env_scope import derived_storage_settings
from cadrumo_client.contracts.installation_requests import InstallationAct
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_runtime.adapters.tests.profile_worker_support import owner_id
from cadrumo_runtime.host.tests.frontend.cli.cli_runner import invoke_cached_cli, semantic_cli_output
from cadrumo_runtime.host.tests.installation_registered_runtime import serving_installed_composition
from cadrumo_runtime.host.tests.installation_runtime import InstallationLogin

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real Windows protected pipes"),
    pytest.mark.usefixtures("authority_operation"),
]

_ARGUMENTS = ("config", "installation", "act", "--act", InstallationAct.STORAGE_INVENTORY.value)


def test_a_read_act_prints_its_served_document_in_plain_words(tmp_path: Path) -> None:
    root = tmp_path / "cadrumo-storage"
    root.mkdir()
    endpoint = WindowsEndpoint(storage_root=root)
    with (
        derived_storage_settings(root),
        serving_installed_composition(endpoint, root, InstallationLogin(owner=owner_id())),
        worded_in("en"),
    ):
        text = invoke_cached_cli([*_ARGUMENTS, "--output-language", "en"])
        data = invoke_cached_cli(["--format", "json", *_ARGUMENTS, "--output-language", "en"])
        heading = tr("tui.installation.result.inventory.column.area")

    assert text.exit_code == 0, semantic_cli_output(text)
    assert data.exit_code == 0, semantic_cli_output(data)
    result = json.loads(data.stdout)["result"]
    assert (result["act"], result["stage"]) == (InstallationAct.STORAGE_INVENTORY.value, "settled")
    printed = text.stdout.splitlines()
    # The status leads, and the table the document serves follows it, its columns worded.
    assert printed[0] == result["status"]
    assert any(line.startswith(heading + "\t") for line in printed)
    assert "storage_inventory" not in text.stdout
    assert str(root) not in text.stdout
