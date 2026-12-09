"""Strict installed M303 oracle, receipt and completion outcome projection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, cast

from ..modelo_390_attestation import year_end_attestation_observed_at_text
from .m303_evidence_contracts import ORACLE_RESULTADO, IvaInstalledM303Error, ReopenReadback, TuiOutcome

if TYPE_CHECKING:
    pass


def mapping(value: object, *, label: str) -> Mapping[str, object]:
    """Return the value as a mapping, refusing anything else."""
    if not isinstance(value, Mapping):
        raise IvaInstalledM303Error(f"{label} returned no object")
    return cast(Mapping[str, object], value)


def text(value: object, *, label: str) -> str:
    """Return the value as non-empty text, refusing anything else."""
    if not isinstance(value, str) or not value:
        raise IvaInstalledM303Error(f"{label} returned no text")
    return value


def year_end_observed_at(year: int) -> str:
    """The attestation observation instant: noon UTC on the first day after the filing year closes.

    The attestation is admitted only from the day after the period it answers for ends.
    """
    return year_end_attestation_observed_at_text(year)


def resultado_matches_oracle(raw: object) -> bool:
    """Compare one public ``iva.resultado`` rendering with the independent 21.00 - 10.50 oracle."""
    try:
        return Decimal(str(raw)).quantize(Decimal("0.01")) == ORACLE_RESULTADO
    except (InvalidOperation, ValueError):
        return False


def require_reopen(readback: ReopenReadback | None, *, scenario: str) -> ReopenReadback:
    """Require the fresh TUI to list the verified revision as current and its workbench to show the oracle's result."""
    if readback is None or not readback.revision_listed_current or readback.revision_state != "verificado_completo":
        raise IvaInstalledM303Error(f"fresh installed TUI did not list the {scenario} revision as current and verified")
    if readback.resultado_origin != "calculated" or readback.resultado_matches_oracle is not True:
        raise IvaInstalledM303Error(
            f"fresh installed TUI workbench for {scenario} did not show a calculated iva.resultado equal to the oracle"
        )
    return readback


def require_outcomes(outcomes: Sequence[TuiOutcome], expected: Mapping[str, tuple[str, str | None]]) -> None:
    """Require each named step to have reached the expected terminal and, when named, visible notice."""
    observed = {item.step: (item.terminal_condition, item.visible_notice_key) for item in outcomes}
    for step, (condition, notice) in expected.items():
        actual = observed.get(step)
        if actual is None or actual[0] != condition or (notice is not None and actual[1] != notice):
            raise IvaInstalledM303Error(f"installed TUI step {step} observed {actual}, expected {(condition, notice)}")
