"""Tests for filed-declaration observation persistence."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest
from pydantic import AnyHttpUrl

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ......core.casilla_id import CasillaId, validated_casilla_id
from ......core.casilla_value_kind import CasillaValueKind
from ......core.config import Settings
from ......core.directory_scan import DirectoryEntryKind, scan_directory
from ......core.period import Period
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ......domain.calculations.registry.tests.published_authority import published_snapshot
from .....persistence.storage.tests.secure_sql import TestRuntimeProfile
from .....persistence.tests.runtime_profile_fixture import bucket_scoped_runtime_profile_fixture
from ..errors import SedeValidationError
from ..observation_store import FiledDeclaracionObservationStore
from ..schema import FiledDeclaracionArtefact, FiledDeclaracionObservation, ObservedCasillaValue

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]
_BUCKET_ID = "83a88c7e-9334-477e-83a8-40856124b522"  # was 'sede-observation'
_AEAT = Settings.external_constants().aeat
_DECLARATIONS_LISTING_URL = f"{_AEAT.domains.www6}{_AEAT.sede_paths.declarations_listing}"
_M130_RESULTADO_CASILLA: CasillaId = validated_casilla_id("19", surface="_M130_RESULTADO_CASILLA")
_M303_PRINTED_COMPENSATION_REFERENCE_CASILLA: CasillaId = validated_casilla_id(
    "110",
    surface="_M303_PRINTED_COMPENSATION_REFERENCE_CASILLA",
)


_YEAR = filing_year_envelope().horizon
_EXPEDIENTE_ID = f"{_YEAR}10013522222A"

active_storage = bucket_scoped_runtime_profile_fixture(_BUCKET_ID, autouse=False, name="active_storage")


def test_store_persists_filed_data_as_ciphertext_and_roundtrips_through_store_api(
    tmp_path: Path,
    active_storage: TestRuntimeProfile,
) -> None:
    root = tmp_path / "observations"
    store = FiledDeclaracionObservationStore(root)
    body = f"130{_YEAR}-1T-submitted-file".encode()
    artefact = _artefact(kind="submitted_file", body=body, content_type="text/plain")

    stored = store.persist_artefact(
        ("130", _YEAR, Period.from_year_and_code(_YEAR, "1T"), _EXPEDIENTE_ID), artefact, body
    )
    observation = FiledDeclaracionObservation(
        modelo="130",
        ejercicio=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        expediente_id=_EXPEDIENTE_ID,
        status="ALTA",
        presented_at=datetime(_YEAR, 4, 20, 10, 0, 0, tzinfo=UTC),
        authenticated_identity="12345678Z",
        artefacts=(stored,),
        casillas=(
            ObservedCasillaValue(
                casilla_id=_M130_RESULTADO_CASILLA,
                value="12.34",
                value_kind=CasillaValueKind.NUMERIC,
                source_artefact_kind="submitted_file",
                source_locator="layout:field:19",
                confidence=1.0,
            ),
        ),
        extraction_coverage={"submitted_file": 1.0},
        registry_snapshot_ref=published_snapshot("130", filing_year=_YEAR, period="1T").snapshot_ref,
    )

    with bundled_indexed_authority().operation() as operation:
        manifest_path = store.persist_observation(observation, operation=operation)

    assert stored.storage_ref is not None
    assert stored.storage_ref.startswith("secure-object:financial:")
    assert store.load_artefact(stored.storage_ref) == body
    assert store.load_observation(manifest_path) == observation
    persisted_bytes = b"\n".join(
        path.read_bytes() for path in scan_directory(root, recursive=True, select=DirectoryEntryKind.FILES)
    )
    assert body not in persisted_bytes
    assert b"12345678Z" not in persisted_bytes
    assert b"12.34" not in persisted_bytes
    assert _EXPEDIENTE_ID.encode() not in persisted_bytes
    from .....persistence.storage.tests.secure_sql import read_db_at_rest_bytes

    database_bytes = read_db_at_rest_bytes(active_storage.paths.database_file)
    assert body not in database_bytes
    assert b"12345678Z" not in database_bytes
    assert b"12.34" not in database_bytes
    assert _EXPEDIENTE_ID.encode() not in database_bytes
    persisted_paths = "\n".join(
        str(path.relative_to(root).as_posix()) for path in scan_directory(root, pattern="*", recursive=True)
    )
    assert "12345678Z" not in persisted_paths
    assert _EXPEDIENTE_ID not in persisted_paths
    assert f"130/{_YEAR}/1T" not in persisted_paths


def test_store_rejects_artefact_body_that_does_not_match_metadata(
    tmp_path: Path,
    active_storage: TestRuntimeProfile,
) -> None:
    del active_storage
    store = FiledDeclaracionObservationStore(tmp_path / "observations")
    artefact = _artefact(kind="register_row", body=b"abc", content_type="application/json")

    with pytest.raises(SedeValidationError, match="byte count"):
        store.persist_artefact(
            ("130", _YEAR, Period.from_year_and_code(_YEAR, "1T"), _EXPEDIENTE_ID), artefact, b"abcd"
        )


def test_store_rejects_observation_with_printed_number_casilla_reference(
    tmp_path: Path,
    active_storage: TestRuntimeProfile,
) -> None:
    del active_storage
    store = FiledDeclaracionObservationStore(tmp_path / "observations")
    body = f"303{_YEAR}-4T-submitted-file".encode()
    artefact = _artefact(kind="submitted_file", body=body, content_type="text/plain")
    observation = FiledDeclaracionObservation(
        modelo="303",
        ejercicio=_YEAR,
        period=Period.from_year_and_code(_YEAR, "4T"),
        expediente_id=_EXPEDIENTE_ID,
        status="ALTA",
        presented_at=datetime(_YEAR + 1, 1, 20, 10, 0, 0, tzinfo=UTC),
        authenticated_identity="12345678Z",
        artefacts=(artefact,),
        casillas=(
            ObservedCasillaValue(
                casilla_id=_M303_PRINTED_COMPENSATION_REFERENCE_CASILLA,
                value="0.00",
                value_kind=CasillaValueKind.NUMERIC,
                source_artefact_kind="submitted_file",
                source_locator="submitted-file:casilla:110",
                confidence=1.0,
            ),
        ),
        extraction_coverage={"submitted_file": 1.0},
        registry_snapshot_ref=published_snapshot("303", filing_year=_YEAR, period="4T").snapshot_ref,
    )

    with (
        pytest.raises(SedeValidationError, match=r"canonical casilla\.id"),
        bundled_indexed_authority().operation() as operation,
    ):
        store.persist_observation(observation, operation=operation)


def _artefact(
    *,
    kind: Literal["register_row", "submitted_file", "declaration_pdf", "justificante_pdf"],
    body: bytes,
    content_type: str,
) -> FiledDeclaracionArtefact:
    return FiledDeclaracionArtefact(
        kind=kind,
        source_url=AnyHttpUrl(_DECLARATIONS_LISTING_URL),
        content_type=content_type,
        byte_count=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
        captured_at=datetime(_YEAR, 4, 20, 10, 0, 0, tzinfo=UTC),
    )
