"""The ladder on the real tree, and the planted defect's rewrite."""

from __future__ import annotations

import ast
import shutil
from pathlib import Path

import pytest

from dev.mcp_eval.door_ladder.ladder import LadderRequest, run_ladder
from dev.mcp_eval.door_ladder.planted_defect import PlantError, plant
from dev.mcp_eval.door_ladder.verdicts import RungState, gate_exit_code
from dev.paths import REPO_ROOT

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
