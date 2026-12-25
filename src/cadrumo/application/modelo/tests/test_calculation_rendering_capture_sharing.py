"""A calculation's rendering joins the published form to its snapshot once per generation and snapshot."""

from __future__ import annotations

import pytest

from ....core.authority_grade import RegistryAuthorityGrade
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.authority_location import bundled_authority_descriptor_path
from ....domain.calculations.registry.authority_store import SQLiteAuthorityReader
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..calculation_actions import _capture_calculation_rendering, _rendered_registry_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon


def test_two_calculations_of_one_snapshot_capture_one_joined_rendering() -> None:
    reader = SQLiteAuthorityReader(bundled_authority_descriptor_path())
    other = SQLiteAuthorityReader(bundled_authority_descriptor_path())
    try:
        operation = PinnedAuthorityOperation(reader, reader.pin())
        with validating_governed_facts(operation):
            snapshot = operation.snapshot(
                "303", filing_year=_YEAR, period="1T", grade=RegistryAuthorityGrade.CALCULATION
            )
            layout = operation.snapshot_form_layout(snapshot)
            joined = _rendered_registry_snapshot(snapshot, operation=operation)
            first = _capture_calculation_rendering(snapshot, operation=operation)
            later = PinnedAuthorityOperation(reader, reader.pin())
            assert _rendered_registry_snapshot(snapshot, operation=later) is joined
            second = _capture_calculation_rendering(snapshot, operation=later)

        assert layout is not None
        assert joined.revision.form_layouts == (layout,)
        assert first.registry_snapshot == joined
        assert second == first

        fresh_operation = PinnedAuthorityOperation(other, other.pin())
        with validating_governed_facts(fresh_operation):
            fresh = _capture_calculation_rendering(
                fresh_operation.snapshot(
                    "303", filing_year=_YEAR, period="1T", grade=RegistryAuthorityGrade.CALCULATION
                ),
                operation=fresh_operation,
            )
        assert (fresh.registry_digest, fresh.rendering_digest, fresh.labels) == (
            first.registry_digest,
            first.rendering_digest,
            first.labels,
        )
    finally:
        reader.close()
        other.close()
