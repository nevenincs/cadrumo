"""A key asked while another thread is still reading its shard is answered from that shard."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import IO

import pytest

from .. import lazy_catalogue
from ..lazy_catalogue import LazyLocaleCatalogue

pytestmark = [pytest.mark.hex_core, pytest.mark.unit]

_SHARD_TEXT = """\
cli:
  root:
    app_help: Raíz
  late:
    title: Tarde
"""


def test_a_key_asked_during_another_threads_shard_read_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEETH: a shard marked read before its keys arrive made the second reader report the key absent."""
    shard = tmp_path / "es" / "cli.yml"
    shard.parent.mkdir(parents=True)
    shard.write_text(_SHARD_TEXT, encoding="utf-8")
    catalogue = LazyLocaleCatalogue("es", shard_dir=shard.parent)
    reading = threading.Event()
    second_answered = threading.Event()
    real_load = lazy_catalogue.load_yaml_handle

    def load_while_another_asks(handle: IO[str]) -> object:
        reading.set()
        second_answered.wait(timeout=0.5)
        return real_load(handle)

    monkeypatch.setattr(lazy_catalogue, "load_yaml_handle", load_while_another_asks)
    answers: dict[str, str | None] = {}

    def first() -> None:
        answers["first"] = catalogue.get("cli.root.app_help")

    def second() -> None:
        reading.wait(timeout=5)
        answers["second"] = catalogue.get("cli.late.title")
        second_answered.set()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert answers == {"first": "Raíz", "second": "Tarde"}
