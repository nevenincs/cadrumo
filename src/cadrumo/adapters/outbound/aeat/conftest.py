"""Keep native browser starts aligned with the isolated adapter test settings."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from ....application.browser_location import playwright_browsers_root
from ....core.config import Settings
from ....core.storage_environment import TEMPORARY_VARIABLES
from .tests.browser_builds import link_installed_browser, unlink_installed_browser

_BOOTSTRAP_BROWSER_CACHE = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
"""The browser binary directory the repository bootstrap pinned before private storage isolation."""


@pytest.fixture(autouse=True)
def _align_browser_binary_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Align direct Playwright starts and restore a test's temporary variables.

    Tests may explicitly choose an empty cache to exercise refusal. The
    monkeypatch keeps those changes and any temporary-directory changes local
    to the test, while direct Playwright starts use the bootstrap cache.
    """
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _BOOTSTRAP_BROWSER_CACHE)
    for name in TEMPORARY_VARIABLES:
        current = os.environ.get(name)
        if current is not None:
            monkeypatch.setenv(name, current)


@pytest.fixture
def installed_browser_storage() -> Iterator[Callable[[Path], Path]]:
    """Link the installed browser builds into a private storage root and return that root.

    Each link this fixture makes is removed, never followed, when the test ends.
    """
    links: list[Path] = []

    def link(storage_root: Path) -> Path:
        settings = Settings(cadrumo_storage_root=storage_root)
        existed = playwright_browsers_root(settings=settings).exists()
        browsers = link_installed_browser(settings)
        if not existed:
            links.append(browsers)
        return storage_root

    yield link
    for browsers in links:
        unlink_installed_browser(browsers)
