"""The flattened JSON companion of a locale catalogue shard, read instead of parsing its YAML.

Parsing a broadly read shard's YAML is the largest cost of the first message a
process renders: ``common.yml`` alone is close to a megabyte, and even libyaml
builds every node in Python before the catalogue flattens it. The locale
pipeline therefore writes, beside each such shard, the flattened mapping the
catalogue would build from it, as JSON, with the SHA-256 of the exact YAML
bytes it was derived from.

A per-modelo schema shard is asked one key at a time and is mostly casilla
prose, so its companion is an index of its ``field`` entries alone, the
modelo's own names: a title is then read off the index instead of streaming a
shard of up to megabytes to reach it.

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

STREAMED_SHARD_INDEX_FORMAT: Final = "cadrumo-locale-shard-index-v1"
"""A streamed shard's index document's format tag; any other value leaves the index unused."""

FLATTENED_SHARD_SUFFIX: Final = ".json"

STREAMED_SHARD_PARENT: Final = Path("modelo") / "schema"
"""Shards under here are asked one key each and streamed; their companion indexes only their ``field`` entries."""

_INDEXED_STREAMED_SEGMENT: Final = "field"


def flattened_shard_path(shard_file: Path) -> Path:
    """Return where ``shard_file``'s flattened companion lives."""
    return shard_file.with_suffix(FLATTENED_SHARD_SUFFIX)


def shard_has_companion(rel_shard: Path) -> bool:
    """Whether the shard at ``rel_shard`` (relative to its locale directory) is read through a companion."""
    return rel_shard.parent != STREAMED_SHARD_PARENT


def is_indexed_streamed_key(key: str) -> bool:
    """Whether ``key`` is one a streamed shard's index holds: an entry of a modelo's ``field`` names."""
    parts = key.split(".")
    return len(parts) > 4 and parts[:2] == ["modelo", "schema"] and parts[3] == _INDEXED_STREAMED_SEGMENT


def read_flattened_shard(shard_file: Path) -> dict[str, str | None] | None:
    """Return the entries of ``shard_file``'s companion when it was derived from the shard's current bytes.

    ``None`` when there is no companion, it is malformed or of another format,
    or it names other bytes than the shard holds: the caller then parses the
    shard itself.
    """
    return _read_companion(shard_file, FLATTENED_SHARD_FORMAT)


def read_streamed_shard_index(shard_file: Path) -> dict[str, str | None] | None:
    """Return a streamed shard's indexed ``field`` entries while its index names its current bytes, else ``None``."""
    return _read_companion(shard_file, STREAMED_SHARD_INDEX_FORMAT)


def _read_companion(shard_file: Path, format_tag: str) -> dict[str, str | None] | None:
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
    if document.get("format") != format_tag or document.get("source_sha256") != sha256_hex(source):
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
    "STREAMED_SHARD_INDEX_FORMAT",
    "STREAMED_SHARD_PARENT",
    "flattened_shard_path",
    "is_indexed_streamed_key",
    "read_flattened_shard",
    "read_streamed_shard_index",
    "shard_has_companion",
]
