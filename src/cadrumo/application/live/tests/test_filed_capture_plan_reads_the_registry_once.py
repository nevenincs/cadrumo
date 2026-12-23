"""Planning which pairs a capture asks the register for loads no revision it does not need.

The plan is drawn on the event loop of a pull, between its two stages. Which
modelos the register is read for is a fact of the pinned registry, answered once
for a generation; a plan asks it once for each year and hydrates a revision only
to say why a pair is not planned.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.capture_scope import declares_filed_declarations_read_surface
from cadrumo.domain.calculations.registry.errors import RegistrySnapshotError

from ..filed_capture_queries import plan_filed_capture_pair_queries

if TYPE_CHECKING:
    from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class _Counted:
    """Stand in front of the pinned operation and count the revisions it is asked to load."""

    def __init__(self, operation: PinnedAuthorityOperation) -> None:
        self._operation = operation
        self.every_revision_of: list[str] = []
        self.one_revision_of: list[str] = []

    def __getattr__(self, name: str) -> object:
        return getattr(self._operation, name)

    def revisions(self, modelo: str) -> object:
        self.every_revision_of.append(modelo)
        return self._operation.revisions(modelo)

    def revision(self, modelo: str, revision_id: str) -> object:
        self.one_revision_of.append(modelo)
        return self._operation.revision(modelo, revision_id)


def _read_by_every_covering_revision(operation: PinnedAuthorityOperation, modelo: str, year: int) -> bool:
    """Say, the long way round, whether a revision covering the year declares the register read."""
    keyed = operation.supported_filing_years().projection_coordinate(year)
    try:
        revisions = operation.revisions(modelo)
    except (RegistrySnapshotError, ValueError):
        return False
    return declares_filed_declarations_read_surface(
        revision for revision in revisions if revision.period_selector.includes_year(keyed)
    )


def test_a_plan_of_every_modelo_and_year_loads_no_revision_once_the_generation_has_answered() -> None:
    with bundled_indexed_authority().operation() as operation:
        support = operation.supported_filing_years()
        # One year either side of the authored span is planned like the bound it is read from.
        years = range(support.floor - 1, support.horizon + 2)
        pairs = tuple((modelo, year) for modelo in operation.modelo_ids() for year in years)
        expected = [pair for pair in pairs if _read_by_every_covering_revision(operation, *pair)]
        assert expected

        first = _Counted(operation)
        planned, refused = plan_filed_capture_pair_queries(pairs, operation=cast("PinnedAuthorityOperation", first))
        again = _Counted(operation)
        planned_again, _ = plan_filed_capture_pair_queries(
            tuple(planned), operation=cast("PinnedAuthorityOperation", again)
        )

    assert planned == expected
    assert [(row.modelo, row.year) for row in refused] == [pair for pair in pairs if pair not in set(expected)]
    # The whole of a modelo's revisions is never loaded to plan a pair.
    assert first.every_revision_of == []
    # Every pair of a plan the register is read for is planned from what the generation already answered.
    assert planned_again == planned
    assert (again.every_revision_of, again.one_revision_of) == ([], [])
