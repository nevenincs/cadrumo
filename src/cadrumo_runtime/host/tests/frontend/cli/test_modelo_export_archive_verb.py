"""CLI surface tests for ``aeat app modelo export-archive build``."""

from __future__ import annotations

import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import set_active_test_profile_facts
from cadrumo.application.modelo.tests.registry_revision import active_registry_revision_id
from cadrumo.application.workflow.persistence import workflow_state_repository
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.schema_references import RegistrySnapshotRef
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.modelos.calculation_repository import upsert_calculation_revision
from cadrumo.domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.repository import upsert_work_unit
from cadrumo.domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.cli.tests.modelo_export_support import seed_exportable_modelo_revision
from cadrumo.tests.cli_envelope import unwrap_schema_envelope

from .cli_runner import invoke_cached_cli
from .modelo_profile_seed import seed_profile
from .strict_cli_fixture_support import seeded_runtime_backend

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

__all__ = ["seed_profile", "seeded_runtime_backend"]

_YEAR = filing_year_envelope().horizon


def _invoke(args: Sequence[str]) -> Result:
    return invoke_cached_cli(args)


def _set_export_profile_name() -> None:
    set_active_test_profile_facts(
        (
            UserProfileFact(path="identity.name", value="Ana"),
            UserProfileFact(path="identity.surnames", value="Export Archive Test"),
            UserProfileFact(path="activities.description", value="Consulting"),
            # Modelo 111 declares whether the withholder is a colegio
            # concertado in its own header field, and the producer refuses an
            # undeclared value rather than assume one.
            UserProfileFact(path="withholding.colegio_concertado", value=False),
        ),
    )


_M111_CASILLA_03: CasillaId = validated_casilla_id("03", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_06: CasillaId = validated_casilla_id("06", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_09: CasillaId = validated_casilla_id("09", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_12: CasillaId = validated_casilla_id("12", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_15: CasillaId = validated_casilla_id("15", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_18: CasillaId = validated_casilla_id("18", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_21: CasillaId = validated_casilla_id("21", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_24: CasillaId = validated_casilla_id("24", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_27: CasillaId = validated_casilla_id("27", surface="modelo 111 export-archive test casilla")
_M111_CASILLA_29: CasillaId = validated_casilla_id("29", surface="modelo 111 export-archive test casilla")

_MODELO_111_INPUTS: dict[CasillaId, str] = {
    _M111_CASILLA_03: "180.25",
    _M111_CASILLA_06: "12.10",
    _M111_CASILLA_09: "300.00",
    _M111_CASILLA_12: "14.40",
    _M111_CASILLA_15: "25.00",
    _M111_CASILLA_18: "0.50",
    _M111_CASILLA_21: "7.00",
    _M111_CASILLA_24: "8.00",
    _M111_CASILLA_27: "9.00",
    _M111_CASILLA_29: "40.00",
}


def test_export_archive_build_end_to_end(tmp_path: Path, *, operation: PinnedAuthorityOperation) -> None:
    _set_export_profile_name()
    work_unit_id, calculation_revision_id = seed_exportable_modelo_revision(
        input_values_by_casilla_id=_MODELO_111_INPUTS,
        operation=operation,
    )
    archive_path = tmp_path / "archive.zip"

    build_result = _invoke(
        [
            "--format",
            "json",
            "app",
            "modelo",
            "export-archive",
            "build",
            work_unit_id,
            "--output",
            str(archive_path),
            "--by",
            "Ana",
            "--notes",
            "first quarter",
        ],
    )

    assert build_result.exit_code == 0, build_result.output
    build_payload = unwrap_schema_envelope(build_result.output)
    assert build_payload["calculation_revision_id"] == calculation_revision_id
    assert build_payload["modelo"] == "111"
    assert build_payload["filing_year"] == _YEAR
    assert "bucket_id" not in build_payload
    assert build_payload["built_by"] == "Ana"
    assert archive_path.exists()

    with zipfile.ZipFile(archive_path, "r") as archive:
        names = archive.namelist()
    assert names == build_payload["file_names"]
    summary, filing = names
    assert summary.endswith(".txt")
    assert filing.startswith("Modelo 111 - ")
    assert not any(name.endswith(".json") for name in names)


def test_export_archive_build_requires_output_flag(*, operation: PinnedAuthorityOperation) -> None:
    _set_export_profile_name()
    work_unit_id, _ = seed_exportable_modelo_revision(
        input_values_by_casilla_id=_MODELO_111_INPUTS, operation=operation
    )

    result = _invoke(["app", "modelo", "export-archive", "build", work_unit_id])
    assert result.exit_code != 0, result.output


def test_export_archive_keeps_raw_revision_and_selector_refusals_distinct(tmp_path: Path) -> None:
    """The archive builder preserves the shared resolver's address-versus-selector errors."""
    _set_export_profile_name()
    raw_revision = _invoke(
        [
            "app",
            "modelo",
            "export-archive",
            "build",
            "--output",
            str(tmp_path / "raw.zip"),
            "--revision",
            "not-a-revision-id",
        ]
    )
    selector = _invoke(
        [
            "app",
            "modelo",
            "export-archive",
            "build",
            "--output",
            str(tmp_path / "selector.zip"),
            "--select",
            "not-a-selector",
        ]
    )

    assert raw_revision.exit_code != 0, raw_revision.output
    assert selector.exit_code != 0, selector.output
    assert "not-a-revision-id" in raw_revision.output
    assert "not-a-selector" in selector.output


def test_export_archive_invalid_period_names_the_selected_modelo_tokens(tmp_path: Path) -> None:
    """An annual modelo rejects a quarterly token with its declared annual token."""
    _set_export_profile_name()

    result = _invoke(
        [
            "app",
            "modelo",
            "export-archive",
            "build",
            "--modelo",
            "100",
            "--year",
            str(_YEAR),
            "--period",
            "1T",
            "--output",
            str(tmp_path / "invalid-period.zip"),
        ]
    )

    assert result.exit_code != 0, result.output
    assert "0A" in result.output, result.output
    assert not (tmp_path / "invalid-period.zip").exists()


def test_export_archive_help_advertises_local_only() -> None:
    result = _invoke(["app", "modelo", "export-archive", "build", "--help"])
    assert result.exit_code == 0, result.output
    assert any(token in result.output.lower() for token in ("local-only", "local;", "local.", "nunca")), result.output
    assert "--refund-election" in result.output
    assert "--payment-election" in result.output
    assert "--disposition" not in result.output


def test_export_archive_build_refuses_draft_revision(tmp_path: Path, *, operation: PinnedAuthorityOperation) -> None:
    """A BORRADOR-state (never verified) revision is not archived."""
    state = workflow_state_repository().load()
    bucket_id = state.active_profile_bucket_id()
    assert bucket_id is not None
    revision_id = active_registry_revision_id(modelo="111", filing_year=_YEAR, period="1T", operation=operation)
    filing_period = Period.from_year_and_code(_YEAR, "1T")
    work_unit_id = derive_work_unit_id(
        bucket_id=bucket_id,
        modelo="111",
        filing_year=_YEAR,
        period=filing_period,
        revision_id=revision_id,
    )
    now = datetime.now(UTC)
    work_unit = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=bucket_id,
        modelo=ModeloCode("111"),
        filing_year=_YEAR,
        period=filing_period,
        revision_id=revision_id,
        name=f"111-{_YEAR}-1T",
        created_at=now,
        updated_at=now,
    )
    WorkUnitCatalogueRepository().save(upsert_work_unit(WorkUnitCatalogueRepository().load(), work_unit))
    calculation_revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    revision = CalculationRevision(
        calculation_revision_id=calculation_revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo="111",
            revision_id=revision_id,
            modelo_year=_YEAR,
            period="1T",
        ),
        state=CalculationRevisionState.BORRADOR,
        created_at=now,
        updated_at=now,
        filing_instance_evidence=None,
        source_provenance=(),
    )
    cr_repo = CalculationRevisionCatalogueRepository()
    cr_repo.save(
        upsert_calculation_revision(cr_repo.load(operation=operation), revision, authority=operation),
        operation=operation,
    )

    archive_path = tmp_path / "should-not-exist.zip"
    result = _invoke(
        [
            "app",
            "modelo",
            "export-archive",
            "build",
            work_unit_id,
            "--output",
            str(archive_path),
        ],
    )
    assert result.exit_code != 0, result.output
    assert not archive_path.exists()


__all__: list[str] = []
