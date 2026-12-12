"""Generate and check the flattened JSON companions of the shipped locale catalogue shards.

The runtime reads a broadly read shard through its companion, and a
per-modelo schema shard's names through its index
(:mod:`cadrumo.core.i18n.flattened_shard`), only while either names the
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
    STREAMED_SHARD_INDEX_FORMAT,
    STREAMED_SHARD_PARENT,
    flattened_shard_path,
    is_indexed_streamed_key,
    read_flattened_shard,
    read_streamed_shard_index,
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


def streamed_shard_index_entries(source: bytes) -> dict[str, str | None]:
    """Return the ``field`` entries a per-modelo schema shard holding ``source`` indexes."""
    return {key: value for key, value in flattened_shard_entries(source).items() if is_indexed_streamed_key(key)}


def flattened_shard_bytes(source: bytes) -> bytes:
    """Return the companion document for a shard holding ``source``, one entry per line."""
    return _companion_bytes(flattened_shard_entries(source), FLATTENED_SHARD_FORMAT, source)


def streamed_shard_index_bytes(source: bytes) -> bytes:
    """Return the index document for a per-modelo schema shard holding ``source``."""
    return _companion_bytes(streamed_shard_index_entries(source), STREAMED_SHARD_INDEX_FORMAT, source)


def _companion_bytes(entries: dict[str, str | None], format_tag: str, source: bytes) -> bytes:
    document = {"entries": entries, "format": format_tag, "source_sha256": sha256_hex(source)}
    return (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=0) + "\n").encode(UTF_8_ENCODING)


def companion_shards(locales_dir: Path = LOCALES_DIR) -> Iterator[Path]:
    """Yield every shipped shard, each read through a companion or an index, in a stable order."""
    locale_dirs = (item for item in locales_dir.iterdir() if item.is_dir() and not item.name.startswith(("_", ".")))
    for locale_dir in sorted(locale_dirs):
        yield from sorted(locale_dir.rglob("*.yml"))


def is_companion_shard(path: Path, locales_dir: Path = LOCALES_DIR) -> bool:
    """Whether ``path`` is a shipped shard, which the runtime reads through its companion or index."""
    resolved = path.resolve()
    root = locales_dir.resolve()
    if resolved.suffix != ".yml" or not resolved.is_relative_to(root):
        return False
    return len(resolved.relative_to(root).parts) > 1


def _is_indexed_shard(shard_file: Path) -> bool:
    depth = len(STREAMED_SHARD_PARENT.parts)
    return not shard_has_companion(Path(*shard_file.parent.parts[-depth:]) / shard_file.name)


def write_flattened_companion(shard_file: Path) -> bool:
    """Write ``shard_file``'s companion or index from its current bytes; return whether it changed."""
    source = shard_file.read_bytes()
    payload = streamed_shard_index_bytes(source) if _is_indexed_shard(shard_file) else flattened_shard_bytes(source)
    companion = flattened_shard_path(shard_file)
    if companion.is_file() and companion.read_bytes() == payload:
        return False
    atomic_write_bytes(companion, payload)
    return True


def regenerate_flattened_companions(locales_dir: Path = LOCALES_DIR) -> tuple[Path, ...]:
    """Regenerate every companion; return the shards whose companion changed."""
    return tuple(shard for shard in companion_shards(locales_dir) if write_flattened_companion(shard))


def stale_flattened_companions(locales_dir: Path = LOCALES_DIR) -> tuple[Path, ...]:
    """Return the shards whose companion or index is missing or no longer matches their bytes."""
    return tuple(shard for shard in companion_shards(locales_dir) if _is_stale(shard))


def _is_stale(shard: Path) -> bool:
    source = shard.read_bytes()
    if _is_indexed_shard(shard):
        return read_streamed_shard_index(shard) != streamed_shard_index_entries(source)
    return read_flattened_shard(shard) != flattened_shard_entries(source)


__all__ = [
    "companion_shards",
    "flattened_shard_bytes",
    "flattened_shard_entries",
    "is_companion_shard",
    "regenerate_flattened_companions",
    "stale_flattened_companions",
    "streamed_shard_index_bytes",
    "streamed_shard_index_entries",
    "write_flattened_companion",
]
