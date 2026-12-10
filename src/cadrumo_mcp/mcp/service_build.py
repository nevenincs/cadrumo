"""The build this MCP service runs as, so a status reply ties what it reports to one build.

``version`` is the installed ``cadrumo`` distribution version, the one every
runtime handshake states and requires to match, so it names the runtime that
serves the connection as well. ``build_id`` is the native package's own build
identity from its build record, the one the About view shows; it is ``None``
outside a native package, as in a source checkout.
"""

from __future__ import annotations

import json
import sys
from functools import cache
from pathlib import Path
from typing import Final, TypedDict

from cadrumo.core.hashing import reject_duplicate_json_members, reject_json_constant
from cadrumo_client.transport.product_version import installed_product_version

_PACKAGE_MANIFEST: Final = ("data", "package-manifest.json")
"""The native package manifest, relative to the package root that holds the interpreter."""

_BUILD_RECORD: Final = ("data", "build.json")
"""The package build record, relative to the same root."""

_MAXIMUM_BUILD_RECORD_BYTES: Final = 64 * 1024
_MAXIMUM_BUILD_ID_CHARACTERS: Final = 64


class ServiceBuild(TypedDict):
    """The build a status reply names."""

    version: str
    build_id: str | None


@cache
def service_build() -> ServiceBuild:
    """Return this process's build, read once: neither value can change while it runs."""
    return {"version": installed_product_version(), "build_id": package_build_id(Path(sys.executable))}


def package_build_id(interpreter: Path) -> str | None:
    """Return the build identity of the native package that holds ``interpreter``.

    There is one only when the interpreter's directory carries the package
    manifest and a readable build record names a build; anything else is none.
    """
    if not interpreter.is_absolute():
        return None
    root = interpreter.parent
    if not root.joinpath(*_PACKAGE_MANIFEST).is_file():
        return None
    try:
        with root.joinpath(*_BUILD_RECORD).open("rb") as source:
            raw = source.read(_MAXIMUM_BUILD_RECORD_BYTES + 1)
        if len(raw) > _MAXIMUM_BUILD_RECORD_BYTES:
            return None
        record: object = json.loads(
            raw, object_pairs_hook=reject_duplicate_json_members, parse_constant=reject_json_constant
        )
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None
    build_id = record.get("build_id")
    if not isinstance(build_id, str) or not 0 < len(build_id) <= _MAXIMUM_BUILD_ID_CHARACTERS:
        return None
    return build_id
