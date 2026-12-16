"""The aggregate operation, not its client, decides which modelos carry a withholding window."""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from ....core.aggregation import BindingSourceKind
from ....core.hashing import content_hash_hex
from ....core.period import Period
from ....domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ...aggregation.service import PerModeloAggregationContributor
from ...aggregation.withholding_modelo_routing import periodic_withholding_modelos
from ...operations.public_period import PublicPeriod
from ..aggregate_projection import ModeloAggregateProjection, ModeloAggregateWindow, ModeloAggregateWindowBaseline

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("36363636-3636-4363-8363-363636363636")


def _period(code: str) -> PublicPeriod:
    support = published_supported_filing_years()
    assert support is not None
    return PublicPeriod.from_period(Period.from_year_and_code(support.horizon, code))


def _window() -> ModeloAggregateWindow:
    return ModeloAggregateWindow(
        baseline=ModeloAggregateWindowBaseline(
            scope_token=content_hash_hex({"scope": "aggregate projection window test"}),
            generation_id="a" * 64,
        ),
        generation=1,
    )


def _aggregated(modelo: str, period: PublicPeriod, window: ModeloAggregateWindow | None) -> ModeloAggregateProjection:
    return ModeloAggregateProjection(
        outcome="aggregated",
        profile_id=_PROFILE,
        modelo=modelo,
        period=period,
        provider=PerModeloAggregationContributor.RETENCIONES,
        observation_count=1,
        source_kinds=(BindingSourceKind.PAYABLE_INVOICE,),
        result_row_count=1,
        clave_breakdown=(),
        absent_source_families=(),
        withholding_window=window,
    )


def test_a_periodic_withholding_aggregate_needs_its_window_and_holds_one() -> None:
    operation = pinned_operation_for_tests()
    assert "111" in periodic_withholding_modelos(authority=operation)

    with_window = _aggregated("111", _period("1T"), _window())
    assert validate_governed_model(with_window, authority=operation) == with_window
    with pytest.raises((ValueError, ValidationError), match="exact window readback"):
        validate_governed_model(_aggregated("111", _period("1T"), None), authority=operation)


def test_only_a_periodic_withholding_aggregate_carries_a_window() -> None:
    operation = pinned_operation_for_tests()
    assert "190" not in periodic_withholding_modelos(authority=operation)

    without_window = _aggregated("190", _period("0A"), None)
    assert validate_governed_model(without_window, authority=operation) == without_window
    with pytest.raises((ValueError, ValidationError), match="only a periodic withholding aggregate"):
        validate_governed_model(_aggregated("190", _period("0A"), _window()), authority=operation)
