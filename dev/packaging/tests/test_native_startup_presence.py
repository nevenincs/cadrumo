"""Interpreter startup reads only the build record; the full check confirms every package file.

Every Cadrumo Python process starts through the bootstrap, so a start must not list, hash or
parse the package. The full check, run by the build's own verification, keeps every refusal.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import types
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest

from dev.packaging.native.hashing import digest
from dev.paths import REPO_ROOT

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

MANIFEST = "data/package-manifest.json"
BUILD = "data/build.json"
NATIVE_MANIFEST = "data/native-modules.json"
PATH_FILE = "cadrumo/python.pth"
NAMES = ("python.exe", "lib/a.py", "lib/deep/b.py", "bin/native.dll")
INVALID = "Invalid package-relative path: {}"
MISSING = "Missing bundled file: {}"


@pytest.fixture
def prepared() -> list[Path]:
    """Package roots the stand-in native module was asked to prepare."""
    return []


@pytest.fixture
def bootstrap(prepared: list[Path]) -> Iterator[types.ModuleType]:
    """Load the shipped bootstrap source; only its native import-time module is absent here."""
    native = types.ModuleType("_cadrumo_native")
    vars(native)["prepare"] = lambda root, _manifest: prepared.append(root)
    sys.modules["_cadrumo_native"] = native
    spec = importlib.util.spec_from_file_location(
        "_cadrumo_bootstrap_under_test", REPO_ROOT / "native/interpreter/bootstrap.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        del sys.modules["_cadrumo_native"]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return (tmp_path / "package").resolve()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Count the filesystem queries a start can make, each still answered by the real call."""
    counted: Counter[str] = Counter()

    def count(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def counting(*args: Any, **kwargs: Any) -> Any:
            counted[name] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, counting)

    for name in ("scandir", "stat", "lstat"):
        count(os, name)
    count(os.path, "realpath")
    return counted


@pytest.fixture
def symlink(tmp_path: Path) -> Callable[[Path, Path], None]:
    """Create symbolic links, skipping only where this account is refused one."""
    probe = tmp_path / "symlink-probe"
    try:
        probe.symlink_to(tmp_path, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symbolic links cannot be created here: {error}")
    probe.unlink()
    return lambda link, target: link.symlink_to(target, target_is_directory=target.is_dir())


@pytest.fixture(params=["symlink", "junction"])
def link_directory(request: pytest.FixtureRequest) -> Callable[[Path, Path], None]:
    """Create each kind of directory link the platform has."""
    if request.param == "symlink":
        create_symlink = request.getfixturevalue("symlink")

        def symlink_directory(link: Path, target: Path) -> None:
            create_symlink(link, target)

        return symlink_directory
    if sys.platform != "win32":
        pytest.skip("junctions exist only on Windows")
    import _winapi

    def junction_directory(link: Path, target: Path) -> None:
        _winapi.CreateJunction(str(target), str(link))

    return junction_directory


def _write(root: Path, names: Iterable[str]) -> dict[str, str]:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(f"content of {name}", encoding="utf-8")
    return {name: digest(root / name) for name in names}


def _stage(
    bootstrap: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    files: dict[str, str],
    startup: Iterable[str] = ("python.exe",),
) -> None:
    """Point the shipped bootstrap at a synthetic package root built for this interpreter."""
    # The interpreter host compiles its own build in; the package record names it under interpreter.
    host = {"version": "1", "build_number": 1, "build_id": "2026101901", "build_date": "d"}
    build = {
        "version": "1",
        "python": ".".join(map(str, sys.version_info[:3])),
        "interpreter": {key: host[key] for key in ("build_number", "build_id", "build_date")},
    }
    (root / BUILD).parent.mkdir(parents=True, exist_ok=True)
    (root / BUILD).write_text(json.dumps(build), encoding="utf-8")
    manifest = {
        "build": build,
        "files": {**files, BUILD: digest(root / BUILD)},
        "startup_files": list(startup),
        "delegated_inventories": {},
        "user_docs": {"directory": "docs/user", "bundled": False},
    }
    (root / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    (root / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(sys, "cadrumo_build", host, raising=False)
    # An absolute package root replaces the executable-relative anchor when joined.
    layout = {
        "package_root_from_executable": str(root),
        "files": {
            "package_manifest": MANIFEST,
            "build_metadata": BUILD,
            "native_manifest": NATIVE_MANIFEST,
            "path_file": PATH_FILE,
        },
    }
    monkeypatch.setattr(bootstrap, "LAYOUT", layout)


def _refusal(bootstrap: types.ModuleType, *, full: bool = True) -> str:
    with pytest.raises(ImportError) as refused:
        bootstrap.verify(full=full)
    return str(refused.value)


@pytest.fixture
def import_package(root: Path, bootstrap: types.ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = ["cadrumo/site-packages", "cadrumo/site-packages/win32"]
    for directory in paths:
        (root / directory).mkdir(parents=True, exist_ok=True)
    (root / PATH_FILE).write_text("site-packages\nsite-packages/win32\n", encoding="utf-8")
    (root / NATIVE_MANIFEST).parent.mkdir(parents=True)
    (root / NATIVE_MANIFEST).write_text(json.dumps({"python_paths": paths, "modules": {}}), encoding="utf-8")
    files = {**_write(root, NAMES), **{name: digest(root / name) for name in (PATH_FILE, NATIVE_MANIFEST)}}
    _stage(bootstrap, monkeypatch, root, files)
    monkeypatch.setattr(sys, "path", [])
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))


@pytest.mark.parametrize("spelling", ["native", "posix", "case"])
def test_import_paths_keep_existing_directory_identity_and_append_only_new_paths(
    root: Path, bootstrap: types.ModuleType, import_package: None, spelling: str
) -> None:
    packages = root / "cadrumo/site-packages"
    existing = packages.as_posix() if spelling == "posix" else str(packages)
    if spelling == "case" and os.name == "nt":
        existing = existing.upper()
    sys.path.append(existing)

    bootstrap.install()

    assert sys.path == [existing, str(packages / "win32")]


@pytest.mark.parametrize(
    ("content", "refusal"),
    [
        ("import os\n", "Executable .pth directives are forbidden"),
        ("import\tos\n", "Executable .pth directives are forbidden"),
        ("../../outside\n", "Invalid package-relative path"),
        ("site-packages\n", "Package .pth does not match the assembled import contract"),
    ],
)
def test_import_path_deduplication_keeps_directive_escape_and_contract_refusals(
    root: Path,
    bootstrap: types.ModuleType,
    import_package: None,
    monkeypatch: pytest.MonkeyPatch,
    content: str,
    refusal: str,
) -> None:
    (root / PATH_FILE).write_text(content, encoding="utf-8")
    _stage(bootstrap, monkeypatch, root, {name: digest(root / name) for name in (*NAMES, PATH_FILE, NATIVE_MANIFEST)})

    with pytest.raises(ImportError, match=refusal):
        bootstrap.install()


def test_a_complete_package_starts_and_unlisted_files_stay_a_full_check_matter(
    root: Path, bootstrap: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stage(bootstrap, monkeypatch, root, _write(root, NAMES))
    bootstrap.verify()
    bootstrap.verify(full=True)
    _write(root, ["lib/stray.py", "unlisted/stray.py"])
    bootstrap.verify()
    assert _refusal(bootstrap, full=True).startswith("Unexpected package files")


def test_the_host_entry_refuses_a_mixed_build_before_preparing_native_code(
    root: Path, bootstrap: types.ModuleType, prepared: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "cadrumo/site-packages").mkdir(parents=True)
    (root / PATH_FILE).write_text("site-packages\n", encoding="utf-8")
    (root / NATIVE_MANIFEST).parent.mkdir(parents=True)
    (root / NATIVE_MANIFEST).write_text(
        json.dumps({"python_paths": ["cadrumo/site-packages"], "modules": {}}), encoding="utf-8"
    )
    files = {**_write(root, NAMES), **{name: digest(root / name) for name in (PATH_FILE, NATIVE_MANIFEST)}}
    _stage(bootstrap, monkeypatch, root, files)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    bootstrap.install()
    assert prepared == [root]
    assert isinstance(sys.meta_path[0], bootstrap.NativeModules)
    # A start never looks at package files beyond the build record: a missing one is left to the
    # import that needs it and to the full check.
    (root / "lib/deep/b.py").unlink()
    bootstrap.install()
    assert prepared == [root, root]
    build = json.loads((root / BUILD).read_text(encoding="utf-8"))
    (root / BUILD).write_text(
        json.dumps({**build, "interpreter": {**build["interpreter"], "build_number": 2}}), encoding="utf-8"
    )
    with pytest.raises(ImportError) as refused:
        bootstrap.install()
    assert str(refused.value) == "Incompatible CADRUMO package build: build_number"
    assert prepared == [root, root]


@pytest.mark.parametrize(("removed", "reported"), [("lib/deep/b.py", "lib/deep/b.py"), ("lib", "lib/a.py")])
def test_a_missing_file_or_directory_is_refused(
    root: Path, bootstrap: types.ModuleType, monkeypatch: pytest.MonkeyPatch, removed: str, reported: str
) -> None:
    _stage(bootstrap, monkeypatch, root, _write(root, NAMES))
    if (root / removed).is_dir():
        shutil.rmtree(root / removed)
    else:
        (root / removed).unlink()
    bootstrap.verify()
    assert _refusal(bootstrap) == MISSING.format(reported)


def test_a_directory_where_a_file_belongs_is_refused(
    root: Path, bootstrap: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stage(bootstrap, monkeypatch, root, _write(root, NAMES))
    (root / "lib/a.py").unlink()
    (root / "lib/a.py").mkdir()
    assert _refusal(bootstrap) == MISSING.format("lib/a.py")


def test_a_file_where_a_directory_belongs_is_refused(
    root: Path, bootstrap: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stage(bootstrap, monkeypatch, root, _write(root, NAMES))
    shutil.rmtree(root / "lib/deep")
    (root / "lib/deep").write_text("not a directory", encoding="utf-8")
    assert _refusal(bootstrap) == MISSING.format("lib/deep/b.py")


@pytest.mark.parametrize("target", ["outside", "inside"])
def test_a_file_replaced_by_a_symbolic_link_is_refused(
    tmp_path: Path,
    root: Path,
    bootstrap: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    symlink: Callable[[Path, Path], None],
    target: str,
) -> None:
    _stage(bootstrap, monkeypatch, root, _write(root, NAMES))
    original = (tmp_path / "a.py") if target == "outside" else (root / "lib/original.py")
    (root / "lib/a.py").replace(original)
    symlink(root / "lib/a.py", original)
    assert digest(root / "lib/a.py") == digest(original)
    bootstrap.verify()
    assert _refusal(bootstrap) == INVALID.format("lib/a.py")


@pytest.mark.parametrize(("linked", "reported"), [("lib", "lib/a.py"), ("lib/deep", "lib/deep/b.py")])
def test_a_directory_replaced_by_a_link_to_an_identical_tree_is_refused(
    tmp_path: Path,
    root: Path,
    bootstrap: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    link_directory: Callable[[Path, Path], None],
    linked: str,
    reported: str,
) -> None:
    _stage(bootstrap, monkeypatch, root, _write(root, NAMES))
    identical = tmp_path / "identical"
    shutil.move(root / linked, identical)
    link_directory(root / linked, identical)
    assert all((root / name).is_file() for name in NAMES)
    bootstrap.verify()
    assert _refusal(bootstrap) == INVALID.format(reported)


@pytest.mark.parametrize(
    "entry",
    [
        "../outside.py",
        "lib/../../outside.py",
        "lib/../python.exe",
        "/python.exe",
        "{root}/python.exe",
        "C:/python.exe",
        "lib\\a.py",
        "lib//a.py",
        "./python.exe",
        "lib/",
        "",
    ],
    ids=[
        "dot-dot",
        "nested-dot-dot",
        "dot-dot-inside",
        "absolute",
        "absolute-inside",
        "drive",
        "backslash",
        "empty-segment",
        "dot",
        "trailing-slash",
        "empty",
    ],
)
def test_an_entry_that_is_not_a_plain_relative_path_is_refused_before_the_package_is_read(
    tmp_path: Path,
    root: Path,
    bootstrap: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    calls: Counter[str],
    entry: str,
) -> None:
    (tmp_path / "outside.py").write_text("outside the package", encoding="utf-8")
    entry = entry.format(root=root.as_posix())
    # Listed last, so a check made entry by entry would already have walked the valid ones.
    _stage(bootstrap, monkeypatch, root, {**_write(root, NAMES), entry: "0" * 64})
    calls.clear()
    assert _refusal(bootstrap) == INVALID.format(entry)
    assert calls["scandir"] == 0


@pytest.mark.parametrize("spelled", ["LIB/a.py", "lib/A.PY", "LIB/DEEP/B.PY"])
def test_a_differently_cased_name_is_present_exactly_where_the_filesystem_says_so(
    root: Path, bootstrap: types.ModuleType, monkeypatch: pytest.MonkeyPatch, spelled: str
) -> None:
    files = _write(root, NAMES)
    files[spelled] = files.pop(spelled.lower())
    _stage(bootstrap, monkeypatch, root, files)
    if (root / spelled).is_file():
        bootstrap._present(root, [spelled])
    else:
        assert _refusal(bootstrap) == MISSING.format(spelled)


def test_a_differently_cased_name_does_not_let_a_linked_directory_through(
    tmp_path: Path,
    root: Path,
    bootstrap: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    link_directory: Callable[[Path, Path], None],
) -> None:
    files = {name.replace("lib/a.py", "LIB/a.py"): value for name, value in _write(root, NAMES).items()}
    _stage(bootstrap, monkeypatch, root, files)
    identical = tmp_path / "identical"
    shutil.move(root / "lib", identical)
    link_directory(root / "lib", identical)
    folded = (root / "LIB/a.py").is_file()
    assert _refusal(bootstrap) == (INVALID if folded else MISSING).format("LIB/a.py")


def test_a_start_reads_only_the_build_record_however_large_the_package(
    tmp_path: Path, bootstrap: types.ModuleType, monkeypatch: pytest.MonkeyPatch, calls: Counter[str]
) -> None:
    directories = ("lib", "lib/deep", "lib/deep/er", "bin")

    def start(files_per_directory: int, *, full: bool = False) -> tuple[Counter[str], Path, list[Path]]:
        root = (tmp_path / f"package-{files_per_directory}-{full}").resolve()
        names = [f"{directory}/m{index}.py" for directory in directories for index in range(files_per_directory)]
        _stage(bootstrap, monkeypatch, root, _write(root, ["python.exe", *names]))
        calls.clear()
        bootstrap.verify(full=full)
        return Counter(calls), root, [root / name for name in names]

    few, _, _ = start(2)
    many, root, files = start(60)
    # A start lists no directory and probes no package file, so its cost does not grow with the package.
    assert few["scandir"] == many["scandir"] == 0
    assert few == many
    # Nor does it parse the package inventory: the full check is the build's, not every start's.
    (root / MANIFEST).unlink()
    bootstrap.verify()
    # The full check still lists each directory once however many files it holds: the root, data/
    # for the build record, and the package directories.
    full_few, _, _ = start(2, full=True)
    full_many, _, _ = start(60, full=True)
    assert full_few["scandir"] == full_many["scandir"] == len(directories) + 2
    # The counters do see a probe made file by file, so the equality above is not blind to one.
    calls.clear()
    assert all(file.resolve().is_file() for file in files)
    assert sum(calls.values()) >= len(files)
