"""The lane finds the desktop, its staged package and its window projections in the host preset's build tree."""

from __future__ import annotations

import json
import platform
from collections.abc import Mapping
from typing import cast

import pytest

from ...fixture_projections.location import selected_build
from ...packaging.runtime_wheelhouse_contract import target_platform
from ...paths import REPO_ROOT
from .. import desktop_processes, lane, lane_stage

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _host_presets() -> dict[str, str]:
    """Each configure preset that is a host's own, mapped to the target it builds for."""
    document = json.loads((REPO_ROOT / "CMakePresets.json").read_text(encoding="utf-8"))
    presets: dict[str, str] = {}
    for preset in cast(list[dict[str, object]], document["configurePresets"]):
        if preset.get("hidden") or "inherits" in preset:
            continue
        variables = cast(Mapping[str, str], preset.get("cacheVariables", {}))
        presets[cast(str, preset["name"])] = variables["CADRUMO_TARGET"]
    return presets


def test_the_presets_include_a_host_of_each_supported_platform() -> None:
    systems = {target_platform(target).platform_system for target in _host_presets().values()}
    assert {"Windows", "Linux", "Darwin"} <= systems


@pytest.mark.parametrize(("preset", "target"), sorted(_host_presets().items()))
def test_each_host_resolves_its_own_presets_build_tree(
    monkeypatch: pytest.MonkeyPatch, preset: str, target: str
) -> None:
    host = target_platform(target)
    monkeypatch.setattr(platform, "system", lambda: host.platform_system)
    monkeypatch.setattr(platform, "machine", lambda: host.platform_machine)

    assert selected_build(REPO_ROOT, {}) == REPO_ROOT / "build" / preset


def test_the_lane_takes_its_build_tree_from_the_owning_resolver() -> None:
    assert selected_build(REPO_ROOT) == lane_stage.BUILD
    assert lane_stage.TESTING == lane_stage.BUILD / "desktop" / "testing"
    assert lane.BUILD is lane_stage.BUILD
    assert desktop_processes.TESTING is lane_stage.TESTING
