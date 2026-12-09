"""Run the whole catalogue once and report every rung, in one command on every system.

A package whose first-party modules or native images differ from the checkout
is not started:
its keep-green rungs are ``not_run`` with ``package.stale``, so an
``--expect-green`` naming them fails until the package is refreshed.
"""

from __future__ import annotations

import sys
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from uuid import uuid4

from dev.temporary_output import prepare_temp_root

from .catalogue import RUNGS, Rung, RunInput
from .evaluation import RungCheck, evaluate, not_run_verdict
from .probe import DoorRun, door_checks
from .product_facts import ProductFacts, gather_product_facts
from .service_tree import (
    STALE_PACKAGE,
    PackageInput,
    ServiceTreeRun,
    package_missing_parts,
    read_package,
    service_tree_checks,
)
from .verdicts import LadderReport, PackageComparison, RungVerdict

_SHOWN: Final = 10
"""How many differing modules a stale verdict's detail names; the report's package section lists them all."""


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
    """What one run is given: its mode, its directory, the optional package and whether K3 is declared inverted."""

    mode: str
    run_directory: Path
    package: Path | None = None
    k3_inverted: bool = False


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
    stale = () if package is None else package.stale_modules
    with ExitStack() as resources:
        door = DoorRun(request.run_directory, facts)
        resources.callback(door.close)
        checks: dict[str, RungCheck] = dict(door_checks(door))
        if package is not None and not stale:
            tree = ServiceTreeRun(package, request.run_directory)
            resources.callback(tree.close)
            checks.update(service_tree_checks(tree, k3_inverted=request.k3_inverted))
        verdicts = stale_keep_green_verdicts(
            evaluate(
                tuple(item for item in rungs if not (stale and item.keep_green)),
                facts,
                frozenset(inputs),
                checks,
                extra_missing,
            ),
            rungs,
            stale,
        )
    comparison = (
        None
        if package is None
        else PackageComparison(
            checkout="match" if package.matches_checkout else "mismatch",
            differing_modules=package.differing_modules,
            stale_modules=package.stale_modules,
        )
    )
    return LadderReport(system=this_system(), mode=request.mode, rungs=verdicts, package=comparison)


def stale_keep_green_verdicts(
    evaluated: tuple[RungVerdict, ...], rungs: tuple[Rung, ...], stale: tuple[str, ...]
) -> tuple[RungVerdict, ...]:
    """Return every rung's verdict in catalogue order, a keep-green rung ``not_run`` on a stale package."""
    by_slug = {item.slug: item for item in evaluated}
    shown = ", ".join(stale[:_SHOWN])
    detail = f"{len(stale)} differing: {shown}" + (", ..." if len(stale) > _SHOWN else "")
    return tuple(
        not_run_verdict(item, (STALE_PACKAGE,), detail) if stale and item.keep_green else by_slug[item.slug]
        for item in rungs
    )
