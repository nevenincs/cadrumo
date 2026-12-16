"""The multi-year scenario oracle agrees with hand arithmetic on its own facts.

Expected values are worked by hand from the scenario's published bases and the
21 % general rate, never read back from the functions under test, so a change to
the scenario that moves a total has to move these numbers deliberately.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ..scenario import (
    IVA_INVESTMENT_GOOD_FLOOR,
    QUARTERS,
    WithholdingDuty,
    build_year,
    m303_compensation_pending_after,
    m303_quarter,
    m303_results_with_compensation,
    scenario_assets,
    scenario_years,
    withholding_practised,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_first_quarter_of_the_first_year_input_iva_is_current_because_the_laptop_is_below_the_investment_floor(
    operation: PinnedAuthorityOperation,
) -> None:
    # Issued base 3000 x 21 % = 630.00. Received: material 150 + software 60 +
    # adviser 300 + rent 900 = 1410 x 21 % = 296.10, laptop 1500 x 21 % = 315.00,
    # exempt insurance 0.00.
    quarter = m303_quarter(scenario_years(authority=operation)[0], "1T", authority=operation)

    assert quarter.devengado == Decimal("630.00")
    assert quarter.deducible_current == Decimal("611.10")
    assert quarter.deducible_investment == Decimal("0")


def test_furniture_above_the_floor_is_the_only_investment_input_and_opens_a_compensation_chain(
    operation: PinnedAuthorityOperation,
) -> None:
    # Second year 2T: issued 1000 x 21 % = 210.00; current 296.10 + training 2000 x 21 % = 420.00;
    # furniture 3600 x 21 % = 756.00 investment. 1T 315.00 - 296.10 = 18.90;
    # 2T 210.00 - 1472.10 = -1262.10 carried; 3T 924.00 - 296.10 - 1262.10 = -634.20
    # carried; 4T 945.00 - 296.10 - 634.20 = 14.70.
    years = scenario_years(authority=operation)
    second = m303_quarter(years[1], "2T", authority=operation)

    assert second.deducible_current == Decimal("716.10")
    assert second.deducible_investment == Decimal("756.00")
    assert m303_results_with_compensation(years[1], authority=operation) == (
        Decimal("18.90"),
        Decimal("0"),
        Decimal("0"),
        Decimal("14.70"),
    )


def test_a_negative_quarter_leaves_its_excess_for_later_periods_until_absorbed(
    operation: PinnedAuthorityOperation,
) -> None:
    # Second year: 2T 210.00 - 1472.10 = -1262.10 left; 3T 924.00 - 296.10 - 1262.10 = -634.20
    # left; 4T 945.00 - 296.10 - 634.20 = 14.70 a ingresar, so nothing is left.
    years = scenario_years(authority=operation)
    assert m303_compensation_pending_after(years[1], "1T", authority=operation) == Decimal("0")
    assert m303_compensation_pending_after(years[1], "2T", authority=operation) == Decimal("1262.10")
    assert m303_compensation_pending_after(years[1], "3T", authority=operation) == Decimal("634.20")
    assert m303_compensation_pending_after(years[1], "4T", authority=operation) == Decimal("0")


def test_a_fourth_quarter_a_ingresar_leaves_a_proven_zero_for_the_next_year(
    operation: PinnedAuthorityOperation,
) -> None:
    # Third year 4T: issued 5600 x 21 % = 1176.00; received material 150 + software 60 +
    # adviser 300 + rent 900 = 1410 x 21 % = 296.10; 1176.00 - 296.10 = 879.90 a ingresar.
    years = scenario_years(authority=operation)
    quarter = m303_quarter(years[2], "4T", authority=operation)

    assert quarter.devengado == Decimal("1176.00")
    assert quarter.deducible == Decimal("296.10")
    assert quarter.quarter_result == Decimal("879.90")
    assert m303_compensation_pending_after(years[2], "4T", authority=operation) == Decimal("0")


def test_every_scenario_year_closes_its_fourth_quarter_without_a_cross_year_carry(
    operation: PinnedAuthorityOperation,
) -> None:
    for year in scenario_years(authority=operation):
        assert len(m303_results_with_compensation(year, authority=operation)) == len(QUARTERS)


def test_only_tangible_assets_above_the_floor_are_iva_investment_goods(operation: PinnedAuthorityOperation) -> None:
    years = scenario_years(authority=operation)
    assets = scenario_assets(authority=operation)
    investment = {asset.asset_id for asset in assets if asset.is_iva_investment_good}

    assert investment == {f"furniture-{years[1]}"}
    assert all(
        asset.basis > IVA_INVESTMENT_GOOD_FLOOR and asset.kind == "material"
        for asset in assets
        if asset.asset_id in investment
    )


def test_quarterly_professional_withholding_is_fifteen_percent_of_one_adviser(
    operation: PinnedAuthorityOperation,
) -> None:
    base, withholding, recipients = withholding_practised(
        scenario_years(authority=operation)[3], "3T", WithholdingDuty.PROFESSIONAL, authority=operation
    )

    assert (base, withholding, recipients) == (Decimal("300.00"), Decimal("45.00"), 1)


def test_rent_withholding_is_nineteen_percent_every_quarter(operation: PinnedAuthorityOperation) -> None:
    year = scenario_years(authority=operation)[2]
    for period in QUARTERS:
        base, withholding, recipients = withholding_practised(
            year, period, WithholdingDuty.URBAN_RENT, authority=operation
        )
        assert (base, withholding, recipients) == (Decimal("900.00"), Decimal("171.00"), 1)


def test_the_exempt_insurance_premium_carries_no_iva(operation: PinnedAuthorityOperation) -> None:
    first_year = scenario_years(authority=operation)[0]
    insurance = next(
        item for item in build_year(first_year, authority=operation).received if item.key == f"insurance-{first_year}"
    )

    assert insurance.iva == Decimal("0")
    assert insurance.base == Decimal("480.00")
