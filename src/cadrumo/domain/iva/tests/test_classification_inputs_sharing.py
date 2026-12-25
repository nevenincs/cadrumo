"""The IVA classification inputs are compiled once per authority generation and date."""

from __future__ import annotations

from datetime import date

import pytest

from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.authority_location import bundled_authority_descriptor_path
from ...calculations.registry.authority_store import SQLiteAuthorityReader
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..classification import IvaClassificationInputs, resolve_iva_classification_inputs

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_ON = date(filing_year_envelope().horizon, 3, 1)


def _declared(inputs: IvaClassificationInputs) -> tuple[object, ...]:
    """Everything a compiled rule declares except its predicate, which is a fresh closure per compilation."""
    return (
        tuple(
            (rule.rule_id, rule.category, rule.description, rule.consumes, rule.requires_reverse_charge)
            for rule in inputs.rules
        ),
        dict(inputs.rate_categories),
        inputs.rate_territories,
    )


def test_one_generation_shares_its_compiled_classification_inputs_per_date() -> None:
    reader = SQLiteAuthorityReader(bundled_authority_descriptor_path())
    other = SQLiteAuthorityReader(bundled_authority_descriptor_path())
    try:
        operation = PinnedAuthorityOperation(reader, reader.pin())
        first = resolve_iva_classification_inputs(effective_date=_ON, operation=operation)

        assert resolve_iva_classification_inputs(effective_date=_ON, operation=operation) is first
        later = PinnedAuthorityOperation(reader, reader.pin())
        assert resolve_iva_classification_inputs(effective_date=_ON, operation=later) is first
        next_day = resolve_iva_classification_inputs(effective_date=date(_ON.year, 3, 2), operation=operation)
        assert next_day is not first

        fresh = resolve_iva_classification_inputs(
            effective_date=_ON, operation=PinnedAuthorityOperation(other, other.pin())
        )
        assert fresh is not first
        assert _declared(fresh) == _declared(first)
    finally:
        reader.close()
        other.close()
