"""Output projection helpers for the Modelo export-archive CLI command.

See Also:
    :mod:`~entrypoints.cli.modelo_export_archive_commands`
        Typer verb that calls these projection helpers before emitting CLI
        envelopes.
    :mod:`~entrypoints.cli.modelo_export_archive_results`
        Strict result schema populated by this module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...domain.modelos.codes import ModeloCode
from .modelo_export_archive_results import ModeloExportArchiveBuildResult

if TYPE_CHECKING:
    from ...application.modelo.export_archive import ExportArchiveBuildResult


def export_archive_build_result_payload(build_result: ExportArchiveBuildResult) -> ModeloExportArchiveBuildResult:
    """Project an export-archive build result into the JSON envelope payload."""
    return ModeloExportArchiveBuildResult(
        work_unit_id=build_result.work_unit_id,
        calculation_revision_id=build_result.calculation_revision_id,
        modelo=ModeloCode(build_result.modelo),
        filing_year=build_result.filing_year,
        period=build_result.period,
        revision_state=build_result.revision_state,
        output_path=str(build_result.output_path),
        file_names=list(build_result.file_names),
        built_by=build_result.built_by,
        built_at=build_result.built_at,
    )


def export_archive_build_result_lines(
    build_result: ExportArchiveBuildResult,
    *,
    export_bucket_event_id: str,
) -> list[str]:
    """Project an export-archive build result into text output lines."""
    return [
        "operation\tmodelo.export_archive.build",
        f"work_unit_id\t{build_result.work_unit_id}",
        f"calculation_revision_id\t{build_result.calculation_revision_id}",
        f"modelo\t{build_result.modelo}",
        f"filing_year\t{build_result.filing_year}",
        f"period\t{build_result.period}",
        f"output_path\t{build_result.output_path}",
        *(f"file_name\t{name}" for name in build_result.file_names),
        f"export_bucket_event_id\t{export_bucket_event_id}",
    ]


__all__ = [
    "export_archive_build_result_lines",
    "export_archive_build_result_payload",
]
