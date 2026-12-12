"""Load the installed Playwright driver module, before and after a packaging patch."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest


def stage_installed_driver_module(packages: Path) -> Path:
    """Copy the installed Playwright driver module into a staged site-packages tree."""
    spec = importlib.util.find_spec("playwright._impl._driver")
    assert spec is not None and spec.origin is not None
    staged = packages / "playwright/_impl/_driver.py"
    staged.parent.mkdir(parents=True)
    shutil.copyfile(spec.origin, staged)
    return staged


def patched_node(driver: Path, executable: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run the patched module's own driver lookup as the packaged interpreter would."""
    spec = importlib.util.spec_from_file_location("patched_playwright_driver", driver)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "executable", str(executable))
    node, _cli = module.compute_driver_executable()
    assert isinstance(node, str)
    return node
