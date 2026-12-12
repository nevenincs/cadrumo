"""Rung states, per-rung verdicts, the ladder report and the ``--expect-green`` gate.

A rung is ``pass`` or ``fail`` once every part of the capability it needs is
present in the product; ``not_reachable`` names the parts it found missing;
``not_run`` names the input the run lacked (a package, a mode, a second host).
A sub-check that joins a rung later carries its own state, so a part that is
still missing never turns its rung into a failure.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

_FROZEN: Final = ConfigDict(frozen=True, strict=True, extra="forbid")


class RungState(StrEnum):
    """What a rung, or one of its sub-checks, showed on this run."""

    PASSED = "pass"
    FAIL = "fail"
    NOT_REACHABLE = "not_reachable"
    NOT_RUN = "not_run"


class SubCheckVerdict(BaseModel):
    """The state of one later-joining part of a rung's pass condition."""

    model_config = _FROZEN

    name: str = Field(min_length=1)
    state: RungState
    missing: tuple[str, ...] = ()
    detail: str = ""


class RungVerdict(BaseModel):
    """One rung's state, the parts it found missing, its sub-checks and a value-free detail."""

    model_config = _FROZEN

    id: str = Field(pattern=r"^(R[0-9]{2}|K[0-9])$")
    slug: str = Field(pattern=r"^[a-z0-9]+(?:[.-][a-z0-9]+)*$")
    state: RungState
    missing: tuple[str, ...] = ()
    sub_checks: tuple[SubCheckVerdict, ...] = ()
    detail: str = ""


class PackageComparison(BaseModel):
    """Whether the package the keep-green rungs ran on carries the checkout's first-party modules."""

    model_config = _FROZEN

    checkout: str = Field(pattern=r"^(match|mismatch)$")
    differing_modules: int = Field(ge=0)
    stale_modules: tuple[str, ...] = ()
    """The differing modules of the packages the keep-green rungs exercise; any one makes those rungs ``not_run``."""


class LadderReport(BaseModel):
    """Every rung of the catalogue as one run found it, on one system and in one mode."""

    model_config = _FROZEN

    system: str = Field(pattern=r"^(windows|linux|macos)$")
    mode: str = Field(pattern=r"^(harness|attach)$")
    rungs: tuple[RungVerdict, ...]
    package: PackageComparison | None = None

    def slugs(self) -> tuple[str, ...]:
        """Return the catalogue's slugs in report order."""
        return tuple(rung.slug for rung in self.rungs)

    def failed(self) -> tuple[str, ...]:
        """Return the slugs whose state is ``fail``."""
        return tuple(rung.slug for rung in self.rungs if rung.state is RungState.FAIL)

    def passed(self) -> tuple[str, ...]:
        """Return the slugs whose state is ``pass``: the green set this run can hand on."""
        return tuple(rung.slug for rung in self.rungs if rung.state is RungState.PASSED)


class UnknownRungError(ValueError):
    """An ``--expect-green`` name is not a rung of the closed catalogue."""


def expected_green(report: LadderReport, names: Iterable[str]) -> tuple[str, ...]:
    """Return the expected-green slugs that are not ``pass``; refuse a name outside the catalogue.

    A name may be a slug or a rung id. A rung that was green and is now
    ``fail``, ``not_reachable`` or ``not_run`` is returned alike: once green, a
    rung that fell back is red.
    """
    by_name = {rung.slug: rung for rung in report.rungs} | {rung.id: rung for rung in report.rungs}
    red: list[str] = []
    for name in names:
        rung = by_name.get(name)
        if rung is None:
            raise UnknownRungError(name)
        if rung.state is not RungState.PASSED and rung.slug not in red:
            red.append(rung.slug)
    return tuple(red)


def gate_exit_code(report: LadderReport, expect_green: Sequence[str]) -> int:
    """Return 0 only when no rung failed and every expected-green rung passed."""
    return 1 if report.failed() or expected_green(report, expect_green) else 0
