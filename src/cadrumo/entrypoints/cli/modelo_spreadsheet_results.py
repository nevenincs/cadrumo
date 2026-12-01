"""Typed ``--json`` payload schemas for ``aeat app modelo spreadsheet``.

Active :class:`OutputSchema` results enter :class:`SchemaEnvelope` through
:func:`emit_envelope`.

Sequence fields use ``list`` rather than ``tuple`` because
``model_dump(mode='json')`` serialises pydantic tuples as JSON arrays.

The classes carry the CLI transport shape only. Workbook semantics stay owned
by :mod:`calc_sheets`, and the export plan by :mod:`export`.
"""

from __future__ import annotations

from ...core.json_contract import OutputSchema


class ModeloSpreadsheetPushResult(OutputSchema):
    """JSON envelope for ``aeat app modelo spreadsheet push --dry-run``.

    Projects :class:`CalcSheetsExportPreview` from :func:`preview_export_plan`
    over the pure :class:`SheetExportPlan`: nothing is written to Drive or
    Sheets. A request to write is refused; the Google workbook is written by
    ``aeat app modelo spreadsheet publish``. ``folder_id``, ``spreadsheet_id``
    and ``spreadsheet_url`` are ``None`` when the preview has no existing target
    to look up.
    """

    operation: str = "modelo.spreadsheet.push"
    profile: str
    modelo: str
    revision: str
    period: str
    year: int
    engine_version: str
    registry_sha: str
    root_folder_id: str
    dry_run: bool = False
    spreadsheet_exists: bool | None = None
    folder_id: str | None = None
    spreadsheet_id: str | None = None
    spreadsheet_url: str | None = None
    value_cells_written: int
    formula_cells_written: int
    protected_ranges_written: int
    tab_count: int
    ranges_to_clear: list[str] = []
    value_cells_changed: int | None = None
    value_cells_unchanged: int | None = None
    formula_cells_to_write: int | None = None


class ModeloSpreadsheetExportResult(OutputSchema):
    """JSON envelope for ``aeat app modelo spreadsheet export``.

    The offline counterpart of ``push``: the same export plan, materialized as
    an ``.xlsx`` workbook and published to the operator's ``--output`` file.
    ``byte_size`` and ``sha256`` describe the file that landed there.
    """

    operation: str = "modelo.spreadsheet.export"
    modelo: str
    revision: str
    period: str
    year: int
    output_path: str
    byte_size: int
    sha256: str
    tab_names: list[str]
    casilla_count: int
    prefill_relations: bool
