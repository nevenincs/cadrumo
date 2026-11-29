"""Expand a package manifest's delegated inventories into one checked file inventory."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from .hashing import digest

DELEGATED_INVENTORIES = "delegated_inventories"
# The manifest's explicit statement of whether the user documentation tree ships.
USER_DOCS = "user_docs"
# The manifest's statement that a development stage refresh assembled the package.
STAGE_REFRESH = "stage_refresh"
_RESERVED_STEM = re.compile(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])")


def _validate_component(part: str, relative: str) -> None:
    if (
        part in {"", ".", ".."}
        or part.endswith((".", " "))
        or _RESERVED_STEM.fullmatch(part.split(".")[0].upper())
        or any(character in part for character in '<>"|?*')
    ):
        raise ValueError(f"Unsafe package-relative path component: {relative!r}")


def checked_member(relative: str) -> str:
    """Return a portable package-relative path, refusing every escape or platform alias."""
    if (
        not relative
        or any(character in relative for character in "\\:")
        or any(ord(character) < 0x20 or 0x7F <= ord(character) <= 0x9F for character in relative)
    ):
        raise ValueError(f"Unsafe package-relative path: {relative!r}")
    for part in relative.split("/"):
        _validate_component(part, relative)
    return relative


def _inside(root: Path, relative: str) -> Path:
    resolved_root = root.resolve()
    path = (resolved_root / checked_member(relative)).resolve()
    if path == resolved_root or not path.is_relative_to(resolved_root):
        raise ValueError(f"Package path escapes its root: {relative}")
    return path


def _digests(value: object, owner: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError(f"{owner} must map package paths to SHA-256 digests")
    digests: dict[str, str] = {}
    for key, item in cast(dict[object, object], value).items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise ValueError(f"{owner} must map package paths to SHA-256 digests")
        digests[key] = item
    return digests


def user_docs_statement(directory: str, *, bundled: bool, reused: bool) -> dict[str, object]:
    """State whether the documentation tree ships and, when it does, whether it was reused.

    Reused documentation is an earlier build's staged tree, copied as it stands without
    being rebuilt from the sources the rest of the package was assembled from.
    """
    if reused and not bundled:
        raise ValueError("Only bundled documentation can be reused")
    return {"directory": directory, "bundled": bundled, **({"reused": True} if reused else {})}


def stage_refresh_statement() -> dict[str, str]:
    """What a development stage refresh leaves out of the package it assembles."""
    return {
        "frontend_type_check": "product sources only",
        "installation_kit": "not built",
        "delivery_checks": "not run",
    }


def refuse_stage_refresh(manifest: Mapping[str, Any]) -> None:
    """Refuse a package that a development stage refresh assembled."""
    if STAGE_REFRESH in manifest:
        raise ValueError(
            "A development stage refresh assembled this package, and no package, installer or verification "
            "accepts it. Configure the build without CADRUMO_STAGE_REFRESH and assemble it again."
        )


def user_docs_bundled(manifest: Mapping[str, Any]) -> bool:
    """Return the manifest's documentation statement after proving its inventory agrees with it."""
    statement = manifest.get(USER_DOCS)
    if not isinstance(statement, dict):
        raise ValueError("The package manifest must state whether the user documentation is bundled")
    statement = cast(dict[str, object], statement)
    directory, bundled = statement.get("directory"), statement.get("bundled")
    if not isinstance(directory, str) or not isinstance(bundled, bool):
        raise ValueError("The package manifest must state whether the user documentation is bundled")
    reused = statement.get("reused", False)
    if not isinstance(reused, bool) or (reused and not bundled):
        raise ValueError("The package manifest can state reused documentation only for documentation it bundles")
    checked_member(directory)
    delegated = manifest.get(DELEGATED_INVENTORIES, {})
    if bundled and directory not in delegated:
        raise ValueError(f"The package states bundled documentation but delegates no inventory for {directory}")
    if not bundled and (directory in delegated or any(name.startswith(f"{directory}/") for name in manifest["files"])):
        raise ValueError(f"The package states no bundled documentation but inventories {directory}")
    return bundled


def package_inventory(root: Path, manifest: Mapping[str, Any]) -> dict[str, str]:
    """Merge each hash-checked delegated inventory into the manifest's own files, refusing collisions."""
    files = _digests(manifest["files"], "package manifest")
    user_docs_bundled(manifest)
    merged = dict(files)
    for prefix, member in manifest.get(DELEGATED_INVENTORIES, {}).items():
        checked_member(prefix)
        if member not in files or not checked_member(member).startswith(f"{prefix}/"):
            raise ValueError(f"Delegated inventory {member} must be a listed file beneath {prefix}")
        path = _inside(root, member)
        if not path.is_file() or digest(path) != files[member]:
            raise ValueError(f"Delegated inventory manifest is missing or modified: {member}")
        nested = _digests(json.loads(path.read_text(encoding="utf-8"))["files"], member)
        for relative, value in nested.items():
            key = checked_member(f"{prefix}/{checked_member(relative)}")
            if key in merged:
                raise ValueError(f"Delegated inventory entry collides with another package file: {key}")
            merged[key] = value
    return merged
