"""Expose the installed browser builds inside a test's private storage root.

A browser session launches the Chromium build under its settings' managed
browsers folder, so a test that runs a real Chromium from a private storage
root needs the installed builds there. The repository bootstrap pins where they
are installed in ``PLAYWRIGHT_BROWSERS_PATH`` before private roots replace the
operator's storage root.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from .....application.browser_location import playwright_browsers_root
from .....core.config import Settings
from .....core.storage_taxonomy import StorageCategory
from .....core.storage_taxonomy_locations import storage_location
from .....tests.collection_storage_root import link_installed_component

INSTALLED_BROWSERS = Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
"""The browser builds the repository bootstrap installed, before private storage isolation."""


def link_installed_browser(settings: Settings) -> Path:
    """Link the installed builds into ``settings``' managed browsers folder and return that folder.

    The link is removed, never followed, before its private root is. A folder
    that already exists, such as the suite root's own link, is left as it is.
    """
    browsers = playwright_browsers_root(settings=settings)
    if not browsers.exists():
        member = storage_location(StorageCategory.PLAYWRIGHT_BROWSERS).relative_path().as_posix()
        link_installed_component(settings.cadrumo_storage_root, member, INSTALLED_BROWSERS)
    if not browsers.is_dir():
        pytest.fail(f"the installed browser builds are not under {browsers}")
    return browsers


def unlink_installed_browser(browsers: Path) -> None:
    """Remove a link :func:`link_installed_browser` made, never the installed tree it names."""
    if browsers.is_symlink():
        browsers.unlink()
    elif browsers.is_junction():
        os.rmdir(browsers)
