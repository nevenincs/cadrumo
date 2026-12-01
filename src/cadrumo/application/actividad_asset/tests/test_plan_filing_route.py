"""Each plan year says which of its charges Modelo 130 and Modelo 100 take: the planned one or the recorded one."""

from __future__ import annotations

from datetime import date

import pytest

from cadrumo.application.actividad_asset.operations import ActivityAssetOperations
from cadrumo.application.actividad_asset.served_words import worded_plan_row
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.domain.renta.actividad_asset.election import DirectEstimationRegime

from .ledger_support import MemoryLedger
from .register_support import MemoryRepository, memory_register_authority
from .test_baja_correction import low_value_forecast, low_value_revision
from .test_register import ACQUISITION, NAME, register_operations, register_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_ASSET = "laptop-1"


def test_a_scheduled_method_reaches_modelo_130_as_planned_and_modelo_100_only_once_recorded() -> None:
    operations, _ = register_operations()
    operations.create(register_revision(), NAME)

    rows = operations.plan(_ASSET)

    assert {row.filing_route_key for row in rows} == {"ledger.actividad_asset.filing_route.planned"}


def test_a_free_method_reaches_either_return_only_once_recorded() -> None:
    operations = ActivityAssetOperations(
        repository=MemoryRepository(),
        ledger=MemoryLedger(ACQUISITION),
        forecast_operation=low_value_forecast,
        taxpayer_modality=lambda: DirectEstimationRegime.SIMPLIFIED,
        register_authority=memory_register_authority(today=date(low_value_revision().in_service_date.year + 1, 12, 31)),
    )
    operations.create(low_value_revision(), NAME)

    assert operations.plan(_ASSET)[0].filing_route_key == "ledger.actividad_asset.filing_route.recorded"


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_the_route_is_said_whole_in_every_language(language: OutputLanguage) -> None:
    operations, _ = register_operations()
    operations.create(register_revision(), NAME)

    row = worded_plan_row(operations.plan(_ASSET)[0], language)

    assert row.filing_route_words is not None
    assert "130" in row.filing_route_words
    assert "{" not in row.filing_route_words
    assert row.words_language is language
