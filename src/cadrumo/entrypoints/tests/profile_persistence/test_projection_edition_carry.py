"""The registered Modelo 100 projection answers every filing year and says which edition it rests on.

The registry declares the way quarterly Modelo 130 figures reach the annual
return once, for one edition of that return. Each case stores its own year's
first quarter and runs the executor the production registry composes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.schema_references import TemporalProjectionDirection

from .projection_m130_seeding_support import PROJECTION_YEAR, run_registered_projection

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


@pytest.mark.parametrize(
    ("offset", "mapping_direction", "annual_direction"),
    (
        (-2, TemporalProjectionDirection.BACKWARD, TemporalProjectionDirection.AUTHORED),
        (-1, TemporalProjectionDirection.BACKWARD, TemporalProjectionDirection.AUTHORED),
        (0, TemporalProjectionDirection.AUTHORED, TemporalProjectionDirection.AUTHORED),
        (1, TemporalProjectionDirection.FORWARD, TemporalProjectionDirection.FORWARD),
    ),
)
def test_a_year_is_projected_from_the_mapped_edition_and_states_the_carry(
    offset: int,
    mapping_direction: TemporalProjectionDirection,
    annual_direction: TemporalProjectionDirection,
    tmp_path: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    year = PROJECTION_YEAR + offset
    result = run_registered_projection(tmp_path, year=year)

    assert result.year == year
    assert result.mapping_edition.direction is mapping_direction
    assert result.mapping_edition.authored_filing_year == PROJECTION_YEAR
    assert result.annual_edition.direction is annual_direction
    assert result.annual_edition.revision_id == str(
        operation.revision_for_context("100", filing_year=year, period="0A").id
    )
    # One 1T quarter of 6000.00 net income and 1200.00 paid makes a 24000.00 year. By hand, with the
    # 5550.00 state and 5956.65 Madrid personal allowances: 2682.75 - 527.25 state, 2378.94 - 506.32 Madrid.
    assert result.m100_projection.base_liquidable_general == "24000.00"
    assert result.m100_projection.cuota_integra_estatal == "2155.50"
    assert result.m100_projection.cuota_integra_autonomica == "1872.62"
    assert result.m100_projection.cuota_resultante == "4028.12"
    assert result.m100_projection.pagos_fraccionados == "1200.00"
