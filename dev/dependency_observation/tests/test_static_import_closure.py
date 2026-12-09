"""The static import closure resolves dotted names to the files importing them executes."""

from __future__ import annotations

from pathlib import Path

import pytest

from ..observation import module_files, static_import_closure

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def _write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_a_dotted_name_yields_each_package_init_and_the_module_and_stops_below_it(tmp_path: Path) -> None:
    init = _write(tmp_path / "pkg" / "__init__.py")
    sub_init = _write(tmp_path / "pkg" / "sub" / "__init__.py")
    leaf = _write(tmp_path / "pkg" / "sub" / "leaf.py")

    assert tuple(module_files("pkg.sub.leaf.function", (tmp_path,))) == (init, sub_init, leaf)
    assert tuple(module_files("pkg.absent.leaf", (tmp_path,))) == (init,)
    assert tuple(module_files("absent", (tmp_path,))) == ()


def test_the_closure_follows_imports_transitively_once_per_name(tmp_path: Path) -> None:
    start = _write(tmp_path / "start.py", "from pkg.a import helper\nimport pkg.b\n")
    init = _write(tmp_path / "pkg" / "__init__.py")
    module_a = _write(tmp_path / "pkg" / "a.py", "from . import b\n")
    module_b = _write(tmp_path / "pkg" / "b.py", "from pkg.a import helper\n")
    _write(tmp_path / "pkg" / "unused.py")

    assert static_import_closure([start], (tmp_path,)) == {start, init, module_a, module_b}


def test_an_unadmitted_file_is_left_out_of_the_closure(tmp_path: Path) -> None:
    start = _write(tmp_path / "start.py", "import pkg.a\n")
    _write(tmp_path / "pkg" / "__init__.py")
    module_a = _write(tmp_path / "pkg" / "a.py")

    closure = static_import_closure([start], (tmp_path,), admit=lambda path: path.name != "__init__.py")

    assert closure == {start, module_a}
