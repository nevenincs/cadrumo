"""A broadly read shard is read through its flattened companion only while the companion names its bytes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import IO

import pytest

from ...hashing import sha256_hex
from .. import lazy_catalogue
from ..flattened_shard import FLATTENED_SHARD_FORMAT, flattened_shard_path, read_flattened_shard
from ..lazy_catalogue import LazyLocaleCatalogue

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_SHARD_TEXT = """\
cli:
  root:
    app_help: Raíz
"""


def _write_companion(shard: Path, *, source: bytes, entries: dict[str, str | None]) -> None:
    document = {"entries": entries, "format": FLATTENED_SHARD_FORMAT, "source_sha256": sha256_hex(source)}
    flattened_shard_path(shard).write_text(json.dumps(document), encoding="utf-8")


def _shard(tmp_path: Path, relative: str = "cli.yml") -> Path:
    shard = tmp_path / "es" / relative
    shard.parent.mkdir(parents=True, exist_ok=True)
    shard.write_text(_SHARD_TEXT, encoding="utf-8")
    return shard


def _counting_parses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    parses: list[str] = []
    real_load = lazy_catalogue.load_yaml_handle

    def counting_load(handle: IO[str]) -> object:
        parses.append("load")
        return real_load(handle)

    monkeypatch.setattr(lazy_catalogue, "load_yaml_handle", counting_load)
    return parses


def test_a_current_companion_answers_without_parsing_the_shard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shard = _shard(tmp_path)
    _write_companion(shard, source=shard.read_bytes(), entries={"cli.root.app_help": "Desde el compañero"})
    parses = _counting_parses(monkeypatch)

    catalogue = LazyLocaleCatalogue("es", shard_dir=tmp_path / "es")

    assert catalogue["cli.root.app_help"] == "Desde el compañero"
    assert parses == []


def test_a_companion_of_other_bytes_is_ignored_and_the_shard_is_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shard = _shard(tmp_path)
    _write_companion(shard, source=b"cli: {}\n", entries={"cli.root.app_help": "Obsoleto"})
    parses = _counting_parses(monkeypatch)

    catalogue = LazyLocaleCatalogue("es", shard_dir=tmp_path / "es")

    assert catalogue["cli.root.app_help"] == "Raíz"
    assert parses == ["load"]


@pytest.mark.parametrize(
    "companion_text",
    [
        "not json",
        "[]",
        json.dumps({"format": "another-format", "entries": {}}),
        "{}",
    ],
)
def test_a_malformed_or_foreign_companion_is_not_read(tmp_path: Path, companion_text: str) -> None:
    shard = _shard(tmp_path)
    flattened_shard_path(shard).write_text(companion_text, encoding="utf-8")

    assert read_flattened_shard(shard) is None


def test_a_companion_with_a_non_text_value_is_not_read(tmp_path: Path) -> None:
    shard = _shard(tmp_path)
    document = {
        "entries": {"cli.root.app_help": 3},
        "format": FLATTENED_SHARD_FORMAT,
        "source_sha256": sha256_hex(shard.read_bytes()),
    }
    flattened_shard_path(shard).write_text(json.dumps(document), encoding="utf-8")

    assert read_flattened_shard(shard) is None


def test_a_streamed_schema_shard_never_consults_a_companion(tmp_path: Path) -> None:
    shard = _shard(tmp_path, "modelo/schema/900.yml")
    shard.write_text("modelo:\n  schema:\n    '900':\n      title: Título\n", encoding="utf-8")
    _write_companion(shard, source=shard.read_bytes(), entries={"modelo.schema.900.title": "Compañero"})

    catalogue = LazyLocaleCatalogue("es", shard_dir=tmp_path / "es")

    assert catalogue["modelo.schema.900.title"] == "Título"
