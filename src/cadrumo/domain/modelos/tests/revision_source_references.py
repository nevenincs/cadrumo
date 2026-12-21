"""The stored revision references an in-memory calculation repository holds, read from its catalogue."""

from __future__ import annotations

from ..calculation_revision import CalculationRevisionCatalogue
from ..calculation_revision_source_reference import CalculationRevisionSourceReference


def source_references_of(catalogue: CalculationRevisionCatalogue) -> tuple[CalculationRevisionSourceReference, ...]:
    """Return each revision's state and cited transactions, as the stored row would yield them."""
    return tuple(
        CalculationRevisionSourceReference(
            calculation_revision_id=revision.calculation_revision_id,
            work_unit_id=revision.work_unit_id,
            state=revision.state,
            source_transaction_ids=tuple(revision.source_transaction_ids),
        )
        for revision in catalogue.values()
    )
