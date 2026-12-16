"""A negative receipt result that is not one of its modelo's result boxes stops publication, not a later parse."""

from __future__ import annotations

from typing import Any

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.governed_fact_scope import CandidateFactAuthority, validating_governed_facts
from cadrumo.domain.calculations.registry.result_casillas import (
    negative_receipt_result_declarations,
    result_disposition_casilla_ids,
)

from ...compiler import validator as registry_validator
from ...compiler.validate_negative_receipt_results import (
    negative_receipt_result_failures,
    validate_negative_receipt_results,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

_FACT = "modelo-result-casillas"


def _other_box(modelo: str, *, authority: PinnedAuthorityOperation) -> str:
    """A box of another modelo's results that is not among ``modelo``'s."""
    own = set(result_disposition_casilla_ids(modelo, authority=authority) or ())
    return next(
        str(casilla_id)
        for other in ("303", "111", "123", "100", "200")
        for casilla_id in result_disposition_casilla_ids(other, authority=authority) or ()
        if casilla_id not in own
    )


def test_the_registry_declares_only_result_boxes_as_negative_receipt_results(
    operation: PinnedAuthorityOperation,
) -> None:
    declared = negative_receipt_result_declarations(authority=operation)

    assert declared
    assert negative_receipt_result_failures(declared, authority=operation) == []
    assert validate_negative_receipt_results() == ()


def test_a_box_that_is_not_one_of_the_modelos_results_is_refused(operation: PinnedAuthorityOperation) -> None:
    modelo = next(iter(negative_receipt_result_declarations(authority=operation)))
    box = _other_box(modelo, authority=operation)

    [failure] = negative_receipt_result_failures({modelo: box}, authority=operation)

    assert "not one of its result boxes" in failure
    assert repr(box) in failure


def test_a_modelo_without_result_boxes_is_refused(operation: PinnedAuthorityOperation) -> None:
    [failure] = negative_receipt_result_failures({"no-such-modelo": "19"}, authority=operation)

    assert "declares no result boxes" in failure


def test_the_registry_build_refuses_a_negative_receipt_result_that_is_not_a_result_box(
    _worker_compiled_authority: Any, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    catalogues = _worker_compiled_authority.catalogues
    original = catalogues.facts.facts[_FACT]
    modelo = next(iter(negative_receipt_result_declarations(authority=operation)))
    box = _other_box(modelo, authority=operation)
    key = f"negative_receipt_results.{modelo}"
    variants = tuple(
        variant.model_copy(
            update={
                "payload": variant.payload.model_copy(
                    update={
                        "entries": tuple(
                            entry.model_copy(update={"value": box}) if entry.key == key else entry
                            for entry in variant.payload.entries
                        )
                    }
                )
            }
        )
        for variant in original.variants
    )
    assert variants != original.variants
    changed = original.model_copy(update={"variants": variants})
    facts = catalogues.facts.model_copy(update={"facts": {**catalogues.facts.facts, _FACT: changed}})
    authority = CandidateFactAuthority(facts, catalogues.require_supported_filing_years())
    validator = registry_validator.RegistryValidator(catalogues.model_copy(update={"facts": facts}))
    monkeypatch.setattr(validator, "_validate_registry_modelos", lambda _modelos, *, authority: [])
    monkeypatch.setattr(registry_validator, "validate_registry_scope", lambda _modelos: ())
    monkeypatch.setattr(registry_validator, "validate_form_geometry", lambda _modelos: ())
    monkeypatch.setattr(registry_validator, "validate_household_row_owners", lambda _modelos: ())

    with validating_governed_facts(authority), pytest.raises(RegistryValidationError, match="not one of its result"):
        validator.validate_registry(_worker_compiled_authority.modelos, authority=authority)
