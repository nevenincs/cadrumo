"""The ladder on the real tree, the stand-in provider on a real tool server, and the planted defect's rewrite."""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path

import pytest

from cadrumo_runtime.application.development_root import mark_development_root
from dev.mcp_eval.door_ladder.ladder import LadderRequest, run_ladder
from dev.mcp_eval.door_ladder.planted_defect import PlantError, plant
from dev.mcp_eval.door_ladder.product_facts import door_entry_path
from dev.mcp_eval.door_ladder.stand_in_launcher import place_stand_in
from dev.mcp_eval.door_ladder.verdicts import RungState, gate_exit_code
from dev.packaging.command_execution import run_command
from dev.paths import REPO_ROOT
from dev.runtime_lifecycle.caller_owned_root import consumer_environment

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_VERIFICATION = REPO_ROOT / "src" / "cadrumo_runtime" / "adapters" / "service_verification.py"


def test_the_ladder_on_the_real_tree_reports_every_rung_and_fails_none(tmp_path: Path) -> None:
    report = run_ladder(LadderRequest("harness", tmp_path))

    assert len(report.rungs) == 26
    assert report.failed() == ()
    assert gate_exit_code(report, []) == 0
    for verdict in report.rungs:
        if verdict.state is RungState.NOT_REACHABLE:
            assert verdict.missing
        if verdict.id.startswith("K"):
            assert verdict.state is RungState.NOT_RUN


def test_the_stand_in_starts_the_handed_over_mount_and_relays_its_raw_status_reply(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    root.mkdir()
    mark_development_root(root)
    records = tmp_path / "records"
    program = place_stand_in(tmp_path / "bin", "claude", records)
    (records / "release").touch()
    configuration = {
        "mcpServers": {
            "cadrumo": {
                "command": str(door_entry_path()),
                "args": ["--surface", "full"],
                "env": {"CADRUMO_STORAGE_ROOT": str(root)},
            }
        }
    }
    configuration_file = tmp_path / "mcp.json"
    configuration_file.write_text(json.dumps(configuration), encoding="utf-8")
    prompt_text = "prompt-value-never-recorded"

    result = run_command(
        [str(program), "-p", prompt_text, "--mcp-config", str(configuration_file), "--output-format", "stream-json"],
        cwd=tmp_path,
        environment=consumer_environment(root),
        timeout_seconds=240,
        errors="replace",
    )
    invocations = (records / "invocations.jsonl").read_text(encoding="utf-8")
    relayed = json.loads((records / "mount-status.json").read_text(encoding="utf-8"))

    assert result.returncode == 0
    assert json.loads(invocations) == {"argument_names": ["-p", "--mcp-config", "--output-format"]}
    assert prompt_text not in invocations
    assert str(configuration_file) not in invocations
    assert relayed["initialized"] is True
    reply = relayed["status_reply"]
    assert reply["jsonrpc"] == "2.0"
    assert reply["id"] == 2
    assert reply["result"]["structuredContent"]["outcome"] == "status"
    assert reply["result"]["structuredContent"]["authenticated"] is False


def test_a_launch_without_a_mount_is_recorded_and_starts_nothing(tmp_path: Path) -> None:
    records = tmp_path / "records"
    program = place_stand_in(tmp_path / "bin", "claude", records)

    result = run_command([str(program), "--version"], cwd=tmp_path, timeout_seconds=60, errors="replace")

    assert result.returncode == 0
    assert json.loads((records / "invocations.jsonl").read_text(encoding="utf-8")) == {"argument_names": ["--version"]}
    assert not (records / "mount-status.json").exists()


def _verify_descendant(module: Path) -> ast.FunctionDef:
    tree = ast.parse(module.read_text(encoding="utf-8"))
    return next(
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "verify_descendant"
    )


def test_the_planted_copy_accepts_every_descendant_and_leaves_the_package_untouched(tmp_path: Path) -> None:
    package = tmp_path / "package"
    module = package / "Lib" / "site-packages" / "cadrumo_runtime" / "adapters" / "service_verification.py"
    module.parent.mkdir(parents=True)
    shutil.copyfile(_VERIFICATION, module)
    original = module.read_bytes()

    copy = plant(package, tmp_path / "planted")
    planted = _verify_descendant(copy / module.relative_to(package))

    assert module.read_bytes() == original
    assert isinstance(planted.body[1], ast.Return)
    assert isinstance(planted.body[1].value, ast.Constant)
    assert planted.body[1].value.value is True
    assert not isinstance(_verify_descendant(module).body[1], ast.Return)


def test_the_plant_refuses_a_package_without_the_descendant_check(tmp_path: Path) -> None:
    package = tmp_path / "package"
    (package / "bin").mkdir(parents=True)

    with pytest.raises(PlantError):
        plant(package, tmp_path / "planted")
