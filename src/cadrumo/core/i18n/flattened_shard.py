"""The flattened JSON companion of a locale catalogue shard, read instead of parsing its YAML.

Parsing a broadly read shard's YAML is the largest cost of the first message a
process renders: ``common.yml`` alone is close to a megabyte, and even libyaml
builds every node in Python before the catalogue flattens it. The locale
pipeline therefore writes, beside each such shard, the flattened mapping the
catalogue would build from it, as JSON, with the SHA-256 of the exact YAML
bytes it was derived from.

The YAML stays the only authored source. A companion is used only while its
recorded digest names the shard's current bytes: an edit that did not
regenerate it leaves it unused, and the shard is parsed as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

from ..hashing import sha256_hex
from ..type_guards import is_object_mapping

FLATTENED_SHARD_FORMAT: Final = "cadrumo-locale-shard-v1"
"""The companion document's format tag; any other value leaves the companion unused."""

FLATTENED_SHARD_SUFFIX: Final = ".json"

STREAMED_SHARD_PARENT: Final = Path("modelo") / "schema"
"""Shards under here are asked one key each and streamed, so they carry no companion."""


def flattened_shard_path(shard_file: Path) -> Path:
    """Return where ``shard_file``'s flattened companion lives."""
    return shard_file.with_suffix(FLATTENED_SHARD_SUFFIX)


def shard_has_companion(rel_shard: Path) -> bool:
    """Whether the shard at ``rel_shard`` (relative to its locale directory) is read through a companion."""
    return rel_shard.parent != STREAMED_SHARD_PARENT


def read_flattened_shard(shard_file: Path) -> dict[str, str | None] | None:
    """Return the entries of ``shard_file``'s companion when it was derived from the shard's current bytes.

    ``None`` when there is no companion, it is malformed or of another format,
    or it names other bytes than the shard holds: the caller then parses the
    shard itself.
    """
    try:
        document_bytes = flattened_shard_path(shard_file).read_bytes()
        source = shard_file.read_bytes()
    except OSError:
        return None
    try:
        document: object = json.loads(document_bytes)
    except ValueError:
        return None
    if not is_object_mapping(document):
        return None
    if document.get("format") != FLATTENED_SHARD_FORMAT or document.get("source_sha256") != sha256_hex(source):
        return None
    entries = document.get("entries")
    if not is_object_mapping(entries):
        return None
    flattened: dict[str, str | None] = {}
    for key, value in entries.items():
        if not isinstance(key, str) or not (value is None or isinstance(value, str)):
            return None
        flattened[key] = value
    return flattened


__all__ = [
    "FLATTENED_SHARD_FORMAT",
    "STREAMED_SHARD_PARENT",
    "flattened_shard_path",
    "read_flattened_shard",
    "shard_has_companion",
]
