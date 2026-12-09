"""The Modelo 130 periods a year serves are listed in calendar order, whatever order its editions sort in."""

from __future__ import annotations

import pytest

from cadrumo.application.actividad_asset.operations import served_periods
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.form_codes import form_for_role
from cadrumo.domain.calculations.registry.temporal import select_revision_metadata

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_a_year_served_by_two_editions_lists_its_periods_in_calendar_order_in_either_edition_order() -> None:
    with bundled_indexed_authority().operation() as operation:
        directory = operation.modelo_directory(form_for_role("renta.direct_instalment", authority=operation))
        support = operation.supported_filing_years()
        shared_years = [
            year
            for year in range(support.floor, support.horizon + 1)
            if len(
                {
                    select_revision_metadata(directory, filing_year=year, period=token).id
                    for token in served_periods(directory, year)
                }
            )
            > 1
        ]
        assert shared_years, "the registry serves no year from more than one Modelo 130 edition"
        reversed_directory = directory.model_copy(update={"revisions": tuple(reversed(directory.revisions))})

        for year in shared_years:
            authored = served_periods(directory, year)
            assert len(authored) > 1
            assert served_periods(reversed_directory, year) == authored
            starts = [Period.from_year_and_code(year, token).start_date for token in authored]
            assert starts == sorted(starts)
