"""On-demand lazy-loading locale catalogue with smart dot-notation shard resolution.

Provides :class:`LazyLocaleCatalogue`, an immutable :class:`~collections.abc.Mapping`
that loads only the requested YAML shard files on demand, memoizing parsed values in
memory.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Protocol, cast, override

import yaml

from ..external_constants import UTF_8_ENCODING
from ..type_guards import is_object_mapping
from .flattened_shard import (
    STREAMED_SHARD_PARENT,
    is_indexed_streamed_key,
    read_flattened_shard,
    read_streamed_shard_index,
    shard_has_companion,
)
from .routing import route_key_to_shard

_LOGGER = logging.getLogger(__name__)

if not yaml.__with_libyaml__:
    # The pure-Python scanner is roughly ten times slower on these catalogues;
    # falling back to it silently would turn every rendered message into a
    # multi-second stall with no signal pointing at the cause.
    raise ImportError(
        "PyYAML is installed without libyaml support; Cadrumo requires a PyYAML build "
        "that provides yaml.CSafeLoader. Reinstall PyYAML from a platform wheel."
    )


def load_yaml_handle(handle: IO[str]) -> object:
    """Load YAML content with libyaml's safe loader."""
    return yaml.load(handle, Loader=yaml.CSafeLoader) or {}


def _child_path(prefix: str, key: object) -> str:
    return f"{prefix}.{key}" if prefix else str(key)


def _flat_value(value: object) -> str | None:
    return None if value is None else str(value)


def flatten_dict(value: object, prefix: str = "") -> dict[str, str | None]:
    """Recursively flatten nested mappings to dot-separated keys."""
    if is_object_mapping(value):
        flattened: dict[str, str | None] = {}
        for key, child in value.items():
            flattened.update(flatten_dict(child, _child_path(prefix, key)))
        return flattened
    return {prefix: _flat_value(value)}


class UnscannableShardError(yaml.YAMLError):
    """The event scan met a construct only a full load interprets faithfully.

    A YAML error rather than a registered failure: it never leaves this module,
    and the shard reader treats it exactly like a YAML stream it cannot read.
    """


class _ScalarTagResolver(Protocol):
    """Narrows ``yaml.resolver.BaseResolver.resolve``, unannotated in the PyYAML stubs."""

    def resolve(self, kind: type[yaml.Node], value: str, implicit: tuple[bool, bool]) -> str: ...


class _DocumentConstructor(Protocol):
    """Narrows ``yaml.constructor.BaseConstructor.construct_document``, unannotated in the PyYAML stubs."""

    def construct_document(self, node: yaml.Node) -> object: ...


class _EventStream(Protocol):
    """Narrows ``yaml.parse``, unannotated in the PyYAML stubs."""

    def parse(self, stream: IO[str], loader: type[yaml.CSafeLoader], /) -> Iterator[yaml.Event]: ...


_SCAN_RESOLVER = yaml.resolver.Resolver()


def _scalar_value(event: yaml.ScalarEvent) -> object:
    """Construct one scalar exactly as the safe loader's composer and constructor do."""
    tag = event.tag
    if tag is None or tag == "!":
        tag = cast(_ScalarTagResolver, _SCAN_RESOLVER).resolve(yaml.ScalarNode, event.value, event.implicit)
    if tag == "tag:yaml.org,2002:merge":
        raise UnscannableShardError
    node = yaml.ScalarNode(tag, event.value, style=event.style)
    # A fresh constructor per scalar: ``construct_document`` resets its memo, and
    # nothing is shared between threads resolving keys at once.
    constructor = yaml.constructor.SafeConstructor()
    return cast(_DocumentConstructor, constructor).construct_document(node)


@dataclass(slots=True)
class _MappingFrame:
    path: str
    pending_path: str | None = None


def scan_shard_for_key(handle: IO[str], key: str) -> str | None:
    """Return one flattened scalar value by streaming the shard up to its key.

    A listing asks one key of a large shard, and a full load constructs every
    entry to answer it. Catalogue authoring refuses duplicate keys, so the first
    match is the value a full load keeps. Anything a full load would read
    differently -- an anchor or alias, a merge key, a complex key, a collection
    at the key itself, a second document -- raises :class:`UnscannableShardError`, as
    does a key the shard lacks.
    """
    state = _ShardScanState(key)
    for event in cast(_EventStream, yaml).parse(handle, yaml.CSafeLoader):
        found, value = state.consume(event)
        if found:
            return value
    raise UnscannableShardError


@dataclass(slots=True)
class _ShardScanState:
    key: str
    mappings: list[_MappingFrame] = field(default_factory=list)
    opaque_depth: int = 0
    documents: int = 0

    def consume(self, event: yaml.Event) -> tuple[bool, str | None]:
        _reject_unsupported_scan_event(event)
        if isinstance(event, yaml.DocumentStartEvent):
            self._count_document()
            return False, None
        if self.opaque_depth:
            self._consume_opaque_event(event)
            return False, None
        return self._consume_mapping_event(event)

    def _count_document(self) -> None:
        self.documents += 1
        if self.documents > 1:
            raise UnscannableShardError

    def _consume_opaque_event(self, event: yaml.Event) -> None:
        if isinstance(event, yaml.CollectionStartEvent):
            self.opaque_depth += 1
        elif isinstance(event, yaml.CollectionEndEvent):
            self.opaque_depth -= 1
            if not self.opaque_depth:
                _close_value(self.mappings)

    def _consume_mapping_event(self, event: yaml.Event) -> tuple[bool, str | None]:
        frame = self.mappings[-1] if self.mappings else None
        if frame is not None and frame.pending_path is None:
            _set_pending_mapping_key(frame, event)
            if isinstance(event, yaml.ScalarEvent):
                return False, None
        if isinstance(event, yaml.MappingEndEvent):
            self.mappings.pop()
            _close_value(self.mappings)
        elif isinstance(event, yaml.ScalarEvent):
            return self._consume_scalar_value(frame, event)
        elif isinstance(event, yaml.CollectionStartEvent):
            self._consume_nested_collection(frame, event)
        return False, None

    def _consume_scalar_value(
        self,
        frame: _MappingFrame | None,
        event: yaml.ScalarEvent,
    ) -> tuple[bool, str | None]:
        if frame is not None and frame.pending_path == self.key:
            return True, _flat_value(_scalar_value(event))
        _close_value(self.mappings)
        return False, None

    def _consume_nested_collection(
        self,
        frame: _MappingFrame | None,
        event: yaml.CollectionStartEvent,
    ) -> None:
        if frame is not None and frame.pending_path == self.key:
            raise UnscannableShardError
        if isinstance(event, yaml.SequenceStartEvent):
            # A sequence flattens to one stringified value, so nothing under it is a key.
            self.opaque_depth = 1
            return
        self.mappings.append(_MappingFrame(path="" if frame is None else (frame.pending_path or "")))


def _reject_unsupported_scan_event(event: yaml.Event) -> None:
    if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
        raise UnscannableShardError


def _set_pending_mapping_key(frame: _MappingFrame, event: yaml.Event) -> None:
    if not isinstance(event, yaml.ScalarEvent | yaml.MappingEndEvent):
        raise UnscannableShardError
    if isinstance(event, yaml.ScalarEvent):
        frame.pending_path = _child_path(frame.path, _scalar_value(event))


def _close_value(mappings: list[_MappingFrame]) -> None:
    if mappings:
        mappings[-1].pending_path = None


class LazyLocaleCatalogue(Mapping[str, str | None]):
    """An on-demand, lazy-loading locale catalogue mapping.

    Resolves translation keys on demand by mapping dot-notation keys to specific
    domain/Modelo YAML shards. When a key is requested, only the owning shard file
    is read and parsed into the in-memory cache.
    """

    def __init__(
        self,
        locale: str,
        *,
        shard_dir: Path | None = None,
    ) -> None:
        """Bind the catalogue to one locale's shard directory, failing when it is absent."""
        self.locale = locale
        self.shard_dir = shard_dir
        self.key_cache: dict[str, str | None] = {}
        self.loaded_shards: set[Path] = set()
        self._scanned_shards: set[Path] = set()
        self._indexed_shards: set[Path] = set()
        self._all_shards_loaded: bool = False
        # A shard is marked read before its keys reach the cache, so a second thread
        # asking meanwhile would take a key the shard holds for one it lacks.
        self._reading = threading.RLock()

        if self.shard_dir is None or not self.shard_dir.is_dir():
            raise FileNotFoundError(f"Locale catalogue shard directory not found for {locale}: {shard_dir}")

    def _load_shard_file(self, rel_shard: Path) -> None:
        if rel_shard in self.loaded_shards:
            return
        self.loaded_shards.add(rel_shard)
        if self.shard_dir is None:
            return
        shard_file = self.shard_dir / rel_shard
        if not shard_file.is_file():
            return
        if shard_has_companion(rel_shard) and (companion := read_flattened_shard(shard_file)) is not None:
            self.key_cache.update(companion)
            return
        try:
            with shard_file.open("r", encoding=UTF_8_ENCODING) as handle:
                parsed = load_yaml_handle(handle)
            flattened = flatten_dict(parsed)
            self.key_cache.update(flattened)
        except Exception:
            _LOGGER.warning(
                "Failed to parse locale shard %s for %s",
                shard_file,
                self.locale,
                exc_info=True,
            )

    def _load_all(self) -> None:
        with self._reading:
            if self._all_shards_loaded:
                return
            if self.shard_dir is not None and self.shard_dir.is_dir():
                for yml_file in self.shard_dir.rglob("*.yml"):
                    rel_shard = yml_file.relative_to(self.shard_dir)
                    self._load_shard_file(rel_shard)
            self._all_shards_loaded = True

    def _read_shard_index(self, rel_shard: Path, key: str) -> bool:
        """Answer an indexed key off its shard's current index; ``False`` leaves it to the scan."""
        if rel_shard.parent != STREAMED_SHARD_PARENT or not is_indexed_streamed_key(key):
            return False
        if rel_shard in self._indexed_shards or self.shard_dir is None:
            return False
        self._indexed_shards.add(rel_shard)
        index = read_streamed_shard_index(self.shard_dir / rel_shard)
        if index is None:
            return False
        self.key_cache.update(index)
        return key in index

    def _scan_shard_file(self, rel_shard: Path, key: str) -> bool:
        # Streaming pays off only for a shard asked one key, which is how the
        # per-Modelo schema shards are read. Any other shard is read broadly, and
        # scanning it first would parse it a second time for its next key.
        if rel_shard.parent != STREAMED_SHARD_PARENT:
            return False
        if rel_shard in self._scanned_shards or rel_shard in self.loaded_shards:
            return False
        self._scanned_shards.add(rel_shard)
        if self.shard_dir is None:
            return False
        shard_file = self.shard_dir / rel_shard
        if not shard_file.is_file():
            return False
        try:
            with shard_file.open("r", encoding=UTF_8_ENCODING) as handle:
                self.key_cache[key] = scan_shard_for_key(handle, key)
        except yaml.YAMLError:
            return False
        return True

    def _resolve_key(self, key: str) -> None:
        if key in self.key_cache:
            return
        with self._reading:
            if key in self.key_cache:
                return
            rel_shard = route_key_to_shard(key)
            # A loaded shard's keys are all in the cache already: a key still missing is not in it.
            if rel_shard in self.loaded_shards:
                return
            if self._read_shard_index(rel_shard, key):
                return
            if not self._scan_shard_file(rel_shard, key):
                self._load_shard_file(rel_shard)

    @override
    def __getitem__(self, key: str) -> str | None:
        self._resolve_key(key)
        if key in self.key_cache:
            return self.key_cache[key]
        raise KeyError(key)

    @override
    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        self._resolve_key(key)
        return key in self.key_cache

    @override
    def __iter__(self) -> Iterator[str]:
        self._load_all()
        return iter(self.key_cache)

    @override
    def __len__(self) -> int:
        self._load_all()
        return len(self.key_cache)


__all__ = [
    "LazyLocaleCatalogue",
]
