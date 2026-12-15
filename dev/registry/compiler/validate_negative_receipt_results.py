"""Check that each box the registry names as a negative receipt's printed zero is one of that modelo's result boxes.

A justificante parse reads the declaration to place the zero a negative receipt prints. A
malformed declaration would refuse every parse of that modelo's receipts, so the build refuses
it instead, with the same rule the parse applies.
"""

from __future__ import annotations

from collections.abc import Mapping

from cadrumo.core.errors.hierarchy import CoreValidationError
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.governed_fact_scope import (
    CandidateFactAuthority,
    GovernedFactSource,
    governed_facts_in_scope,
)
from cadrumo.domain.calculations.registry.result_casillas import (
    negative_receipt_result,
    negative_receipt_result_declarations,
)

from . import fact_providers

_RESULT_CASILLAS_FACT = "modelo-result-casillas"


def negative_receipt_result_failures(declared: Mapping[str, str], *, authority: GovernedFactSource) -> list[str]:
    """Return a failure for each declared negative receipt result that is not one of its modelo's result boxes."""
    failures: list[str] = []
    for modelo, token in sorted(declared.items()):
        try:
            negative_receipt_result(modelo, token, authority=authority)
        except (RegistryValidationError, CoreValidationError) as exc:
            failures.append(str(exc))
    return failures


def validate_negative_receipt_results() -> tuple[str, ...]:
    """Return failures for the negative receipt results the registry in scope declares."""
    authority = governed_facts_in_scope()
    if authority is None:
        return ()
    if (
        isinstance(authority, CandidateFactAuthority)
        and not fact_providers.FACT_PROVIDER_REGISTRATIONS
        and _RESULT_CASILLAS_FACT not in authority.catalogue.facts
    ):
        # A provider-free partial candidate may omit the entire family.
        return ()
    return tuple(
        negative_receipt_result_failures(negative_receipt_result_declarations(authority=authority), authority=authority)
    )


__all__ = ["negative_receipt_result_failures", "validate_negative_receipt_results"]
