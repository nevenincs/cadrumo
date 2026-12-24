"""Reading a filed document selects its own year's design; every other use does not.

The registry can author an edition below the years it supports so that a return
filed then is read as it was written. That edition is no authority for a
calculation of the year, which is still carried from the oldest supported one.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from .....core.authority_grade import RegistryAuthorityGrade
from ..authority import PinnedAuthorityOperation, bundled_indexed_authority
from ..errors import RegistryValidationError
from ..revision_selection_use import RevisionSelectionUse
from ..schema_references import TemporalProjectionDirection
from ..temporal import select_revision_metadata
from .authored_editions import authored_revisions, filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_ENVELOPE = filing_year_envelope()
_BELOW = _ENVELOPE.floor - 1
_READ_BELOW_THE_FLOOR = (("303", "1T"), ("303", "2T"), ("303", "3T"), ("303", "4T"), ("303", "07"), ("390", "0A"))


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


@pytest.mark.parametrize(("modelo", "period"), _READ_BELOW_THE_FLOOR)
def test_a_document_below_the_floor_is_read_with_the_edition_of_its_own_period(
    operation: PinnedAuthorityOperation, modelo: str, period: str
) -> None:
    snapshot = operation.filed_document_snapshot(modelo, filing_year=_BELOW, period=period)

    assert snapshot.authored_filing_year == _BELOW
    assert snapshot.revision_projection_direction is TemporalProjectionDirection.AUTHORED
    selector = snapshot.revision.period_selector
    assert _BELOW in selector.years and period in selector.periods
    assert snapshot.revision.export_layouts


def test_a_change_of_design_within_the_year_is_followed_by_the_period(operation: PinnedAuthorityOperation) -> None:
    editions = {
        period: operation.filed_document_snapshot("303", filing_year=_BELOW, period=period).revision.id
        for period in ("1T", "2T", "3T", "4T")
    }

    assert editions["1T"] == editions["2T"]
    assert editions["3T"] == editions["4T"]
    assert editions["2T"] != editions["3T"]


@pytest.mark.parametrize(("modelo", "period"), _READ_BELOW_THE_FLOOR)
def test_a_calculation_of_that_year_is_still_carried_from_the_oldest_supported_edition(
    operation: PinnedAuthorityOperation, modelo: str, period: str
) -> None:
    supported = operation.revision_for_context(modelo, filing_year=_ENVELOPE.floor, period=period)
    calculated = operation.snapshot(modelo, filing_year=_BELOW, period=period, grade=RegistryAuthorityGrade.CALCULATION)

    assert calculated.revision.id == supported.id
    assert calculated.authored_filing_year == _ENVELOPE.floor
    assert calculated.revision_projection_direction is TemporalProjectionDirection.BACKWARD
    assert calculated.effective_authority_grade is RegistryAuthorityGrade.CALCULATION
    assert operation.reading_snapshot(modelo, filing_year=_BELOW, period=period).revision.id == supported.id
    with pytest.raises(RegistryValidationError) as refused:
        operation.snapshot(modelo, filing_year=_BELOW, period=period, grade=RegistryAuthorityGrade.FILING)
    assert refused.value.translated_message == "errors.snapshot.filing_year_projected"


@pytest.mark.parametrize("use", list(RevisionSelectionUse))
def test_the_two_uses_agree_on_every_supported_year(
    operation: PinnedAuthorityOperation, use: RevisionSelectionUse
) -> None:
    for modelo, period in (("303", "4T"), ("390", "0A")):
        for year in _ENVELOPE.years:
            chosen = select_revision_metadata(
                operation.modelo_directory(modelo), filing_year=year, period=period, use=use
            )
            assert chosen.id == operation.revision_for_context(modelo, filing_year=year, period=period).id


def test_a_document_of_a_year_with_no_design_of_its_own_is_read_as_before(
    operation: PinnedAuthorityOperation,
) -> None:
    for modelo, period in (("303", "4T"), ("390", "0A")):
        authored = {year for revision in authored_revisions(modelo) for year in revision.period_selector.years}
        for year in (min(authored) - 1, _ENVELOPE.horizon + 1):
            read_with = operation.filed_document_snapshot(modelo, filing_year=year, period=period)
            assert read_with is operation.reading_snapshot(modelo, filing_year=year, period=period)


def test_an_edition_selected_for_an_operation_is_stored_as_it_was_before_the_selection_was_named(
    operation: PinnedAuthorityOperation,
) -> None:
    calculated = operation.reading_snapshot("303", filing_year=_BELOW, period="4T").snapshot_ref
    filed = operation.filed_document_ref("303", filing_year=_BELOW, period="4T")

    assert calculated.model_dump_json() == (
        f'{{"modelo":"303","revision_id":"{calculated.revision_id}","modelo_year":{_BELOW},"period":"4T"}}'
    )
    assert type(calculated).model_validate_json(calculated.model_dump_json()) == calculated
    assert filed.model_dump()["selected_for"] is RevisionSelectionUse.FILED_DOCUMENT
    assert type(filed).model_validate_json(filed.model_dump_json()) == filed
    for year in _ENVELOPE.years:
        assert operation.filed_document_ref("303", filing_year=year, period="4T") == (
            operation.reading_snapshot("303", filing_year=year, period="4T").snapshot_ref
        )
