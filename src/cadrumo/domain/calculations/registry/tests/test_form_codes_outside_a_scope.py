"""A client holds no authority: its models stand on their technical bounds, and nothing leases one."""

from __future__ import annotations

import pytest

from .....core.errors.hierarchy import CoreValidationError, InternalInvariantError
from ....contribuyente.family_types import RentaAscendantProfile
from ....invoices.business_premises import SituacionInmueble
from ..authority import PinnedAuthorityOperation
from ..form_codes import (
    exceeds_form_bound,
    exceeds_form_bound_for,
    form_codes_in_scope,
    require_form_fit,
    require_form_fit_for,
    require_form_width,
    require_form_width_for,
    resolve_form_codes,
)
from .fact_scope import outside_governed_fact_validation

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_a_validator_outside_a_scope_has_no_form_fact_to_read() -> None:
    assert form_codes_in_scope() is None
    assert not exceeds_form_bound(10**6, "m100.ascendant_cohabiting_descendants_max")


def test_a_runtime_result_validates_in_a_client_with_no_authority() -> None:
    assert require_form_width("12345", "m210.tipo_renta_digits") == "12345"
    assert require_form_fit("x" * 64, "withholding.subclave_max") == "x" * 64


def test_a_model_with_a_registry_bound_validates_in_a_client_with_no_authority() -> None:
    profile = RentaAscendantProfile.model_validate({"birth_date": "1940-01-01", "cohabiting_descendant_count": 3})
    assert profile.cohabiting_descendant_count == 3


def test_code_that_needs_the_value_refuses_outside_a_scope() -> None:
    with outside_governed_fact_validation(), pytest.raises(InternalInvariantError, match="generation-pinned"):
        SituacionInmueble.form_codes()


def test_explicit_form_bound_and_width_helpers_enforce_outside_ambient_scope(
    operation: PinnedAuthorityOperation,
) -> None:
    with outside_governed_fact_validation():
        codes = resolve_form_codes("form-row-codes", authority=operation)
        limit = codes.integer("m100.ascendant_cohabiting_descendants_max")
        assert not exceeds_form_bound_for(limit, "m100.ascendant_cohabiting_descendants_max", authority=operation)
        assert exceeds_form_bound_for(limit + 1, "m100.ascendant_cohabiting_descendants_max", authority=operation)

        width = codes.integer("m210.tipo_renta_digits")
        assert require_form_width_for("1" * width, "m210.tipo_renta_digits", authority=operation) == "1" * width
        assert require_form_width_for(None, "m210.tipo_renta_digits", authority=operation) is None
        with pytest.raises(CoreValidationError, match=r"m210\.tipo_renta_digits"):
            require_form_width_for("1" * (width + 1), "m210.tipo_renta_digits", authority=operation)

        fit_limit = codes.integer("withholding.subclave_max")
        assert require_form_fit_for("1" * fit_limit, "withholding.subclave_max", authority=operation) == "1" * fit_limit
        assert require_form_fit_for(None, "withholding.subclave_max", authority=operation) is None
        with pytest.raises(CoreValidationError, match=r"withholding\.subclave_max"):
            require_form_fit_for("1" * (fit_limit + 1), "withholding.subclave_max", authority=operation)
