"""Keep the live preview's private copy of ``docs/`` in step with the checkout.

The preview builds, like every full build, read a copy of the sources rather
than ``docs/`` itself (see :func:`dev.docs.build.full_build_source`), because a
build writes its generated pages into the tree it reads. The server watches
``docs/`` and runs :func:`sync_docs_source` before each rebuild, so an edit
reaches the copy and nothing the build writes reaches the checkout.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path, PurePosixPath

from cadrumo.core.directory_scan import scan_directory

from .generated_pages import GENERATED_PAGE_ROOTS


def is_build_written(relative: PurePosixPath) -> bool:
    """Return whether a ``docs/``-relative path is written by the build, not authored."""
    parts = relative.parts
    if not parts:
        return False
    if parts[0] in GENERATED_PAGE_ROOTS or parts[0] == "_build" or "__pycache__" in parts:
        return True
    if parts[0] == "api" and relative.suffix == ".rst":
        return True
    return relative.as_posix() == "_static/cli-tree.json"


def _authored_files(root: Path) -> dict[PurePosixPath, Path]:
    files: dict[PurePosixPath, Path] = {}
    for path in scan_directory(root, recursive=True, prune_directories=("_build", "__pycache__")):
        if path.is_symlink():
            raise RuntimeError(f"refusing to mirror a linked documentation source: {path}")
        if not path.is_file():
            continue
        relative = PurePosixPath(path.relative_to(root).as_posix())
        if not is_build_written(relative):
            files[relative] = path
    return files


def _same_file(source: Path, copy: Path) -> bool:
    """Compare a mirrored file by its copied size and time first, then by bytes."""
    source_stat, copy_stat = source.stat(), copy.stat()
    if source_stat.st_size != copy_stat.st_size:
        return False
    if source_stat.st_mtime_ns == copy_stat.st_mtime_ns:
        return True
    return source.read_bytes() == copy.read_bytes()


def sync_docs_source(docs_root: Path, target: Path) -> int:
    """Mirror the authored files of ``docs_root`` into ``target``; return how many changed.

    A file is copied when it is new or its bytes differ, and an authored file
    the checkout no longer holds is removed. Build-written paths in ``target``
    are the build's own and are left alone.
    """
    target.mkdir(parents=True, exist_ok=True)
    source = _authored_files(docs_root)
    mirrored = _authored_files(target)
    changed = 0
    for relative, path in source.items():
        destination = target / Path(relative)
        current = mirrored.get(relative)
        if current is not None and _same_file(path, current):
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        changed += 1
    for relative in mirrored.keys() - source.keys():
        (target / Path(relative)).unlink()
        changed += 1
    return changed


def main(argv: list[str] | None = None) -> int:
    """Mirror ``docs/`` into the preview's private copy: ``serve_source DOCS_ROOT TARGET``."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m dev.docs.serve_source DOCS_ROOT TARGET", file=sys.stderr)
        return 2
    changed = sync_docs_source(Path(args[0]), Path(args[1]))
    print(f"Documentation sources mirrored into the preview copy: {changed} changed.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
