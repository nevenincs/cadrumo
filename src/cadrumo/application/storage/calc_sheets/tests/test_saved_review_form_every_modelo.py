"""Every modelo whose saved calculation carries a form saves as a review workbook, in every supported year.

A saved calculation keeps the form layout it was calculated under, and the
review workbook draws that form from the saved values alone. A layout the
registry accepts must therefore render here too: a box whose rows a row-set
column lists beside the box itself is shown once, as the registry counts it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from .....core.authority_grade import RegistryAuthorityGrade
from .....core.external_constants import OutputLanguage
from .....core.period import Period, PeriodError
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.calculations.registry.errors import RegistrySnapshotError, RegistryValidationError
from .....domain.calculations.registry.schema import RegistrySnapshot
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.modelos.calculation_revision import CalculationRevisionState
from .....domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from ....export.review_form_data import ReviewSavedForm
from ....export.review_snapshot import (
    CalculationReviewSelection,
    ReviewCalculationLifecycle,
    ReviewSnapshot,
    ReviewSnapshotContent,
    seal_review_snapshot,
)
from ..records import TabName
from ..review_labels import ReviewWorkbookLabels
from ..review_workbook import build_review_workbook

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _snapshot_with_form(operation: PinnedAuthorityOperation, modelo_id: str, year: int) -> RegistrySnapshot | None:
    """The calculation-grade snapshot of ``year`` with its form, or None when no calculation there has one.

    A selector token that names no period of its own (an event number to be
    given, a communication) is not a coordinate a calculation is saved under.
    """
    revisions = operation.modelo_directory(modelo_id).revisions
    periods = dict.fromkeys(period for meta in revisions for period in meta.period_selector.periods_for_year(year))
    for period in periods:
        try:
            Period.from_year_and_code(year, period)
        except PeriodError:
            continue
        try:
            snapshot = operation.snapshot(
                modelo_id, filing_year=year, period=period, grade=RegistryAuthorityGrade.CALCULATION
            )
        except (RegistrySnapshotError, RegistryValidationError):
            continue
        layout = operation.snapshot_form_layout(snapshot)
        if layout is None:
            return None
        return snapshot.model_copy(
            update={"revision": snapshot.revision.model_copy(update={"form_layouts": (layout,)})}
        )
    return None


def _saved_review(snapshot: RegistrySnapshot, *, generation: str) -> ReviewSnapshot:
    """A saved calculation of ``snapshot`` with no figure stated, as a fresh draft is saved."""
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=generation)
    return seal_review_snapshot(
        ReviewSnapshotContent(
            schema_version=2,
            selection=CalculationReviewSelection(
                profile_id=UUID(int=1),
                work_unit_id="b" * 64,
                calculation_revision_id="c" * 64,
                modelo=snapshot.modelo.id,
                filing_year=snapshot.filing_year,
                period=snapshot.period,
                registry_snapshot_ref=snapshot.snapshot_ref,
                authority_generation=generation,
                registry_digest=rendering.registry_digest,
            ),
            calculation_lifecycle=ReviewCalculationLifecycle(
                state=CalculationRevisionState.BORRADOR, is_current_calculation=True, is_current_filing=False
            ),
            saved_form=ReviewSavedForm(rendering=rendering, scalars=(), bindings=(), contexts=(), records=()),
        )
    )


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_every_saved_form_renders_as_a_review_workbook(year: int) -> None:
    built: set[str] = set()
    failures: list[tuple[str, str]] = []
    with bundled_indexed_authority().operation() as operation:
        generation = operation.pin().logical_generation
        for modelo_id in operation.modelo_ids():
            snapshot = _snapshot_with_form(operation, modelo_id, year)
            if snapshot is None:
                continue
            try:
                plan = build_review_workbook(
                    _saved_review(snapshot, generation=generation),
                    publication_id=UUID(int=year),
                    exported_at=datetime(year + 1, 6, 30, tzinfo=UTC),
                    label=ReviewWorkbookLabels(OutputLanguage.ES),
                    language=OutputLanguage.ES,
                    authority=operation,
                )
            except Exception as error:
                failures.append((modelo_id, f"{type(error).__name__}: {error}"))
                continue
            assert TabName.FORM in plan.tabs, modelo_id
            built.add(modelo_id)
    assert not failures, failures
    assert {"100", "303", "390"} <= built, sorted(built)
