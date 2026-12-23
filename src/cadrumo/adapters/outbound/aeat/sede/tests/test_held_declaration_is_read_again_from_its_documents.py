"""A return held without its figures is read again from the documents in custody.

The bytes of a return and the figures read from them are two facts. When the
reader refused a document that was kept, the next sync reads the kept bytes
again with the registry as it is then, and asks the AEAT for nothing.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import AnyHttpUrl

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ......core.period import Period
from ..declarations_observations import reread_held_filed_declaration
from ..errors import SedeParseError
from ..schema import FiledDeclaracionArtefact, FiledDeclaracionObservation
from .declarations_support import (
    DECLARATIONS_LISTING_URL,
    SUBMITTED_FILE_130_2026_1T,
    modelo_130_snapshot,
    specimen_exercise,
    submitted_file_payload,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_EJERCICIO = specimen_exercise(SUBMITTED_FILE_130_2026_1T)
_STORAGE_REF = "held:submitted-file"
_REFUSAL = "synthetic layout refusal"


def _held_unread(body: bytes) -> FiledDeclaracionObservation:
    """Return an observation as a sync keeps it when the reader refused its submitted file."""
    with bundled_indexed_authority().operation() as operation:
        snapshot_ref = modelo_130_snapshot(operation=operation).snapshot_ref
    return FiledDeclaracionObservation(
        modelo="130",
        ejercicio=_EJERCICIO,
        period=Period.from_year_and_code(_EJERCICIO, "1T"),
        expediente_id=f"{_EJERCICIO}10013522222A",
        status="ALTA",
        presented_at=datetime(_EJERCICIO, 4, 20, 10, tzinfo=UTC),
        authenticated_identity="12345678Z",
        artefacts=(
            FiledDeclaracionArtefact(
                kind="submitted_file",
                source_url=AnyHttpUrl(DECLARATIONS_LISTING_URL),
                content_type="application/octet-stream",
                byte_count=len(body),
                sha256=hashlib.sha256(body).hexdigest(),
                captured_at=datetime(_EJERCICIO, 4, 20, 10, tzinfo=UTC),
                storage_ref=_STORAGE_REF,
            ),
        ),
        metadata={"tipo_solicitud": "", "submitted_file_extraction_error": _REFUSAL},
        registry_snapshot_ref=snapshot_ref,
    )


def test_figures_are_read_from_the_held_bytes_once_the_layout_reads_them() -> None:
    body = submitted_file_payload()
    loaded: list[str] = []

    def load(storage_ref: str) -> bytes:
        loaded.append(storage_ref)
        return body

    with bundled_indexed_authority().operation() as operation:
        read = reread_held_filed_declaration(_held_unread(body), load_artefact=load, operation=operation)

    assert loaded == [_STORAGE_REF]
    assert {item.casilla_id: Decimal(item.value) for item in read.casillas}["01"] == Decimal("100")
    assert {item.source_artefact_kind for item in read.casillas} == {"submitted_file"}
    assert read.extraction_coverage == {"submitted_file": 1.0}
    # The refusal it was kept with is gone; everything else about the return is as it was held.
    assert read.metadata == {"tipo_solicitud": ""}
    assert (read.expediente_id, read.artefacts) == (_held_unread(body).expediente_id, _held_unread(body).artefacts)


def test_bytes_the_layout_still_refuses_stay_unread_with_the_reason() -> None:
    body = submitted_file_payload()[:-40]

    with bundled_indexed_authority().operation() as operation, pytest.raises(SedeParseError) as refused:
        reread_held_filed_declaration(_held_unread(body), load_artefact=lambda _ref: body, operation=operation)

    assert "still yields no figures" in str(refused.value)
