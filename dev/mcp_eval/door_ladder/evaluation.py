"""Turn the catalogue, the product's facts, the run's inputs and the rung checks into verdicts.

The order is fixed: a rung whose input the run lacks is ``not_run``; one with
a missing part is ``not_reachable`` and names every missing part; only then
does its check run, and its state is ``pass`` or ``fail``. A sub-check is
judged on its own input and parts: missing ones keep it ``not_reachable``
without touching the rung, and once present it must be evaluated by the check,
whose failure fails the rung.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from .catalogue import Rung, RunInput, SubCheck
from .parts import missing_parts
from .product_facts import ProductFacts
from .verdicts import RungState, RungVerdict, SubCheckVerdict


class DriverMissingError(Exception):
    """Every part of a rung is in the product, but the ladder cannot yet drive the capability.

    The rung is then ``fail``: a capability that has landed is driven by the
    ladder in the change that lands it, and is never reported as not built.
    """

    def __init__(self, capability: str) -> None:
        """Name the capability the ladder has no driver for."""
        super().__init__(capability)
        self.capability = capability


def this_system() -> str:
    """Name the system the run is on."""
    if sys.platform == "win32":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


class UnportedPlatformError(Exception):
    """The ladder's probe of a landed capability has no port to this system yet; the rung is ``not_run``.

    It names the condition ``platform.<system>`` and, in the detail, the probe
    part that is not ported, so a system the ladder cannot yet drive never
    reads as the product's ``fail`` nor as its ``pass``.
    """

    def __init__(self, probe: str) -> None:
        """Name the probe part that has no port to this system."""
        super().__init__(probe)
        self.probe = probe
        self.condition = f"platform.{this_system()}"


class PartMissingError(Exception):
    """A part the check can only read at run time is absent; the rung is then ``not_reachable`` and names it.

    For a part of the product under test that the facts read from source cannot
    show, and for the harness part a check drives the product through: a
    harness that no longer satisfies the product is reported as missing, never
    as the product's fail.
    """

    def __init__(self, part: str) -> None:
        """Name the missing part."""
        super().__init__(part)
        self.part = part


class RunConditionError(Exception):
    """The run's own surroundings stopped a check, such as an address another program holds; the rung is ``not_run``.

    It names the condition, never the product: an environment that keeps a
    check from running says nothing about the capability under test.
    """

    def __init__(self, condition: str) -> None:
        """Name the condition the run lacked."""
        super().__init__(condition)
        self.condition = condition


class LadderCheckError(AssertionError):
    """A rung's check observed an outcome that contradicts its pass condition; the message is value-free."""


@dataclass(frozen=True, slots=True)
class CheckOutcome:
    """A rung check's result and the results of the sub-checks it evaluated."""

    state: RungState
    detail: str = ""
    sub_checks: Mapping[str, tuple[RungState, str]] = field(default_factory=lambda: MappingProxyType({}))
    """Each evaluated sub-check's state and detail; a ``not_reachable`` one's detail is the part it lacks."""
    missing: tuple[str, ...] = ()
    """The parts a ``not_reachable`` outcome lacks."""


type RungCheck = Callable[[Rung, frozenset[str]], CheckOutcome]
"""Run one rung given the names of its sub-checks that are reachable on this run."""


def _dedupe(*groups: tuple[str, ...]) -> tuple[str, ...]:
    seen: list[str] = []
    for group in groups:
        seen.extend(item for item in group if item not in seen)
    return tuple(seen)


def _not_given(needs: RunInput) -> str:
    return f"not given: {needs.value}"


def _sub_check_missing(sub_check: SubCheck, facts: ProductFacts) -> tuple[str, ...]:
    return missing_parts(sub_check.parts, facts)


def _unreached_sub_checks(
    rung: Rung, facts: ProductFacts, inputs: frozenset[RunInput], rung_missing: tuple[str, ...], state: RungState
) -> tuple[SubCheckVerdict, ...]:
    verdicts: list[SubCheckVerdict] = []
    for sub_check in rung.sub_checks:
        if sub_check.needs is not None and sub_check.needs not in inputs:
            verdicts.append(
                SubCheckVerdict(name=sub_check.name, state=RungState.NOT_RUN, detail=_not_given(sub_check.needs))
            )
            continue
        missing = _dedupe(rung_missing, _sub_check_missing(sub_check, facts))
        verdicts.append(SubCheckVerdict(name=sub_check.name, state=state, missing=missing))
    return tuple(verdicts)


def _run_check(check: RungCheck | None, rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
    if check is None:
        return CheckOutcome(RungState.FAIL, "the ladder has no check for this rung")
    try:
        return check(rung, reachable)
    except PartMissingError as error:
        return CheckOutcome(RungState.NOT_REACHABLE, missing=(error.part,))
    except RunConditionError as error:
        return CheckOutcome(RungState.NOT_RUN, missing=(error.condition,))
    except UnportedPlatformError as error:
        return CheckOutcome(
            RungState.NOT_RUN, f"not yet ported to this system: {error.probe}", missing=(error.condition,)
        )
    except DriverMissingError as error:
        return CheckOutcome(RungState.FAIL, f"the ladder has no driver for: {error.capability}")
    except LadderCheckError as error:
        return CheckOutcome(RungState.FAIL, str(error))
    except Exception as error:  # every other failure of a reachable rung is its fail, named by type only
        return CheckOutcome(RungState.FAIL, f"check raised {type(error).__name__}")


def evaluate_rung(
    rung: Rung,
    facts: ProductFacts,
    inputs: frozenset[RunInput],
    check: RungCheck | None,
    extra_missing: tuple[str, ...] = (),
) -> RungVerdict:
    """Return one rung's verdict; ``extra_missing`` names parts read from another source, such as a package."""
    if rung.needs is not None and rung.needs not in inputs:
        return RungVerdict(
            id=rung.id,
            slug=rung.slug,
            state=RungState.NOT_RUN,
            detail=_not_given(rung.needs),
            sub_checks=tuple(
                SubCheckVerdict(name=item.name, state=RungState.NOT_RUN, detail=_not_given(rung.needs))
                for item in rung.sub_checks
            ),
        )
    missing = _dedupe(missing_parts(rung.parts, facts), extra_missing)
    if missing:
        return RungVerdict(
            id=rung.id,
            slug=rung.slug,
            state=RungState.NOT_REACHABLE,
            missing=missing,
            sub_checks=_unreached_sub_checks(rung, facts, inputs, missing, RungState.NOT_REACHABLE),
        )
    reachable = frozenset(
        item.name
        for item in rung.sub_checks
        if (item.needs is None or item.needs in inputs) and not _sub_check_missing(item, facts)
    )
    outcome = _run_check(check, rung, reachable)
    if outcome.state is RungState.NOT_RUN:
        return not_run_verdict(rung, outcome.missing, outcome.detail)
    if outcome.state is RungState.NOT_REACHABLE:
        return RungVerdict(
            id=rung.id,
            slug=rung.slug,
            state=RungState.NOT_REACHABLE,
            missing=outcome.missing,
            sub_checks=_unreached_sub_checks(rung, facts, inputs, outcome.missing, RungState.NOT_REACHABLE),
        )
    sub_checks: list[SubCheckVerdict] = []
    for item in rung.sub_checks:
        if item.name not in reachable:
            sub_checks.extend(
                _unreached_sub_checks(Rung(rung.id, rung.slug, (), (item,)), facts, inputs, (), RungState.NOT_REACHABLE)
            )
            continue
        state, detail = outcome.sub_checks.get(item.name, (RungState.FAIL, "not evaluated by the rung's check"))
        if outcome.state is RungState.FAIL and item.name not in outcome.sub_checks:
            state, detail = RungState.FAIL, "the rung failed before this sub-check"
        if state is RungState.NOT_REACHABLE:
            sub_checks.append(SubCheckVerdict(name=item.name, state=state, missing=(detail,)))
            continue
        sub_checks.append(SubCheckVerdict(name=item.name, state=state, detail=detail))
    failed_sub_check = any(item.state is RungState.FAIL for item in sub_checks)
    state = RungState.FAIL if outcome.state is RungState.FAIL or failed_sub_check else outcome.state
    return RungVerdict(id=rung.id, slug=rung.slug, state=state, detail=outcome.detail, sub_checks=tuple(sub_checks))


def not_run_verdict(rung: Rung, conditions: tuple[str, ...], detail: str = "") -> RungVerdict:
    """Return a ``not_run`` verdict naming the conditions the run lacked, its sub-checks alike."""
    return RungVerdict(
        id=rung.id,
        slug=rung.slug,
        state=RungState.NOT_RUN,
        missing=conditions,
        detail=detail,
        sub_checks=tuple(
            SubCheckVerdict(name=item.name, state=RungState.NOT_RUN, missing=conditions) for item in rung.sub_checks
        ),
    )


def evaluate(
    rungs: tuple[Rung, ...],
    facts: ProductFacts,
    inputs: frozenset[RunInput],
    checks: Mapping[str, RungCheck],
    extra_missing: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[RungVerdict, ...]:
    """Return every rung's verdict in catalogue order."""
    extra = extra_missing or {}
    return tuple(evaluate_rung(item, facts, inputs, checks.get(item.slug), extra.get(item.slug, ())) for item in rungs)
