"""The casilla aggregation every Renta/impatriado ledger result carries is refused at the governed boundary.

``CasillaProvenance`` declares its category check as a governed fact. The Renta
and impatriado ledger aggregates validate their result with
``validate_governed_model`` under the operation they hold, which reaches the
nested provenance rows; a category the pinned authority does not declare is
refused there rather than carried into the filing source mesh.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.casilla_id import validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.categories.spending_category import SpendingCategory
from ....domain.categories.spending_category_catalogue import spending_category_tokens
from ..models import CasillaAggregation, CasillaProvenance

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PERIOD = Period.from_year_and_code(filing_year_envelope().horizon, "0A")
_CASILLA = validated_casilla_id("impatriado.base-liquidable-general")


def _aggregation_with(category: SpendingCategory) -> CasillaAggregation:
    return CasillaAggregation(
        modelo="100",
        period=_PERIOD,
        casilla_values={_CASILLA: Decimal("10.00")},
        provenance=(
            CasillaProvenance(
                casilla_id=_CASILLA,
                category_id=category,
                transaction_ids=("t-1",),
                subtotal=Decimal("10.00"),
            ),
        ),
    )


def test_an_undeclared_spending_category_in_the_provenance_is_refused(operation: PinnedAuthorityOperation) -> None:
    """A provenance row naming a category the pinned authority lacks does not pass the boundary."""
    undeclared = SpendingCategory.from_registry("not_a_declared_spending_category")

    with pytest.raises(RegistryValidationError, match="not_a_declared_spending_category"):
        validate_governed_model(_aggregation_with(undeclared), authority=operation)


def test_a_declared_spending_category_in_the_provenance_passes(operation: PinnedAuthorityOperation) -> None:
    """A category the pinned authority declares passes the same boundary unchanged."""
    declared = spending_category_tokens(authority=operation)[0]
    aggregation = _aggregation_with(declared)

    assert validate_governed_model(aggregation, authority=operation) == aggregation
