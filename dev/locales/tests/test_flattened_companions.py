"""Every shipped shard carries a current companion: its whole parse, or a schema shard's ``field`` index."""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.core.i18n.flattened_shard import flattened_shard_path, read_flattened_shard, read_streamed_shard_index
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
    assert any("schema" in shard.relative_to(LOCALES_DIR).parts for shard in shards)
    assert stale_flattened_companions() == (), "run `python -m dev.locales flatten` after editing a catalogue"


def test_a_shipped_catalogue_answers_the_same_through_companions_as_through_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cadrumo.core.i18n import lazy_catalogue

    through_companions = dict(LazyLocaleCatalogue("es", shard_dir=LOCALES_DIR / "es").items())
    monkeypatch.setattr(lazy_catalogue, "read_flattened_shard", lambda _shard: None)
    monkeypatch.setattr(lazy_catalogue, "read_streamed_shard_index", lambda _shard: None)
    through_yaml = dict(LazyLocaleCatalogue("es", shard_dir=LOCALES_DIR / "es").items())

    assert through_companions == through_yaml


def _locales(tmp_path: Path) -> Path:
    shard = tmp_path / "es" / "cli.yml"
    shard.parent.mkdir(parents=True)
    shard.write_bytes(b"cli:\r\n  root:\r\n    app_help: Ra\xc3\xadz\r\n    empty:\r\n")
    schema = tmp_path / "es" / "modelo" / "schema" / "900.yml"
    schema.parent.mkdir(parents=True)
    schema.write_text(
        "modelo:\n  schema:\n    '900':\n      casilla:\n        '01':\n          label: Base\n"
        "      field:\n        title: Título\n",
        encoding="utf-8",
    )
    return tmp_path


def test_regeneration_flattens_broad_shards_and_indexes_only_a_schema_shard_s_names(tmp_path: Path) -> None:
    locales = _locales(tmp_path)

    changed = regenerate_flattened_companions(locales)

    shard = locales / "es" / "cli.yml"
    schema = locales / "es" / "modelo" / "schema" / "900.yml"
    assert changed == (shard, schema)
    assert read_flattened_shard(shard) == {"cli.root.app_help": "Raíz", "cli.root.empty": None}
    assert read_streamed_shard_index(schema) == {"modelo.schema.900.field.title": "Título"}
    assert read_flattened_shard(schema) is None
    assert flattened_shard_path(schema).is_file()
    assert regenerate_flattened_companions(locales) == ()


def test_a_title_is_read_off_the_index_and_another_key_still_from_the_shard(tmp_path: Path) -> None:
    locales = _locales(tmp_path)
    regenerate_flattened_companions(locales)
    schema = locales / "es" / "modelo" / "schema" / "900.yml"

    indexed = LazyLocaleCatalogue("es", shard_dir=locales / "es")
    assert indexed["modelo.schema.900.field.title"] == "Título"
    assert indexed.loaded_shards == set()
    assert indexed["modelo.schema.900.casilla.01.label"] == "Base"

    schema.write_text(schema.read_text(encoding="utf-8").replace("Título", "Editado"), encoding="utf-8")
    assert stale_flattened_companions(locales) == (schema,)
    assert LazyLocaleCatalogue("es", shard_dir=locales / "es")["modelo.schema.900.field.title"] == "Editado"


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


def test_only_shipped_shards_are_companion_shards(tmp_path: Path) -> None:
    assert is_companion_shard(LOCALES_DIR / "es" / "common.yml")
    assert is_companion_shard(LOCALES_DIR / "es" / "modelo" / "general.yml")
    assert is_companion_shard(LOCALES_DIR / "es" / "modelo" / "schema" / "303.yml")
    assert not is_companion_shard(tmp_path / "es" / "common.yml")
