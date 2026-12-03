"""A box's help card opens the exact declaration a figure read from another return is kept in.

Box 13 of a Modelo 130 reads the previous year's net activity income from that
year's Modelo 100. Where the profile holds that declaration, the card names its
work unit, so "open that declaration" opens it rather than the list of
declarations; where the profile holds none, the card names none and the list
stays the way to find or create it.

Driven through the production workbench read over real encrypted storage, for
every supported filing year of the registry envelope whose previous year it
also admits.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ....application.modelo.casilla_help import ModeloCasillaHelpCardV1
from ....application.modelo.source_policy import SourceSurface
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.workbench_read import read_modelo_casilla_help
from ....core.casilla_id import validated_casilla_id
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...adapter_composition import profile_adapter_composition
from ...adapter_composition_work_ports import build_work_lifecycle_ports
from ...operation_composition_inputs import build_modelo_workbench_read_ports
from ..modelo_operator_work_storage import SEEDED_AT, SeededOperatorWork, seeded_operator_work

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PRIOR_NET_INCOME = "irpf.previous_year_economic_activity_net_income"


def _years() -> tuple[int, ...]:
    years = frozenset(filing_year_envelope().years)
    return tuple(sorted(year for year in years if year - 1 in years))


def _card(work: SeededOperatorWork) -> ModeloCasillaHelpCardV1:
    unit = work.work_unit
    return read_modelo_casilla_help(
        unit.work_unit_id,
        validated_casilla_id("13", surface="m130"),
        bucket_id=unit.bucket_id,
        registry_revision_id=unit.revision_id,
        calculation_revision_id=None,
        ports=build_modelo_workbench_read_ports(unit.bucket_id, work.operation),
        operation=work.operation,
        language=OutputLanguage.ES,
    )


def _last_years_return(work: SeededOperatorWork) -> str:
    year = work.work_unit.filing_year - 1
    period = Period.from_year_and_code(year, "0A")
    return create_work_unit(
        bucket_id=work.work_unit.bucket_id,
        modelo="100",
        filing_year=year,
        period=period,
        revision_id=str(work.operation.revision_for_context("100", filing_year=year, period=period.registry_token).id),
        ports=build_work_lifecycle_ports(bucket_id=work.work_unit.bucket_id),
        clock=SEEDED_AT,
        operation=work.operation,
    ).work_unit_id


@pytest.mark.parametrize("year", _years())
def test_the_card_opens_the_declaration_the_figure_is_read_from(tmp_path: Path, year: int) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=year, period_code="1T") as quarter,
    ):
        before = _card(quarter)
        source_id = _last_years_return(quarter)
        after = _card(quarter)

    (unheld,) = [figure for figure in before.outside_figures if figure.binding_id == _PRIOR_NET_INCOME]
    assert unheld.surface is SourceSurface.DECLARATIONS
    assert unheld.source_work_unit_id is None

    (held,) = [figure for figure in after.outside_figures if figure.binding_id == _PRIOR_NET_INCOME]
    assert held.surface is SourceSurface.DECLARATIONS
    assert held.source_work_unit_id == source_id
