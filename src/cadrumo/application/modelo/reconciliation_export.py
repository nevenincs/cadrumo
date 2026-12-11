"""Export saved reconciliation history and differences through the shared workbook plan.

The workbook is read by people. Each comparison is named by its modelo, year,
period and when it was made; each verdict, evidence kind, difference and notice
is said in words in the requested language; a compared casilla is named by its
number and a receipt field by its printed name. No internal identifier,
revision, registry reference or actor token appears in a visible cell.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from ...core.hashing import canonical_json_bytes, sha256_hex
from ..storage.calc_sheets.records import (
    SheetCellAddress,
    SheetColumnWidth,
    SheetExportPlan,
    SheetFrozenView,
    SheetGuideContent,
    SheetProtectedRange,
    SheetReviewMetadata,
    SheetStyledRange,
    SheetValueCell,
    TabName,
)
from ..storage.calc_sheets.theme import StyleRole
from .reconciliation_list_operation import (
    ModeloReconciliationHistoryProjection,
    ModeloReconciliationListEntryProjection,
)
from .reconciliation_records import ModeloReconciliationDiff, ModeloReconciliationDiffKind
from .verification_report_public_facts import ModeloVerificationRegistrySnapshotProjection

_WORKBOOK_CELL_LIMIT = 250_000
_WORKBOOK_ROW_LIMIT = 10_000
_WORKBOOK_CELL_TEXT_LIMIT = 40_000
_PART_SEPARATOR = " · "


class _ReconciliationWorkbook:
    def __init__(self, label: Callable[[str], str]) -> None:
        self.label = label
        self.cells: list[SheetValueCell] = []
        self.styles: list[SheetStyledRange] = []
        self.widths: list[SheetColumnWidth] = []
        self.freezes: list[SheetFrozenView] = []
        self.protections: list[SheetProtectedRange] = []

    def table(
        self, tab: TabName, headers: Sequence[str], rows: Sequence[Sequence[str]], column_widths: Sequence[int]
    ) -> None:
        if len(rows) > _WORKBOOK_ROW_LIMIT or len(self.cells) + (len(rows) + 1) * len(headers) > _WORKBOOK_CELL_LIMIT:
            raise ValueError("reconciliation exceeds workbook limits; select one work unit")
        for row_index, values in enumerate((tuple(self.label(header) for header in headers), *rows), 1):
            for column, value in enumerate(values, 1):
                if len(value) > _WORKBOOK_CELL_TEXT_LIMIT:
                    raise ValueError("reconciliation text exceeds workbook cell limit")
                self.cells.append(
                    SheetValueCell(
                        address=SheetCellAddress.at(tab, row_index, column),
                        value=value,
                        role="source_value",
                    )
                )
        self.styles.append(
            SheetStyledRange(
                tab=tab,
                start_row=1,
                end_row=1,
                start_column=1,
                end_column=len(headers),
                role=StyleRole.HEADER,
                wrap=True,
            )
        )
        self.widths.extend(
            SheetColumnWidth(tab=tab, column=column, width=width) for column, width in enumerate(column_widths, 1)
        )
        self.freezes.append(SheetFrozenView(tab=tab, frozen_rows=1, frozen_columns=1))
        self.protections.append(
            SheetProtectedRange(
                tab=tab,
                start_row=1,
                end_row=len(rows) + 1,
                start_column=1,
                end_column=len(headers),
                description=self.label("comparison_notice"),
            )
        )


def _snapshot_columns(snapshot: ModeloVerificationRegistrySnapshotProjection | None) -> tuple[str, str, str]:
    if snapshot is None:
        return "", "", ""
    return snapshot.modelo, str(snapshot.modelo_year), snapshot.period


def _record_names(entries: tuple[ModeloReconciliationListEntryProjection, ...]) -> dict[str, str]:
    """Each comparison by what a person knows it by: modelo, year and period, and when it was made.

    Two comparisons of one return made in the same minute are told apart by
    their order, never by an identifier.
    """
    names: dict[str, str] = {}
    seen: dict[str, int] = {}
    for entry in entries:
        modelo, year, period = _snapshot_columns(entry.registry_snapshot_ref)
        when = entry.reconciled_at.strftime("%Y-%m-%d %H:%M UTC")
        name = _PART_SEPARATOR.join(part for part in (modelo, f"{year} {period}".strip(), when) if part)
        seen[name] = seen.get(name, 0) + 1
        names[entry.event_id] = name if seen[name] == 1 else f"{name} ({seen[name]})"
    return names


def _document_name(source_path: str) -> str:
    """The compared document by its file name, never by the folder it was read from."""
    return source_path.replace("\\", "/").rsplit("/", 1)[-1]


def _field_words(diff: ModeloReconciliationDiff, label: Callable[[str], str]) -> str:
    """The compared field in words: a casilla by its number, a receipt field by its printed name."""
    if diff.diff_kind is ModeloReconciliationDiffKind.CASILLA:
        return f"{label('casilla')} {diff.field_name}"
    return label(f"field:{diff.field_name}")


def _keyed_words(label: Callable[[str], str], key: str, fallback: str) -> str:
    try:
        return label(key)
    except KeyError:
        return label(fallback)


def _reconciliation_rows(
    projection: ModeloReconciliationHistoryProjection, label: Callable[[str], str]
) -> tuple[list[tuple[str, ...]], list[tuple[str, ...]], list[tuple[str, ...]]]:
    records: list[tuple[str, ...]] = []
    differences: list[tuple[str, ...]] = []
    advisories: list[tuple[str, ...]] = []
    names = _record_names(projection.reconciliations)
    for entry in projection.reconciliations:
        if entry.diff_count != len(entry.diffs) or entry.advisory_count != len(entry.advisories):
            raise ValueError("reconciliation detail is incomplete; export cannot discard findings")
        modelo, year, period = _snapshot_columns(entry.registry_snapshot_ref)
        record = names[entry.event_id]
        records.append(
            (
                record,
                entry.reconciled_at.strftime("%Y-%m-%d %H:%M UTC"),
                modelo,
                year,
                period,
                label(f"verdict_{entry.verdict.value}"),
                label(f"evidence_kind_{entry.source_kind.value}"),
                _document_name(entry.source_path),
                str(entry.diff_count),
                str(entry.advisory_count),
            )
        )
        differences.extend(
            (
                record,
                label(f"difference_kind_{diff.diff_kind.value}"),
                _field_words(diff, label),
                diff.work_unit_value,
                diff.evidence_value,
                _keyed_words(label, f"reason_{diff.kind}", "reason_other"),
            )
            for diff in entry.diffs
        )
        advisories.extend(
            (record, _keyed_words(label, f"advisory_{advisory.code}", "advisory_other"))
            for advisory in entry.advisories
        )
    return records, differences, advisories


def build_modelo_reconciliation_export_plan(
    projection: ModeloReconciliationHistoryProjection,
    *,
    publication_id: UUID,
    exported_at: datetime,
    label: Callable[[str], str],
) -> SheetExportPlan[SheetReviewMetadata]:
    """Render only persisted differences, references and advisories, with literal values.

    The caller obtains this exact-profile projection through the registered read
    operation and owns destination admission. No evidence file, present-day
    registry, ledger or remote service is consulted to rebuild old comparisons.
    Empty value strings remain missing rather than being translated to zero.
    """
    # Revalidate even when a caller used model_copy to construct a result.
    projection = ModeloReconciliationHistoryProjection.model_validate_json(projection.model_dump_json())
    layout = _ReconciliationWorkbook(label)

    records, differences, advisories = _reconciliation_rows(projection, label)
    layout.table(
        TabName.FORM,
        (
            "record",
            "date",
            "modelo",
            "year",
            "period",
            "verdict",
            "evidence_kind",
            "evidence_document",
            "difference_count",
            "advisory_count",
        ),
        records,
        column_widths=(40, 22, 12, 10, 10, 26, 24, 32, 16, 16),
    )
    layout.table(
        TabName.DETALLE,
        ("record", "difference_kind", "field", "saved_value", "evidence_value", "difference_reason"),
        differences,
        column_widths=(40, 24, 30, 22, 22, 60),
    )
    layout.table(
        TabName.EVIDENCIA,
        ("record", "advisory"),
        advisories,
        column_widths=(40, 90),
    )
    return SheetExportPlan[SheetReviewMetadata](
        metadata=SheetReviewMetadata(
            kind="reconciliation",
            snapshot_digest=sha256_hex(canonical_json_bytes(projection.model_dump(mode="json"))),
            publication_id=publication_id,
            title=label("title"),
            exported_at=exported_at,
        ),
        human_presentation=True,
        tabs=(TabName.FORM, TabName.DETALLE, TabName.EVIDENCIA, TabName.GUIDE),
        value_cells=tuple(layout.cells),
        styled_ranges=tuple(layout.styles),
        column_widths=tuple(layout.widths),
        frozen_views=tuple(layout.freezes),
        protected_ranges=tuple(layout.protections),
        guide=SheetGuideContent(title=label("title"), paragraphs=(label("comparison_notice"),)),
    )
