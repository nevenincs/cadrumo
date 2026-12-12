"""Every shipped broadly read shard carries a current flattened companion equal to its parse."""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.core.i18n.flattened_shard import flattened_shard_path, read_flattened_shard
from cadrumo.core.i18n.lazy_catalogue import LazyLocaleCatalogue

from ..flattened_companions import (
    companion_shards,
    flattened_shard_entries,
    is_companion_shard,
    regenerate_flattened_companions,
    stale_flattened_companions,
    write_flattened_companion,
)
from ..paths import LOCALES_DIR

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_every_shipped_companion_names_its_shard_and_equals_its_parse() -> None:
    shards = tuple(companion_shards())

    assert any(shard.name == "common.yml" for shard in shards)
    assert not any("schema" in shard.relative_to(LOCALES_DIR).parts for shard in shards)
    assert stale_flattened_companions() == (), "run `python -m dev.locales flatten` after editing a catalogue"


def test_a_shipped_catalogue_answers_the_same_through_companions_as_through_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cadrumo.core.i18n import lazy_catalogue

    through_companions = dict(LazyLocaleCatalogue("es", shard_dir=LOCALES_DIR / "es").items())
    monkeypatch.setattr(lazy_catalogue, "read_flattened_shard", lambda _shard: None)
    through_yaml = dict(LazyLocaleCatalogue("es", shard_dir=LOCALES_DIR / "es").items())

    assert through_companions == through_yaml


def _locales(tmp_path: Path) -> Path:
    shard = tmp_path / "es" / "cli.yml"
    shard.parent.mkdir(parents=True)
    shard.write_bytes(b"cli:\r\n  root:\r\n    app_help: Ra\xc3\xadz\r\n    empty:\r\n")
    schema = tmp_path / "es" / "modelo" / "schema" / "900.yml"
    schema.parent.mkdir(parents=True)
    schema.write_text("modelo:\n  schema:\n    '900':\n      title: Título\n", encoding="utf-8")
    return tmp_path


def test_regeneration_writes_a_companion_only_for_broadly_read_shards(tmp_path: Path) -> None:
    locales = _locales(tmp_path)

    changed = regenerate_flattened_companions(locales)

    shard = locales / "es" / "cli.yml"
    assert changed == (shard,)
    assert read_flattened_shard(shard) == {"cli.root.app_help": "Raíz", "cli.root.empty": None}
    assert not flattened_shard_path(locales / "es" / "modelo" / "schema" / "900.yml").exists()
    assert regenerate_flattened_companions(locales) == ()


def test_an_edit_without_regeneration_is_reported_stale_and_left_unused(tmp_path: Path) -> None:
    locales = _locales(tmp_path)
    regenerate_flattened_companions(locales)
    shard = locales / "es" / "cli.yml"

    shard.write_text("cli:\n  root:\n    app_help: Editado\n", encoding="utf-8")

    assert stale_flattened_companions(locales) == (shard,)
    assert read_flattened_shard(shard) is None
    assert write_flattened_companion(shard)
    assert read_flattened_shard(shard) == flattened_shard_entries(shard.read_bytes())
    assert stale_flattened_companions(locales) == ()


def test_only_shipped_broadly_read_shards_are_companion_shards(tmp_path: Path) -> None:
    assert is_companion_shard(LOCALES_DIR / "es" / "common.yml")
    assert is_companion_shard(LOCALES_DIR / "es" / "modelo" / "general.yml")
    assert not is_companion_shard(LOCALES_DIR / "es" / "modelo" / "schema" / "303.yml")
    assert not is_companion_shard(tmp_path / "es" / "common.yml")
