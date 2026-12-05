"""A plan row serves whether the year applies and, for an opening-data reason, the field that settles it."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.application.actividad_asset.activity_asset_read_models import (
    OPENING_REMEDY_FIELD,
    OPENING_REMEDY_REASON_KEYS,
    TIMELINE_FIELD_PATHS,
    ActivityAssetClaimState,
    ActivityAssetRegisterState,
)
from cadrumo.application.actividad_asset.operations import ActivityAssetOperations
from cadrumo.application.actividad_asset.schedule_walk import PlanFigureAbsence
from cadrumo.core.i18n.render import lookup_translation
from cadrumo.domain.renta.actividad_asset.election import DirectEstimationRegime
from cadrumo.domain.renta.actividad_asset.errors import ActividadAssetValidationError
from cadrumo.domain.renta.actividad_asset.lifecycle import (
    ActivityAssetRevision,
    OpeningAmortizationHistory,
    OpeningHistoryStatus,
)

from .ledger_support import MemoryLedger
from .register_support import MemoryRepository, memory_register_authority
from .test_baja_correction import low_value_forecast, low_value_revision
from .test_register import ACQUISITION, FIRST_YEAR, NAME, register_operations, register_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_ASSET = "laptop-1"


def _free_register() -> ActivityAssetOperations:
    operations = ActivityAssetOperations(
        repository=MemoryRepository(),
        ledger=MemoryLedger(ACQUISITION),
        forecast_operation=low_value_forecast,
        taxpayer_modality=lambda: DirectEstimationRegime.SIMPLIFIED,
        register_authority=memory_register_authority(today=date(low_value_revision().in_service_date.year + 1, 12, 31)),
    )
    operations.create(low_value_revision(), NAME)
    return operations


def test_an_open_free_method_year_reads_as_applicable() -> None:
    row = _free_register().plan(_ASSET)[0]

    assert row.absence is PlanFigureAbsence.FREE_ELECTION
    assert row.claim_state is ActivityAssetClaimState.MISSING
    assert row.claimable_intervals
    assert row.applies is True


def test_a_free_method_year_after_an_effective_claim_spends_the_basis_does_not_apply() -> None:
    operations = _free_register()
    first_year = low_value_revision().in_service_date.year
    start = date(first_year, 1, 1)
    next_start = date(first_year + 1, 1, 1)
    charge = operations.forecast(
        asset_id=_ASSET, covered_from=start, covered_until=next_start, requested_free_amount=Decimal("250.00")
    )
    claim = operations.record_claim(charge, creating_operation="test.free").claim

    first, later = operations.plan(_ASSET)
    (listed,) = operations.list_elements()

    assert first.tax_year == first_year
    assert first.absence is PlanFigureAbsence.FREE_ELECTION
    assert first.claim_state is ActivityAssetClaimState.CLAIMED
    assert first.claims[0].claim_id == claim.claim_id
    assert later.tax_year == first_year + 1
    assert later.absence is PlanFigureAbsence.BASIS_EXHAUSTED
    assert later.claim_state is ActivityAssetClaimState.NOT_DUE
    assert later.claimable_intervals == ()
    assert later.applies is False
    assert listed.state is ActivityAssetRegisterState.FULLY_AMORTIZED
    assert listed.findings.missing == 0
    assert listed.default_claim_year is None
    with pytest.raises(ActividadAssetValidationError, match="free_amount_exceeds_remaining_basis"):
        operations.forecast(
            asset_id=_ASSET,
            covered_from=next_start,
            covered_until=date(first_year + 2, 1, 1),
            requested_free_amount=Decimal("0.01"),
        )

    replacement = operations.forecast(
        asset_id=_ASSET,
        covered_from=start,
        covered_until=next_start,
        requested_free_amount=Decimal("200.00"),
        supersedes_claim_id=claim.claim_id,
    )
    operations.record_claim(replacement, creating_operation="test.free.correct", supersedes_claim_id=claim.claim_id)

    first, later = operations.plan(_ASSET)
    (listed,) = operations.list_elements()

    assert first.claim_state is ActivityAssetClaimState.SUPERSEDED
    assert first.claims[0].effective is False
    assert later.absence is PlanFigureAbsence.FREE_ELECTION
    assert later.claim_state is ActivityAssetClaimState.MISSING
    (interval,) = later.claimable_intervals
    assert interval.covered_from == next_start
    assert interval.covered_through == date(first_year + 1, 12, 31)
    assert later.applies is True
    assert listed.pending is not None
    assert Decimal(listed.pending.decimal) == Decimal("50.00")
    assert listed.default_claim_year == later.tax_year


def test_a_year_after_the_basis_is_spent_does_not_apply() -> None:
    operations, _ = register_operations()
    operations.create(register_revision(), NAME)

    last = operations.plan(_ASSET)[-1]

    assert last.absence is PlanFigureAbsence.BASIS_EXHAUSTED
    assert not last.claimable_intervals
    assert last.applies is False
    assert all(row.applies for row in operations.plan(_ASSET)[:-1])


def test_an_unknown_opening_history_serves_the_field_that_settles_it() -> None:
    base = register_revision(in_service=date(FIRST_YEAR - 5, 1, 1))
    facts = {name: getattr(base, name) for name in type(base).model_fields}
    facts["opening_history"] = OpeningAmortizationHistory(status=OpeningHistoryStatus.MISSING)
    operations, _ = register_operations()
    operations.create(ActivityAssetRevision(**facts), NAME)

    row = operations.plan(_ASSET)[0]

    assert row.absence_reason_key in OPENING_REMEDY_REASON_KEYS
    assert row.absence_remedy_field_key == f"ledger.actividad_asset.field.{OPENING_REMEDY_FIELD}"
    assert row.claimable_refusal_remedy_field_key == row.absence_remedy_field_key


def test_a_reason_that_is_not_about_opening_data_serves_no_remedy_and_the_served_field_is_worded() -> None:
    row = _free_register().plan(_ASSET)[0]

    assert row.absence_remedy_field_key is None
    assert OPENING_REMEDY_FIELD in TIMELINE_FIELD_PATHS
    assert lookup_translation(f"ledger.actividad_asset.field.{OPENING_REMEDY_FIELD}", locale="en") is not None
    assert all(lookup_translation(key, locale="en") is not None for key in OPENING_REMEDY_REASON_KEYS)


def _unknown_opening_register() -> ActivityAssetOperations:
    base = register_revision(in_service=date(FIRST_YEAR - 5, 1, 1))
    facts = {name: getattr(base, name) for name in type(base).model_fields}
    facts["opening_history"] = OpeningAmortizationHistory(status=OpeningHistoryStatus.MISSING)
    operations, _ = register_operations()
    operations.create(ActivityAssetRevision(**facts), NAME)
    return operations


def test_a_list_row_with_an_unknown_opening_amount_serves_the_same_remedy_as_the_plan_row() -> None:
    operations = _unknown_opening_register()

    (listed,) = operations.list_elements()

    assert listed.pending is None
    assert listed.opening_remedy_field_key is not None
    assert listed.opening_remedy_field_key == operations.plan(_ASSET)[0].absence_remedy_field_key


def test_a_list_row_with_a_known_opening_amount_serves_no_opening_remedy() -> None:
    operations, _ = register_operations()
    operations.create(register_revision(), NAME)

    (listed,) = operations.list_elements()

    assert listed.pending is not None
    assert listed.opening_remedy_field_key is None
