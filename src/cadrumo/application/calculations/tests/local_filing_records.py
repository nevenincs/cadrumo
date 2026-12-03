"""Earlier returns registered as presented in the application, for tests of which carries a filer may state."""

from __future__ import annotations

from ....domain.modelos.filing_record import (
    AeatConfirmationState,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    ModeloRecordCatalogue,
    derive_filing_record_id,
)
from ....domain.modelos.work_unit import WorkUnit

_REVISION = "c" * 64
_ACTOR = "operator-test"


def presented_locally(*units: WorkUnit) -> ModeloRecordCatalogue:
    """Each work unit registered as presented here (local filing, not yet seen at the AEAT)."""
    records: dict[str, ModeloRecord] = {}
    for unit in units:
        record_id = derive_filing_record_id(
            work_unit_id=unit.work_unit_id, calculation_revision_id=_REVISION, filed_by=_ACTOR
        )
        records[record_id] = ModeloRecord(
            filing_record_id=record_id,
            work_unit_id=unit.work_unit_id,
            calculation_revision_id=_REVISION,
            bucket_id=unit.bucket_id,
            modelo=unit.modelo,
            filing_year=unit.filing_year,
            period=unit.period,
            filed_at=unit.updated_at,
            filed_by=_ACTOR,
            origin=FilingOrigin.LOCAL,
            confirmation=AeatConfirmationState.PENDIENTE,
            declaration_kind=FilingDeclarationKind.ORIGINAL,
        )
    return ModeloRecordCatalogue(records=records)
