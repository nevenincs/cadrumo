"""Run the whole catalogue once and report every rung, in one command on every system."""

from __future__ import annotations

import sys
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from dev.temporary_output import prepare_temp_root

from .catalogue import RUNGS, Rung, RunInput
from .evaluation import RungCheck, evaluate
from .probe import DoorRun, door_checks
from .product_facts import ProductFacts, gather_product_facts
from .service_tree import PackageInput, ServiceTreeRun, package_missing_parts, read_package, service_tree_checks
from .verdicts import LadderReport, PackageComparison


def this_system() -> str:
    """Name the system the run is on."""
    if sys.platform == "win32":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def default_run_directory() -> Path:
    """Return a fresh run directory under the checkout's temporary root."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    directory = prepare_temp_root() / f"{stamp}-door-ladder" / uuid4().hex
    directory.mkdir(parents=True)
    return directory


@dataclass(frozen=True, slots=True)
class LadderRequest:
    """What one run is given: its mode, its directory and the optional package."""

    mode: str
    run_directory: Path
    package: Path | None = None


def run_ladder(
    request: LadderRequest, *, facts: ProductFacts | None = None, rungs: tuple[Rung, ...] = RUNGS
) -> LadderReport:
    """Evaluate every rung on the real product, starting only what a reachable rung needs."""
    facts = gather_product_facts() if facts is None else facts
    inputs: set[RunInput] = set()
    if request.mode == "attach":
        inputs.add(RunInput.ATTACH_MODE)
    package: PackageInput | None = None
    extra_missing: dict[str, tuple[str, ...]] = {}
    if request.package is not None:
        package = read_package(request.package)
        inputs.add(RunInput.PACKAGE)
        extra_missing = package_missing_parts(package.root)
    with ExitStack() as resources:
        door = DoorRun(request.run_directory)
        resources.callback(door.close)
        checks: dict[str, RungCheck] = dict(door_checks(door))
        if package is not None:
            tree = ServiceTreeRun(package, request.run_directory)
            resources.callback(tree.close)
            checks.update(service_tree_checks(tree))
        verdicts = evaluate(rungs, facts, frozenset(inputs), checks, extra_missing)
    comparison = (
        None
        if package is None
        else PackageComparison(
            checkout="match" if package.matches_checkout else "mismatch",
            differing_modules=package.differing_modules,
        )
    )
    return LadderReport(system=this_system(), mode=request.mode, rungs=verdicts, package=comparison)
