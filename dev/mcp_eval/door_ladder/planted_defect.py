"""The planted defect for K1: a package copy whose runtime admits any process as a service-tree descendant.

``python -m dev.mcp_eval.door_ladder.planted_defect --package DIR`` copies the
package into the run directory, makes the copy's descendant check accept every
peer, runs K1 on the copy and exits 0 only when K1 fails because a tool server
started outside the service tree was admitted. The copy no longer matches its
manifest, so it is read without verification; it is a fixture and never a
package.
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
from .verdicts import RungState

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


def main(arguments: list[str] | None = None) -> int:
    """Run K1 on a planted copy; exit 0 only when K1 fails on the outside tool server's admission."""
    parser = argparse.ArgumentParser(prog="python -m dev.mcp_eval.door_ladder.planted_defect", description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path)
    options = parser.parse_args(arguments)
    run_directory = default_run_directory() if options.run_dir is None else options.run_dir.resolve()
    copy = plant(options.package.resolve(strict=True), run_directory / "planted-package")
    run = ServiceTreeRun(PackageInput(copy, "", matches_checkout=False, differing_modules=0), run_directory)
    try:
        verdict = evaluate_rung(
            rung("inside.bundled-agent"),
            gather_product_facts(),
            frozenset({RunInput.PACKAGE}),
            service_tree_checks(run)["inside.bundled-agent"],
        )
    finally:
        run.close()
    sys.stdout.write(verdict.model_dump_json(indent=2) + "\n")
    return 0 if verdict.state is RungState.FAIL and verdict.detail == OUTSIDE_ADMITTED else 1


if __name__ == "__main__":
    sys.exit(main())
