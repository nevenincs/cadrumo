"""Unit tests for the registry-backed :class:`~cadrumo.domain.categories.SpendingCategory` surface.

Locks two structural properties on the taxonomy:

* The governed catalogue is large enough (at least the project's mandated
  count of distinct deductible categories).
* Every projected :class:`~cadrumo.domain.categories.SpendingCategory` token is
  assigned to exactly one
  :class:`~cadrumo.domain.categories.SpendingCategoryFamily` through the
  public catalogue projection.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from pydantic import TypeAdapter, ValidationError

from ....core.errors.hierarchy import InternalInvariantError
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_boundary import validate_governed_model
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ..spending_category import SpendingCategory, SpendingCategoryFamily, family_for, validate_spending_category
from ..spending_category_catalogue import resolve_spending_category_catalogue

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_spending_category_catalogue_is_large_enough(operation: PinnedAuthorityOperation) -> None:
    """The taxonomy must expose at least the mandated category count."""
    with outside_governed_fact_validation():
        catalogue = resolve_spending_category_catalogue(authority=operation)
    assert len(catalogue.categories) >= 25


def test_every_category_belongs_to_exactly_one_family(operation: PinnedAuthorityOperation) -> None:
    """Each category must be assigned to one and only one coarse family."""
    with outside_governed_fact_validation():
        catalogue = resolve_spending_category_catalogue(authority=operation)
        memberships: dict[SpendingCategory, int] = dict.fromkeys(catalogue.categories, 0)
        for family in SpendingCategoryFamily:
            for category in catalogue.categories_for_family(family):
                memberships[category] += 1
                assert family_for(category, authority=operation) is family
    offenders = {category.value: count for category, count in memberships.items() if count != 1}
    assert offenders == {}


def test_spending_category_validates_structurally_without_scope_and_governs_with_authority(
    operation: PinnedAuthorityOperation,
) -> None:
    """Structural Pydantic decoding needs no scope; governed validation takes explicit authority."""
    adapter = TypeAdapter(SpendingCategory)
    with outside_governed_fact_validation():
        token = adapter.validate_python("material_oficina")
        assert str(token) == "material_oficina"
        with pytest.raises(ValidationError):
            adapter.validate_python("   ")

        validated = validate_spending_category(token, authority=operation)
        assert validated is token
        assert validate_governed_model(token, authority=operation) is token

        with pytest.raises(RegistryValidationError):
            validate_spending_category("unknown_category_xyz", authority=operation)
        with pytest.raises(InternalInvariantError, match="explicit GovernedFactSource"):
            validate_spending_category(token, authority=cast(Any, None))
