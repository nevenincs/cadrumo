"""The planted defect for K1: a package copy whose runtime admits any process as a service-tree descendant.

``python -m dev.mcp_eval.door_ladder.planted_defect --package DIR`` copies the
package into the run directory, makes the copy's descendant check accept every
peer, runs K1 on the copy and exits 0 only when K1 fails because a tool server
started outside the service tree was admitted. The copy no longer matches its
manifest, so it is read without verification; it is a fixture and never a
package, and it is removed once K1 has run, after its resolved path is checked
to lie inside the run directory. The run directory, which the run creates,
is removed at the end; the verdict is printed.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path
from typing import Final

from .catalogue import RunInput, rung
from .evaluation import evaluate_rung
from .ladder import default_run_directory
from .product_facts import gather_product_facts
from .service_tree import OUTSIDE_ADMITTED, PackageInput, ServiceTreeRun, service_tree_checks
from .verdicts import RungState, RungVerdict

_MODULE: Final = Path("cadrumo_runtime") / "adapters" / "service_verification.py"
_CHECK: Final = re.compile(r'(    def verify_descendant\(\n(?:.*\n)*?        """[^\n]*"""\n)', re.MULTILINE)


class PlantError(RuntimeError):
    """The package copy does not hold the descendant check this defect replaces."""


def plant(package: Path, destination: Path) -> Path:
    """Copy ``package`` to ``destination`` and make its descendant check accept every peer; return the copy."""
    shutil.copytree(package, destination, symlinks=True)
    modules = [path for path in destination.rglob(_MODULE.name) if path.as_posix().endswith(_MODULE.as_posix())]
    if len(modules) != 1:
        raise PlantError(f"the copy holds {len(modules)} descendant-check modules")
    module = modules[0]
    source = module.read_text(encoding="utf-8")
    planted, count = _CHECK.subn(r"\1        return True\n", source)
    if count != 1:
        raise PlantError("the descendant check's shape is not the one this defect replaces")
    module.write_text(planted, encoding="utf-8", newline="\n")
    for compiled in module.parent.glob(f"__pycache__/{module.stem}.*.pyc"):
        compiled.unlink()
    return destination


def remove_copy(copy: Path, run_directory: Path) -> None:
    """Remove the planted copy, refusing a resolved path outside ``run_directory`` or a link."""
    if not copy.exists() and not copy.is_symlink():
        return
    resolved, parent = copy.resolve(strict=True), run_directory.resolve(strict=True)
    if copy.is_symlink() or resolved == parent or not resolved.is_relative_to(parent):
        raise PlantError("the planted copy is not a directory inside the run directory")
    shutil.rmtree(resolved)
    if resolved.exists():
        raise PlantError("the planted copy could not be removed")


def remove_run_directory(run_directory: Path) -> None:
    """Remove the run's own directory, refusing a link or a path that is not a directory."""
    if run_directory.is_symlink() or not run_directory.is_dir():
        raise PlantError("the run directory is not a directory this run created")
    shutil.rmtree(run_directory.resolve(strict=True))
    if run_directory.exists():
        raise PlantError("the run directory could not be removed")


def main(arguments: list[str] | None = None) -> int:
    """Run K1 on a planted copy; exit 0 only when K1 fails on the outside tool server's admission."""
    parser = argparse.ArgumentParser(prog="python -m dev.mcp_eval.door_ladder.planted_defect", description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, help="a directory the run creates; it must not exist yet")
    options = parser.parse_args(arguments)
    if options.run_dir is None:
        run_directory = default_run_directory()
    else:
        run_directory = options.run_dir.resolve()
        run_directory.mkdir(parents=True)
    try:
        verdict = _planted_verdict(options.package, run_directory)
    finally:
        remove_run_directory(run_directory)
    sys.stdout.write(verdict.model_dump_json(indent=2) + "\n")
    return 0 if verdict.state is RungState.FAIL and verdict.detail == OUTSIDE_ADMITTED else 1


def _planted_verdict(package: Path, run_directory: Path) -> RungVerdict:
    destination = run_directory / "planted-package"
    try:
        copy = plant(package.resolve(strict=True), destination)
        run = ServiceTreeRun(PackageInput(copy, "", matches_checkout=False, differing_modules=0), run_directory)
        try:
            verdict = evaluate_rung(
                rung("inside.bundled-agent"),
                gather_product_facts(run_directory),
                frozenset({RunInput.PACKAGE}),
                service_tree_checks(run)["inside.bundled-agent"],
            )
        finally:
            run.close()
    finally:
        remove_copy(destination, run_directory)
    return verdict


if __name__ == "__main__":
    sys.exit(main())
