"""The boxes the last calculation could not produce are counted among those that need the filer, never beside them.

Every form is a Modelo 210 built by the real builder over the published
registry, in the support envelope's horizon year, with a calculation that
left its computed boxes empty.
"""

from __future__ import annotations

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.calculation_revision import CalculationRevisionState
from ..work_form_counts import count_work_form_fields
from ..work_form_field_vocabulary import ModeloFormOrigin
from ..work_form_models import ModeloWorkForm
from .work_form_fixture import built_form

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _calculated_form(
    operation: PinnedAuthorityOperation, *, lifecycle: CalculationRevisionState | None
) -> ModeloWorkForm:
    year = filing_year_envelope().horizon
    return built_form(operation, "210", year, "0A", entered=frozenset(), calculated=True, lifecycle=lifecycle)


def test_boxes_that_could_not_be_calculated_count_only_among_those_that_need_the_filer(
    operation: PinnedAuthorityOperation,
) -> None:
    open_form = _calculated_form(operation, lifecycle=None)
    recorded = _calculated_form(operation, lifecycle=CalculationRevisionState.PRESENTADO)
    failed = [field for field in open_form.fields() if field.origin is ModeloFormOrigin.CALCULATION_FAILED]
    assert failed, "the fixture must hold a box the calculation could not work out"

    counts = count_work_form_fields(open_form.fields(), filed=False)
    recorded_counts = count_work_form_fields(recorded.fields(), filed=True)

    assert counts.could_not_calculate == len(failed)
    assert counts.could_not_calculate <= counts.needs_you
    assert any(field.origin is ModeloFormOrigin.CALCULATION_FAILED for field in recorded.fields())
    assert recorded_counts.could_not_calculate == 0
    assert recorded_counts.needs_you == 0
