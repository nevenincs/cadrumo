"""A return the register lists is read and stored whatever its year.

A year with no edition of its own is read from the nearest edition, at the grade
that edition reaches for it: what the AEAT holds is observed, never claimed for
filing, so no year is refused.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import AnyHttpUrl

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ......core.casilla_id import CasillaId, validated_casilla_id
from ......core.casilla_value_kind import CasillaValueKind
from ......core.config import Settings
from ......core.period import Period
from ......domain.calculations.registry.schema_references import RegistrySnapshotRef, TemporalProjectionDirection
from ......domain.calculations.registry.tests.authored_editions import authored_revisions, filing_year_envelope
from .....persistence.storage.tests.secure_sql import TestRuntimeProfile
from .....persistence.tests.runtime_profile_fixture import bucket_scoped_runtime_profile_fixture
from ..declarations_observations import (
    register_read_guard_policy,
    registry_observation_from_filed_declaration,
    registry_snapshot_for_declaration,
    with_derived_303_compensation_available_observation,
)
from ..observation_store import FiledDeclaracionObservationStore
from ..schema import FiledDeclaracionArtefact, FiledDeclaracionObservation, ObservedCasillaValue
from .declarations_support import declaration_row

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_ENVELOPE = filing_year_envelope()
#: One year before the first authored one, and one after the last supported one.
_UNAUTHORED = (min(revision.valid_from.year for revision in authored_revisions("303")) - 1, _ENVELOPE.horizon + 1)
_BUCKET_ID = "5d0b0f0a-3c41-4f0e-9a52-0c8f5a7f2b11"
_AEAT = Settings.external_constants().aeat
_LISTING_URL = f"{_AEAT.domains.www6}{_AEAT.sede_paths.declarations_listing}"
_M303_RESULTADO: CasillaId = validated_casilla_id("iva.resultado")
_M303_POSTERIOR: CasillaId = validated_casilla_id("iva.compensacion-pendiente-periodos-posteriores")
_M303_GENERADA: CasillaId = validated_casilla_id("iva.compensacion-generada-periodo")

active_storage = bucket_scoped_runtime_profile_fixture(_BUCKET_ID, autouse=False, name="active_storage")


def _expediente(year: int) -> str:
    return f"{year}30300000001A"


def _observation(
    year: int, artefact: FiledDeclaracionArtefact, snapshot_ref: RegistrySnapshotRef
) -> FiledDeclaracionObservation:
    return FiledDeclaracionObservation(
        modelo="303",
        ejercicio=year,
        period=Period.from_year_and_code(year, "4T"),
        expediente_id=_expediente(year),
        status="ALTA",
        presented_at=datetime(year + 1, 1, 20, 10, tzinfo=UTC),
        authenticated_identity="12345678Z",
        artefacts=(artefact,),
        casillas=tuple(
            ObservedCasillaValue(
                casilla_id=casilla,
                value=value,
                value_kind=CasillaValueKind.NUMERIC,
                source_artefact_kind="submitted_file",
                source_locator=f"layout:field:{casilla}",
                confidence=1.0,
            )
            for casilla, value in ((_M303_RESULTADO, "-12.50"), (_M303_POSTERIOR, "10.00"), (_M303_GENERADA, "2.50"))
        ),
        extraction_coverage={"submitted_file": 1.0},
        registry_snapshot_ref=snapshot_ref,
    )


def _artefact(body: bytes) -> FiledDeclaracionArtefact:
    return FiledDeclaracionArtefact(
        kind="submitted_file",
        source_url=AnyHttpUrl(_LISTING_URL),
        content_type="text/plain",
        byte_count=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
        captured_at=datetime(_ENVELOPE.horizon, 1, 1, 10, tzinfo=UTC),
    )


def test_every_year_of_the_envelope_and_one_either_side_has_a_snapshot_to_read_a_return_with() -> None:
    with bundled_indexed_authority().operation() as operation:
        for year in range(_UNAUTHORED[0], _UNAUTHORED[1] + 1):
            row = declaration_row(
                ejercicio=year,
                expediente_id=_expediente(year),
                presented_at=datetime(year + 1, 1, 20, 10, tzinfo=UTC),
                period="4T",
            )

            snapshot = registry_snapshot_for_declaration(row, operation=operation)

            assert snapshot.filing_year == year
            assert register_read_guard_policy(row, operation=operation).allowed_hosts
            # A year read from another year's edition says so; it is never passed off as its own.
            projected = snapshot.revision_projection_direction is not TemporalProjectionDirection.AUTHORED
            assert projected == (snapshot.authored_filing_year != year)
            if year == _UNAUTHORED[0]:
                assert projected


@pytest.mark.parametrize("year", _UNAUTHORED, ids=["before_the_first_edition", "after_the_last_edition"])
def test_a_return_of_a_year_with_no_edition_of_its_own_is_stored(
    year: int, tmp_path: Path, active_storage: TestRuntimeProfile
) -> None:
    store = FiledDeclaracionObservationStore(tmp_path / "observations")
    body = f"303-{year}-4T-synthetic".encode()
    key = ("303", year, Period.from_year_and_code(year, "4T"), _expediente(year))

    with bundled_indexed_authority().operation() as operation:
        row = declaration_row(
            ejercicio=year,
            expediente_id=_expediente(year),
            presented_at=datetime(year + 1, 1, 20, tzinfo=UTC),
            period="4T",
        )
        snapshot = registry_snapshot_for_declaration(row, operation=operation)
        stored = store.persist_artefact(key, _artefact(body), body)
        observation = with_derived_303_compensation_available_observation(
            _observation(year, stored, snapshot.snapshot_ref), operation=operation
        )

        enrolled = registry_observation_from_filed_declaration(observation, operation=operation)
        store.persist_observation(observation, operation=operation)

        assert enrolled.casilla_values[_M303_RESULTADO] is not None
        assert store.held_observation(key) is not None
