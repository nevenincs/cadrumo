"""The export-archive CLI result refuses the malformed shapes the application result refuses.

The registered ``modelo.export_archive.build`` result schema must refuse
malformed identity, year, state, actor and timestamp fields the canonical
:class:`~cadrumo.application.modelo.export_archive.ExportArchiveBuildResult`
already refuses.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..modelo_export_archive_results import ModeloExportArchiveBuildResult

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_BUILT_AT = datetime(_YEAR, 6, 1, 8, 0, tzinfo=UTC)


def _build_kwargs(tmp_path: Path, **overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "work_unit_id": "b" * 64,
        "calculation_revision_id": "c" * 64,
        "modelo": "130",
        "filing_year": _YEAR,
        "period": Period.model_validate({"filing_year": _YEAR, "code": "1T"}),
        "revision_state": "VERIFICADO_COMPLETO",
        "output_path": str(tmp_path / "archive.zip"),
        "file_names": ["00 Resumen.txt", "Modelo 130 - fichero para la AEAT.boe"],
        "built_by": "operator",
        "built_at": _BUILT_AT,
    }
    base.update(overrides)
    return base


def test_build_result_accepts_a_real_projection(tmp_path: Path) -> None:
    result = ModeloExportArchiveBuildResult.model_validate(_build_kwargs(tmp_path))

    assert result.modelo == "130"
    assert result.file_names[0] == "00 Resumen.txt"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("modelo", ""),
        ("filing_year", 0),
        ("revision_state", ""),
        ("file_names", [""]),
        ("built_by", ""),
        ("built_at", "not-a-date"),
        ("work_unit_id", "bad"),
        ("calculation_revision_id", "bad"),
    ],
)
def test_build_result_rejects_malformed_fields(tmp_path: Path, field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        ModeloExportArchiveBuildResult.model_validate(_build_kwargs(tmp_path, **{field: value}))
