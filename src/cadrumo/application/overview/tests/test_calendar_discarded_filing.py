"""A local filing of a discarded declaration no longer speaks for its period; one AEAT holds still does."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.filing_record import ExternalEvidenceKind, derive_filing_record_id
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ..calendar_evidence import filing_records_in_use
from .calendar_test_support import BUCKET_ID, PERIOD_2025_1T, external_evidence, modelo_record

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = PERIOD_2025_1T.filing_year
_AT = datetime(_YEAR, 4, 15, 9, 0, tzinfo=UTC)
_REVISION_ID = "discarded-filing"


def _unit(*, discarded: bool) -> WorkUnit:
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=BUCKET_ID, modelo="303", filing_year=_YEAR, period=PERIOD_2025_1T, revision_id=_REVISION_ID
        ),
        bucket_id=BUCKET_ID,
        modelo=ModeloCode("303"),
        filing_year=_YEAR,
        period=PERIOD_2025_1T,
        revision_id=_REVISION_ID,
        name=f"303-{_YEAR}-1T",
        state=WorkUnitState.DESCARTADO if discarded else WorkUnitState.BORRADOR,
        discarded_at=_AT if discarded else None,
        discarded_by="operator" if discarded else None,
        created_at=_AT,
        updated_at=_AT,
    )


@pytest.mark.parametrize(
    ("discarded", "aeat_accepted", "kept"),
    [(False, False, True), (True, False, False), (True, True, True)],
    ids=["in-use", "discarded-pending", "discarded-confirmed"],
)
def test_only_the_unconfirmed_filing_of_a_discarded_declaration_is_dropped(
    discarded: bool, aeat_accepted: bool, kept: bool
) -> None:
    unit = _unit(discarded=discarded)
    record = modelo_record(
        aeat_accepted=aeat_accepted,
        external_evidence=external_evidence(ExternalEvidenceKind.AEAT_LIVE_CAPTURE, "ABCDEFGH12345678")
        if aeat_accepted
        else None,
    )
    record = record.model_copy(
        update={
            "work_unit_id": unit.work_unit_id,
            "filing_record_id": derive_filing_record_id(
                work_unit_id=unit.work_unit_id,
                calculation_revision_id=record.calculation_revision_id,
                filed_by=record.filed_by,
            ),
        }
    )

    assert filing_records_in_use((record,), (unit,)) == ((record,) if kept else ())
