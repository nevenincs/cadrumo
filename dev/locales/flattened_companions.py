"""Generate and check the flattened JSON companions of the shipped locale catalogue shards.

The runtime reads a broadly read shard through its companion
(:mod:`cadrumo.core.i18n.flattened_shard`) only while the companion names the
shard's current bytes. Every catalogue write through the locale pipeline
regenerates the edited shard's companion; ``python -m dev.locales flatten``
regenerates them all, and ``--check`` reports any that a write outside the
pipeline left stale or missing.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path

from cadrumo.core.atomic_write import atomic_write_bytes
from cadrumo.core.external_constants import UTF_8_ENCODING
from cadrumo.core.hashing import sha256_hex
from cadrumo.core.i18n.flattened_shard import (
    FLATTENED_SHARD_FORMAT,
    flattened_shard_path,
    read_flattened_shard,
    shard_has_companion,
)
from cadrumo.core.i18n.lazy_catalogue import flatten_dict, load_yaml_handle

from .paths import LOCALES_DIR


def flattened_shard_entries(source: bytes) -> dict[str, str | None]:
    """Return the mapping the runtime catalogue builds by parsing a shard holding ``source``.

    The bytes are decoded with universal newlines, as the catalogue opens a
    shard in text mode, so both readings see the same scalars.
    """
    with io.TextIOWrapper(io.BytesIO(source), encoding=UTF_8_ENCODING) as handle:
        return flatten_dict(load_yaml_handle(handle))


def flattened_shard_bytes(source: bytes) -> bytes:
    """Return the companion document for a shard holding ``source``, one entry per line."""
    document = {
        "entries": flattened_shard_entries(source),
        "format": FLATTENED_SHARD_FORMAT,
        "source_sha256": sha256_hex(source),
    }
    return (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=0) + "\n").encode(UTF_8_ENCODING)


def companion_shards(locales_dir: Path = LOCALES_DIR) -> Iterator[Path]:
    """Yield every shipped shard read through a companion, in a stable order."""
    locale_dirs = (item for item in locales_dir.iterdir() if item.is_dir() and not item.name.startswith(("_", ".")))
    for locale_dir in sorted(locale_dirs):
        for shard_file in sorted(locale_dir.rglob("*.yml")):
            if shard_has_companion(shard_file.relative_to(locale_dir)):
                yield shard_file


def is_companion_shard(path: Path, locales_dir: Path = LOCALES_DIR) -> bool:
    """Whether ``path`` is a shipped shard that the runtime reads through a companion."""
    resolved = path.resolve()
    root = locales_dir.resolve()
    if resolved.suffix != ".yml" or not resolved.is_relative_to(root):
        return False
    relative = resolved.relative_to(root)
    return len(relative.parts) > 1 and shard_has_companion(Path(*relative.parts[1:]))


def write_flattened_companion(shard_file: Path) -> bool:
    """Write ``shard_file``'s companion from its current bytes; return whether it changed."""
    payload = flattened_shard_bytes(shard_file.read_bytes())
    companion = flattened_shard_path(shard_file)
    if companion.is_file() and companion.read_bytes() == payload:
        return False
    atomic_write_bytes(companion, payload)
    return True


def regenerate_flattened_companions(locales_dir: Path = LOCALES_DIR) -> tuple[Path, ...]:
    """Regenerate every companion; return the shards whose companion changed."""
    return tuple(shard for shard in companion_shards(locales_dir) if write_flattened_companion(shard))


def stale_flattened_companions(locales_dir: Path = LOCALES_DIR) -> tuple[Path, ...]:
    """Return the shards whose companion is missing or no longer matches their bytes."""
    return tuple(
        shard
        for shard in companion_shards(locales_dir)
        if read_flattened_shard(shard) != flattened_shard_entries(shard.read_bytes())
    )


__all__ = [
    "companion_shards",
    "flattened_shard_bytes",
    "flattened_shard_entries",
    "is_companion_shard",
    "regenerate_flattened_companions",
    "stale_flattened_companions",
    "write_flattened_companion",
]
