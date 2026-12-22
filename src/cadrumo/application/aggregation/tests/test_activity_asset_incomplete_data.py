"""A taxpayer with incomplete asset data gets findings, through the real Modelo 100 and 130 resolvers.

Figures are hand-worked from the 12,000.00 mobiliario element at a 10% linear coefficient.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.tests.published_authority import (
    leased_profile_create_context,
)
from cadrumo.domain.renta.actividad_asset.disposal import (
    ActivityAssetDisposal,
    ActivityAssetDisposalReason,
    PriorFreeDepreciationRegime,
)
from cadrumo.domain.renta.actividad_asset.lifecycle import (
    ActivityAssetRevision,
    OpeningAmortizationHistory,
    OpeningHistoryStatus,
)
from cadrumo.domain.user_profile.tests.imputation_criterion_facts import cash_criterion_facts
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ...actividad_asset.history import ActivityAssetHistory
from ...modelo.calculation_notes import GATE_REFUSED_REASONS
from ...modelo.work_profile import ModeloWorkProfile
from .. import activity_asset_disposal_projection
from ..source_mesh import CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    PRIOR_YEAR_ROW_NOTE,
    m130_box,
    prior_year_purchase,
    reasons,
    register_asset,
    register_claim,
    resolve_m100,
    resolve_m130,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_TRANSACTION = "c" * 64


def _blocks(resolution: CalculationSourceResolution) -> set[str]:
    return set(reasons(resolution)) & GATE_REFUSED_REASONS


def _opening_unknown(asset: ActivityAssetRevision) -> ActivityAssetRevision:
    return asset.model_copy(update={"opening_history": OpeningAmortizationHistory(status=OpeningHistoryStatus.MISSING)})


def _disposed_with_unknown_opening(
    reason: ActivityAssetDisposalReason,
    *,
    regime: PriorFreeDepreciationRegime | None = None,
) -> ActivityAssetHistory:
    asset = _opening_unknown(register_asset("furniture", transaction_id=_TRANSACTION))
    proceeds = Decimal("0.00") if reason is ActivityAssetDisposalReason.WITHDRAWAL else Decimal("5000.00")
    baja = ActivityAssetDisposal(
        disposal_date=date(2025, 6, 30),
        reason=reason,
        proceeds=proceeds,
        transmission_costs=Decimal("0.00"),
        prior_free_depreciation_regime=regime,
    )
    return ActivityAssetHistory(revisions=(asset, asset.with_disposal(baja)))


def _profile(operation, *facts: UserProfileFact) -> ModeloWorkProfile:
    return ModeloWorkProfile(
        record=create_user_profile_record(
            setup_state=ProfileSetupState.COMPLETE,
            profile_id=BUCKET_ID,
            facts=(UserProfileFact(path="identity.tax_id", value="X0001500M"), *facts, *cash_criterion_facts(2025)),
            context=leased_profile_create_context(),
        ),
        profile_decode_context=operation.profile_decode_context(),
    )


@pytest.mark.parametrize("period", ["1T", "2T", "4T"])
def test_a_withdrawal_with_an_unknown_opening_stops_nothing(period: str, operation: PinnedAuthorityOperation) -> None:
    history = _disposed_with_unknown_opening(ActivityAssetDisposalReason.WITHDRAWAL)

    assert _blocks(resolve_m100(history, operation=operation)) == set()
    assert "activity_asset_disposal_finding" not in reasons(resolve_m100(history, operation=operation))
    assert _blocks(resolve_m130(history, period, operation=operation)) == set()


def test_a_sale_with_an_unknown_opening_is_an_unresolved_finding_in_the_annual_return(
    operation: PinnedAuthorityOperation,
) -> None:
    resolution = resolve_m100(_disposed_with_unknown_opening(ActivityAssetDisposalReason.SALE), operation=operation)

    assert _blocks(resolution) == set()
    (finding,) = (item for item in resolution.diagnostics if item.reason == "activity_asset_disposal_finding")
    assert "could not be worked out" in finding.message


def test_a_sale_with_an_unknown_opening_says_nothing_to_the_instalment(operation: PinnedAuthorityOperation) -> None:
    assert (
        _blocks(
            resolve_m130(_disposed_with_unknown_opening(ActivityAssetDisposalReason.SALE), "2T", operation=operation)
        )
        == set()
    )


def test_a_possible_excess_with_an_unknown_opening_is_a_finding_in_the_instalment(
    operation: PinnedAuthorityOperation,
) -> None:
    history = _disposed_with_unknown_opening(
        ActivityAssetDisposalReason.SALE,
        regime=PriorFreeDepreciationRegime.TRLIS_DT_37,
    )

    resolution = resolve_m130(history, "2T", operation=operation)

    assert _blocks(resolution) == set()
    assert any(
        item.reason == "activity_asset_disposal_finding" and "excess" in item.message for item in resolution.diagnostics
    )


def test_a_possible_excess_with_an_unknown_opening_is_a_finding_in_the_annual_return(
    operation: PinnedAuthorityOperation,
) -> None:
    history = _disposed_with_unknown_opening(
        ActivityAssetDisposalReason.SALE,
        regime=PriorFreeDepreciationRegime.TRLIS_DT_37,
    )

    resolution = resolve_m100(history, operation=operation)

    assert _blocks(resolution) == set()
    (finding,) = (item for item in resolution.diagnostics if item.reason == "activity_asset_disposal_finding")
    assert "activity income may be understated" in finding.message


def test_a_registry_failure_behind_a_baja_is_an_unresolved_finding(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    def failing_bounds(_operation):
        def read(_revision, _tax_year):
            raise RegistryValidationError("the parameter row is unreadable")

        return read

    monkeypatch.setattr(activity_asset_disposal_projection, "pinned_disposal_bounds", failing_bounds)
    asset = register_asset("furniture", transaction_id=_TRANSACTION)
    baja = ActivityAssetDisposal(
        disposal_date=date(2025, 6, 30),
        reason=ActivityAssetDisposalReason.SALE,
        proceeds=Decimal("5000.00"),
        transmission_costs=Decimal("0.00"),
    )

    resolution = resolve_m100(ActivityAssetHistory(revisions=(asset, asset.with_disposal(baja))), operation=operation)

    assert _blocks(resolution) == set()
    assert "activity_asset_disposal_finding" in reasons(resolution)


def _moved_to_navarra_in_2026(operation) -> ModeloWorkProfile:
    return _profile(
        operation,
        UserProfileFact(path="tax_residence.ccaa", value="madrid", valid_to=date(2025, 12, 31)),
        UserProfileFact(path="tax_residence.ccaa", value="navarra", valid_from=date(2026, 1, 1)),
    )


def test_a_move_to_foral_territory_in_2026_leaves_the_2025_returns_alone(operation) -> None:
    asset = register_asset("furniture", transaction_id=_TRANSACTION)
    claim = register_claim(asset, amount=Decimal("1200.00"))
    history = ActivityAssetHistory(revisions=(asset,), claims=(claim,))
    profile = _moved_to_navarra_in_2026(operation)

    annual = resolve_m100(history, profile=profile, operation=operation)
    fourth_quarter = resolve_m130(history, "4T", profile=profile, operation=operation)

    assert Decimal("1200.00") in annual.binding_values.values()
    assert _blocks(annual) == set()
    assert m130_box(fourth_quarter) == Decimal("1200.00")
    assert _blocks(fourth_quarter) == set()


def test_the_foral_refusal_holds_for_the_period_truly_in_foral_territory(operation) -> None:
    row = prior_year_purchase()
    history = ActivityAssetHistory(revisions=(register_asset("furniture", transaction_id=row.transaction_id),))

    profile = _profile(
        operation,
        UserProfileFact(path="tax_residence.ccaa", value="madrid", valid_to=date(2025, 6, 30)),
        UserProfileFact(path="tax_residence.ccaa", value="navarra", valid_from=date(2025, 7, 1)),
    )

    # The annual return reads only its year's rows; the quarter reports the prior-year purchase from the dated index.
    refusal = "activity_asset_foral_territory"
    assert reasons(resolve_m100(history, rows=(row,), profile=profile, operation=operation)) == [refusal]
    assert reasons(resolve_m130(history, "3T", rows=(row,), profile=profile, operation=operation)) == [
        PRIOR_YEAR_ROW_NOTE,
        refusal,
    ]
    # 12,000 x 10% x 90 / 365 = 295.89, in the quarter still in common territory.
    assert m130_box(resolve_m130(history, "1T", rows=(row,), profile=profile, operation=operation)) == Decimal("295.89")


def test_a_residence_recorded_only_for_later_periods_is_a_finding_and_the_register_still_counts(operation) -> None:
    asset = register_asset("furniture", transaction_id=_TRANSACTION)
    profile = _profile(
        operation, UserProfileFact(path="tax_residence.ccaa", value="navarra", valid_from=date(2026, 1, 1))
    )

    resolution = resolve_m130(ActivityAssetHistory(revisions=(asset,)), "4T", profile=profile, operation=operation)

    assert _blocks(resolution) == set()
    assert "activity_asset_residence_period_unknown" in reasons(resolution)
    assert m130_box(resolution) == Decimal("1200.00")
