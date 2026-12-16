"""The previous ejercicio's income the filer states on one Modelo 130 quarter serves every quarter of the ejercicio.

Casilla 13 of every Modelo 130 quarter reads the net activity income of the
previous ejercicio's Modelo 100 (AEAT Modelo 130 instructions, casilla 13:
"casillas 0224, 1479, 1553 y/o 1577"). Where the application holds no such
return the filer states the figure. The statement is about that one return, so
a quarter that does not state it itself takes the figure stated on another
quarter of the same ejercicio, records it as its own statement, and can still
state a different one.

Real behaviour throughout: an isolated encrypted profile, the bundled authority,
the production edit and calculate executors, for every year of the published
support envelope that files the 130.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....application.calculations.tests.local_filing_records import presented_locally
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.work_lifecycle import create_work_unit
from ....core.errors.hierarchy import CadrumoError
from ....core.period import Period
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.modelos.calculation_revision import CalculationRevision
from ....domain.modelos.filing_repository import upsert_filing_record
from ...adapter_composition import profile_adapter_composition
from ...adapter_composition_work_ports import build_work_lifecycle_ports
from ..modelo_operator_work_storage import SEEDED_AT, SeededOperatorWork, seeded_operator_work

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PRIOR_INCOME = "irpf.previous_year_economic_activity_net_income"
_FIRST_STATED = Decimal("15000")
_SECOND_STATED = Decimal("9000")
_FIRST_QUARTER = "1T"
_SECOND_QUARTER = "2T"
_ANNUAL = "0A"
#: The second quarter's earlier-quarter carries (boxes 05 and 15), which read a first quarter not held here.
_EARLIER_QUARTERS_NOTHING = {
    "modelo-130-pagos-fraccionados-anteriores": Decimal("0"),
    "modelo-130-resultados-negativos-anteriores": Decimal("0"),
}


def _years() -> tuple[int, ...]:
    support = published_supported_filing_years()
    assert support is not None
    return tuple(support.years)


def _state(work: SeededOperatorWork, stated: dict[str, Decimal]) -> None:
    applied = work.apply(
        binding=tuple(
            ModeloBindingEditIntentV1(
                address=ModeloEditBindingAddressV1(binding_id=binding_id),
                kind=ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,
                value=str(value),
            )
            for binding_id, value in stated.items()
        )
    )
    assert applied.refusal is None, applied.refusal


def _stated(revision: CalculationRevision) -> tuple[Decimal, tuple[tuple[str, int, str], ...]] | None:
    layer = revision.operator_layer
    if layer is None or _PRIOR_INCOME not in layer.value_attestations:
        return None
    sources = tuple(
        (source.source_modelo, source.source_filing_year, source.source_period)
        for source in layer.value_attestations[_PRIOR_INCOME].sources
    )
    return Decimal(layer.binding_overrides[_PRIOR_INCOME]), sources


@pytest.mark.parametrize("year", _years())
def test_one_statement_of_the_previous_income_serves_every_quarter_and_stays_editable(
    tmp_path: Path, year: int, *, operation: PinnedAuthorityOperation
) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=year, period_code=_SECOND_QUARTER) as second,
    ):
        # The application holds no earlier return at all, so the second quarter states its earlier-quarter
        # carries too, and the previous ejercicio's income.
        _state(second, {**_EARLIER_QUARTERS_NOTHING, _PRIOR_INCOME: _FIRST_STATED})
        previous_return = (("100", year - 1, _ANNUAL),)
        assert _stated(second.require_head()) == (_FIRST_STATED, previous_return)

        first = second.sibling(_FIRST_QUARTER)
        assert _stated(first.recalculate()) == (_FIRST_STATED, previous_return)

        # Each quarter stays editable on its own: a figure stated on the first quarter replaces only its own,
        # and a later calculation of it keeps that figure.
        _state(first, {_PRIOR_INCOME: _SECOND_STATED})
        assert _stated(first.require_head()) == (_SECOND_STATED, previous_return)
        assert _stated(first.recalculate()) == (_SECOND_STATED, previous_return)
        assert _stated(second.require_head()) == (_FIRST_STATED, previous_return)


def test_a_quarter_whose_earlier_return_is_held_takes_no_statement_from_another_quarter(tmp_path: Path) -> None:
    year = _years()[-1]
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=year, period_code=_SECOND_QUARTER) as second,
    ):
        _state(second, {**_EARLIER_QUARTERS_NOTHING, _PRIOR_INCOME: _FIRST_STATED})
        # The previous ejercicio's Modelo 100 is now held, so it decides the carry: no statement is taken over it.
        _hold_previous_renta(second, year - 1)
        first = second.sibling(_FIRST_QUARTER)
        try:
            head = first.recalculate()
        except CadrumoError:
            head = None
        assert head is None or _stated(head) is None


def _hold_previous_renta(work: SeededOperatorWork, filing_year: int) -> None:
    """Create the previous ejercicio's Modelo 100 in the same profile and register it as presented here.

    Only a presented return is held: a declaration merely worked here does not decide the carry.
    """
    period = Period.from_year_and_code(filing_year, _ANNUAL)
    unit = create_work_unit(
        bucket_id=work.work_unit.bucket_id,
        modelo="100",
        filing_year=filing_year,
        period=period,
        revision_id=str(work.operation.revision_for_context("100", filing_year=filing_year, period=_ANNUAL).id),
        ports=build_work_lifecycle_ports(bucket_id=work.work_unit.bucket_id),
        clock=SEEDED_AT,
        operation=work.operation,
    )
    filings = work.ports.filing_repository
    catalogue = filings.load(operation=published_authority_operation())
    for record in presented_locally(unit).records.values():
        catalogue = upsert_filing_record(catalogue, record)
    filings.save(catalogue, operation=published_authority_operation())
