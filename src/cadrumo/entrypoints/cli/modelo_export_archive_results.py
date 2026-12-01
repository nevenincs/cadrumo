"""Export-archive build CLI payload schema.

Strict :class:`~core.json_contract.OutputSchema` subclass referenced as a
deferred public schema target by the production-authored CommandSpec of the
``aeat app modelo export-archive build`` verb.

See Also:
    :mod:`~entrypoints.cli.modelo_export_archive_commands`
        CLI transport that populates this result payload.
    :func:`~application.modelo.export_archive.build_export_archive`
        Application build primitive represented by
        :class:`ModeloExportArchiveBuildResult`.
"""

from __future__ import annotations

from datetime import datetime

from ...core.filing_year import FilingYear
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.json_contract import OutputSchema
from ...core.period import Period
from ...core.text_bounds import NonEmptyStr
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.filing_text import ModeloActorLabel


class ModeloExportArchiveBuildResult(OutputSchema):
    """Export-archive build result (path reference only, no archive bytes in the envelope).

    Identity and timestamp fields mirror
    :class:`~cadrumo.application.modelo.export_archive.ExportArchiveBuildResult`
    so a malformed field is refused at the CLI boundary too. ``file_names`` are
    the names of the files inside the archive, in the operator's language.
    """

    operation: str = "modelo.export_archive.build"
    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId
    modelo: ModeloCode
    filing_year: FilingYear
    period: Period
    revision_state: NonEmptyStr
    output_path: str
    file_names: list[NonEmptyStr]
    built_by: ModeloActorLabel
    built_at: datetime


__all__ = ["ModeloExportArchiveBuildResult"]
