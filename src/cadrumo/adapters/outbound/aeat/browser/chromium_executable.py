"""Locate the Chromium executable the installed Playwright driver launches.

Playwright finds its browser through a registry folder it reads from the
driver process environment, and no public API passes that environment to the
driver. A launch that names its executable skips the registry, so each session
can use its own managed browsers root without touching the process
environment. The build folder and the executable path inside it follow the
layout the desktop installs the driver's builds in.
"""

from __future__ import annotations

import json
import platform
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Final

#: The driver's build manifest, as the installed ``playwright`` distribution lays it out.
_MANIFEST_PARTS: Final = ("driver", "package", "browsers.json")

#: A manifest larger than this is not the driver's.
_MANIFEST_BYTES_LIMIT: Final = 1024 * 1024

_HEADED_BUILD: Final = "chromium"
_HEADLESS_BUILD: Final = "chromium-headless-shell"

#: Each build's executable inside its folder, per host, as the driver's registry places it.
_EXECUTABLES: Final[dict[str, dict[tuple[str, str], str]]] = {
    _HEADED_BUILD: {
        ("linux", "x86_64"): "chrome-linux64/chrome",
        ("linux", "aarch64"): "chrome-linux-arm64/chrome",
        ("darwin", "x86_64"): ("chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"),
        ("darwin", "arm64"): (
            "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
        ),
        ("win32", "x86_64"): "chrome-win64/chrome.exe",
    },
    _HEADLESS_BUILD: {
        ("linux", "x86_64"): "chrome-headless-shell-linux64/chrome-headless-shell",
        ("linux", "aarch64"): "chrome-headless-shell-linux-arm64/chrome-headless-shell",
        ("darwin", "x86_64"): "chrome-headless-shell-mac-x64/chrome-headless-shell",
        ("darwin", "arm64"): "chrome-headless-shell-mac-arm64/chrome-headless-shell",
        ("win32", "x86_64"): "chrome-headless-shell-win64/chrome-headless-shell.exe",
    },
}

#: Machine names that spell the same architecture on different hosts.
_MACHINES: Final = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "aarch64"}


def chromium_executable(browsers_root: Path, *, headless: bool) -> Path | None:
    """Return the Chromium executable under ``browsers_root`` the driver would launch, when it is there.

    ``None`` when the installed driver names no build this host can run, or
    when that build's executable is not a file under ``browsers_root``.
    """
    name = _HEADLESS_BUILD if headless else _HEADED_BUILD
    relative = _EXECUTABLES[name].get(_host())
    revision = _driver_revision(name)
    if relative is None or revision is None:
        return None
    executable = browsers_root / f"{name.replace('-', '_')}-{revision}" / relative
    return executable if executable.is_file() else None


def _host() -> tuple[str, str]:
    machine = platform.machine().lower()
    # macOS reports arm64 and Linux aarch64 for the same architecture; the layout keeps each host's word.
    architecture = _MACHINES.get(machine, machine)
    if sys.platform == "linux" and architecture == "arm64":
        architecture = "aarch64"
    if sys.platform == "darwin" and architecture == "aarch64":
        architecture = "arm64"
    return sys.platform, architecture


def _driver_revision(name: str) -> str | None:
    """Return the revision the installed driver names for build ``name``.

    A build whose revision the driver overrides on some hosts is refused, as
    the desktop refuses it: which override applies is the driver's judgement.
    """
    manifest = _manifest_path()
    if manifest is None:
        return None
    try:
        with manifest.open("rb") as handle:
            raw = handle.read(_MANIFEST_BYTES_LIMIT + 1)
    except OSError:
        return None
    if len(raw) > _MANIFEST_BYTES_LIMIT:
        return None
    try:
        document: object = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(document, dict):
        return None
    builds = document.get("browsers")
    if not isinstance(builds, list):
        return None
    for build in builds:
        if not isinstance(build, dict) or build.get("name") != name:
            continue
        revision = build.get("revision")
        if build.get("revisionOverrides") or not isinstance(revision, str):
            return None
        return revision if revision.isascii() and revision.isdigit() and len(revision) <= 16 else None
    return None


def _manifest_path() -> Path | None:
    try:
        files = distribution("playwright").files
    except PackageNotFoundError:
        return None
    for file in files or ():
        if file.parts[-len(_MANIFEST_PARTS) :] == _MANIFEST_PARTS:
            return Path(str(file.locate()))
    return None


__all__ = ["chromium_executable"]
