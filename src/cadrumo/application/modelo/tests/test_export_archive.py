"""The export archive is a plain ZIP of two human files, written once, from a sealed revision only.

Each test builds an archive through :func:`build_export_archive` against the
published authority and a real filesystem, then reads the ZIP back with the
standard library the way any archive tool would.
"""

from __future__ import annotations

import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....core import atomic_write
from ....core.casilla_id import validated_casilla_id
from ....core.export_layout_format import ExportLayoutFormat
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.bindings import CasillaObservation
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ..export_archive import ExportArchiveError, ExportArchiveRevisionStateError, build_export_archive

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 7, 3, 12, 0, tzinfo=UTC)
_BASE_CASILLA = validated_casilla_id("base", surface="test_export_archive")
_CUOTA_CASILLA = validated_casilla_id("cuota", surface="test_export_archive")
_FILING_BYTES = b"FICHERO-BOE-BYTES-FOR-EXPORT-ARCHIVE-TEST"
#: The extension each official layout's file is saved with, read from the official design formats.
_EXTENSIONS = {ExportLayoutFormat.FIXED_WIDTH: "boe", ExportLayoutFormat.XML_DICTIONARY: "xml"}


def _work_unit(*, bucket_id: str = "bucket-export-archive") -> WorkUnit:
    period = Period.from_year_and_code(_YEAR, "1T")
    revision_id = published_snapshot("303", filing_year=_YEAR, period=period.registry_token).revision.id
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=bucket_id, modelo="303", filing_year=_YEAR, period=period, revision_id=revision_id
        ),
        bucket_id=bucket_id,
        modelo=ModeloCode("303"),
        filing_year=_YEAR,
        period=period,
        revision_id=revision_id,
        name=f"303-{_YEAR}-1T",
        created_at=_NOW,
        updated_at=_NOW,
        state=WorkUnitState.BORRADOR,
    )


def _revision(
    work_unit: WorkUnit,
    *,
    state: CalculationRevisionState = CalculationRevisionState.VERIFICADO_COMPLETO,
    verified_at: datetime | None = _NOW,
    verified_by: str | None = "operator",
    filed_at: datetime | None = None,
    filed_by: str | None = None,
    superseded_at: datetime | None = None,
) -> CalculationRevision:
    return CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id=work_unit.work_unit_id,
            input_values_by_casilla_id={_BASE_CASILLA: "100.00"},
            binding_overrides={},
            casilla_values={_CUOTA_CASILLA: Decimal("21.00")},
            source_transaction_ids=(),
            filing_instance_evidence=None,
            source_provenance=(),
        ),
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=state,
        input_values_by_casilla_id={_BASE_CASILLA: "100.00"},
        casilla_values={_CUOTA_CASILLA: Decimal("21.00")},
        observations=(
            CasillaObservation(
                casilla_id=_CUOTA_CASILLA,
                value=Decimal("21.00"),
                legal_refs=("ley-37-1992:art-99",),
                source_refs=("test-export-archive",),
            ),
        ),
        ledger_filing_evidence=None,
        created_at=_NOW,
        updated_at=_NOW,
        verified_at=verified_at,
        verified_by=verified_by,
        filed_at=filed_at,
        filed_by=filed_by,
        superseded_at=superseded_at,
        filing_instance_evidence=None,
        source_provenance=(),
    )


def _build(
    output_path: Path,
    operation: PinnedAuthorityOperation,
    *,
    revision: CalculationRevision | None = None,
    work_unit: WorkUnit | None = None,
) -> None:
    unit = work_unit or _work_unit()
    build_export_archive(
        revision=revision or _revision(unit),
        work_unit=unit,
        filing_bytes=_FILING_BYTES,
        invoices={},
        taxpayer=None,
        language=OutputLanguage.ES,
        output_path=output_path,
        built_by="operator",
        operation=operation,
    )


def _expected_extension() -> str:
    work_unit = _work_unit()
    layouts = published_snapshot(
        "303", filing_year=_YEAR, period=work_unit.period.registry_token
    ).revision.export_layouts
    return _EXTENSIONS[ExportLayoutFormat(sorted(layouts, key=lambda layout: layout.id)[0].format)]


def test_the_archive_holds_only_the_summary_and_the_filing_file(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    work_unit = _work_unit()
    revision = _revision(work_unit)
    output_path = tmp_path / "archive.zip"

    result = build_export_archive(
        revision=revision,
        work_unit=work_unit,
        filing_bytes=_FILING_BYTES,
        invoices={},
        taxpayer=None,
        language=OutputLanguage.ES,
        output_path=output_path,
        built_by="operator",
        operation=authority_operation,
        notes="Primer trimestre",
    )

    with zipfile.ZipFile(output_path) as archive:
        names = archive.namelist()
        summary_name, filing_name = names
        filing = archive.read(filing_name)
        summary = archive.read(summary_name).decode("utf-8")

    assert summary_name == "00 Resumen.txt"
    assert filing_name.startswith("Modelo 303 - ")
    assert filing_name.endswith(f" - fichero para la AEAT.{_expected_extension()}")
    assert str(_YEAR) in filing_name
    assert filing == _FILING_BYTES
    assert f"«{filing_name}»" in summary
    assert "Notas: Primer trimestre" in summary
    assert not any(name.endswith(".json") for name in names)
    assert result.file_names == (summary_name, filing_name)
    assert result.calculation_revision_id == revision.calculation_revision_id
    assert result.work_unit_id == work_unit.work_unit_id
    assert result.output_path == output_path


def test_the_filing_file_is_named_in_the_operator_language(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    work_unit = _work_unit()
    output_path = tmp_path / "archive.zip"
    build_export_archive(
        revision=_revision(work_unit),
        work_unit=work_unit,
        filing_bytes=_FILING_BYTES,
        invoices={},
        taxpayer=None,
        language=OutputLanguage.EN,
        output_path=output_path,
        built_by="operator",
        operation=authority_operation,
    )

    with zipfile.ZipFile(output_path) as archive:
        summary_name, filing_name = archive.namelist()

    assert summary_name == "00 Summary.txt"
    assert filing_name.endswith(f" - file for the AEAT.{_expected_extension()}")


def test_a_draft_revision_is_refused_and_nothing_is_written(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    work_unit = _work_unit()
    draft = _revision(work_unit, state=CalculationRevisionState.BORRADOR, verified_at=None, verified_by=None)
    output_path = tmp_path / "should-not-exist.zip"

    with pytest.raises(ExportArchiveRevisionStateError) as refusal:
        _build(output_path, authority_operation, revision=draft, work_unit=work_unit)

    assert refusal.value.context is not None
    assert refusal.value.context["state"] == "borrador"
    assert not output_path.exists()


def test_a_superseded_revision_is_refused_and_nothing_is_written(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    work_unit = _work_unit()
    superseded = _revision(
        work_unit,
        state=CalculationRevisionState.PRESENTADO_SUPERSEDIDO,
        filed_at=_NOW,
        filed_by="operator",
        superseded_at=_NOW,
    )
    output_path = tmp_path / "should-not-exist.zip"

    with pytest.raises(ExportArchiveRevisionStateError) as refusal:
        _build(output_path, authority_operation, revision=superseded, work_unit=work_unit)

    assert refusal.value.context is not None
    assert refusal.value.context["state"] == "presentado_supersedido"
    assert not output_path.exists()


def test_a_revision_of_another_work_unit_is_refused(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    revision = _revision(_work_unit())
    output_path = tmp_path / "mismatch.zip"

    with pytest.raises(ExportArchiveError):
        _build(output_path, authority_operation, revision=revision, work_unit=_work_unit(bucket_id="bucket-other"))

    assert not output_path.exists()


def test_no_member_is_staged_as_a_plaintext_file(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At publication -- the last moment a hard stop could strand anything -- no member exists as a file."""
    output_path = tmp_path / "archive.zip"
    publish = atomic_write.atomic_write_bytes
    seen_at_publication: list[tuple[str, ...]] = []

    def observe_then_publish(path: Path, payload: bytes) -> None:
        seen_at_publication.append(
            tuple(sorted(entry.relative_to(tmp_path).as_posix() for entry in tmp_path.rglob("*"))),
        )
        publish(path, payload)

    monkeypatch.setattr(atomic_write, "atomic_write_bytes", observe_then_publish)

    _build(output_path, authority_operation)

    assert seen_at_publication == [()]
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["archive.zip"]


__all__: list[str] = []
