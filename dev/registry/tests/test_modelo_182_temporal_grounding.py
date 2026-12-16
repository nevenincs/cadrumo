"""Temporal and deadline ownership proofs for Modelo 182."""

from __future__ import annotations

from datetime import date

import pytest

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.domain.calculations.registry.errors import (
    RegistryValidationError,
)
from cadrumo.domain.calculations.registry.schema_references import TemporalProjectionDirection
from cadrumo.domain.calculations.registry.temporal import revision_temporal_resolution
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from ..compiler.authority import compiled_bundled_authority
from .authored_edition_support import source_first_exercise, source_with_sha256
from .gate_support import assert_deadline_window_for_filing_year, assert_edition_opens_at_filing_year

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

# The one edition the Orden HAC/1430/2025 design evidences, found by the design's
# pinned bytes; its applicability names the edition's first exercise.
_EVIDENCED_EDITION = source_first_exercise(
    source_with_sha256("90eac5615609f6bec7bf5c9fa9386253e80bd0e26997747fbb1160c3da180831")
)

#: Wide enough to cross the support floor in both directions, and to reach past
#: the last filing year any edition declares a window for.
_SCANNED_FILING_YEARS = range(filing_year_envelope().floor - 4, filing_year_envelope().horizon + 2)


def test_modelo_182_deadline_is_owned_only_by_the_evidenced_revision() -> None:
    authority = compiled_bundled_authority()
    modelo = authority.modelo("182")
    revision = modelo.revisions[str(_EVIDENCED_EDITION)]

    assert revision.valid_from == date(_EVIDENCED_EDITION, 1, 1)
    # Open-ended by its own grounding: Orden HAC/1430/2025 disposicion final
    # unica leaves the design in force until a later orden replaces it, so the
    # edition carries no valid_to and its selector no upper year.
    assert revision.valid_to is None
    assert_edition_opens_at_filing_year(revision, _EVIDENCED_EDITION)
    assert_deadline_window_for_filing_year(revision, _EVIDENCED_EDITION, f"modelo-182-{_EVIDENCED_EDITION}-0a")

    window = next(item for item in revision.deadline_windows if item.filing_year == _EVIDENCED_EDITION)
    assert (window.filing_year, window.period.registry_token) == (_EVIDENCED_EDITION, "0A")
    snapshot = authority.snapshot(
        "182", filing_year=_EVIDENCED_EDITION, period="0A", grade=revision.effective_authority_grade
    )
    assert snapshot.revision.id == str(_EVIDENCED_EDITION)
    assert tuple(item[2].id for item in authority.deadline_windows(_EVIDENCED_EDITION, modelos=("182",))) == (
        window.id,
    )


def test_modelo_182_refuses_a_filing_grade_snapshot_and_projects_no_unauthored_deadline() -> None:
    """Every year refuses a filing-grade snapshot, on grade and never on the year.

    Every authored edition stands at applicability grade, which cannot satisfy a
    filing-grade snapshot; a year below the support floor is answered by the
    same editions as a backward projection, at that grade.

    The deadline half is derived from what the editions actually declare rather
    than from a frozen year list: a window is returned for exactly the filing
    years an edition authors one for, and for no other year. That keeps the
    real claim -- no deadline is invented for an unauthored year -- while an
    open-ended edition is free to carry the next year's window.
    """
    authority = compiled_bundled_authority()
    support = authority.catalogues.require_supported_filing_years()
    authored_window_years = {
        window.filing_year
        for revision in authority.modelo("182").revisions.values()
        for window in revision.deadline_windows
    }

    for filing_year in _SCANNED_FILING_YEARS:
        with pytest.raises(RegistryValidationError):
            authority.snapshot("182", filing_year=filing_year, period="0A")
        if filing_year < support.floor:
            projected = authority.snapshot(
                "182", filing_year=filing_year, period="0A", grade=RegistryAuthorityGrade.APPLICABILITY
            )
            resolution = revision_temporal_resolution(
                projected.revision, filing_year=filing_year, period="0A", support=support
            )
            assert resolution.projection_direction is TemporalProjectionDirection.BACKWARD
        windows = authority.deadline_windows(filing_year, modelos=("182",))
        assert bool(windows) is (filing_year in authored_window_years), filing_year
