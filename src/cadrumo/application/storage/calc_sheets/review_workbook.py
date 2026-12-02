"""Project a sealed local review baseline through the canonical workbook plan.

The review is read by people. Every heading and every stored token is said in the person's
language through the locale catalogue; a casilla is named by the number the
form prints and the label the workbench serves, in the form's own order and
under the heading of the part that prints it, as the calculation report names
it; a working figure the form does not print goes by its label alone; a
movement by its date and
description; a linked invoice by its number and counterparty; an attached
document by the movement it belongs to. The workbook carries no internal
identifier, digest, revision or schema field: the saved snapshot keeps those,
and the operation's receipt reports them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.schema_surfaces import CasillaDefinition
from ....domain.invoices.models import Invoice
from ....domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow
from ...export.review_snapshot import (
    CalculationReviewSelection,
    ReviewAmount,
    ReviewFinding,
    ReviewSnapshot,
    ReviewSourceKind,
)
from ...export.review_snapshot_loader import CALCULATION_NOTE_FINDING_PREFIX
from ...modelo.calculation_report_form import report_form_reading
from ...modelo.calculation_summary_presentation import exported_at_words
from ...modelo.edit_value_grammar import ratio_unit
from ...modelo.value_presentation import ValuePresentationKind, percentage_figure, value_presentation_kind
from ...modelo.work_form_wording import modelo_title
from .form_workbook import add_saved_review_form
from .number_formats import NumericFormatKind, date_format, numeric_format, percent_format
from .records import (
    SheetAutoFilter,
    SheetCellAddress,
    SheetColumnWidth,
    SheetExportPlan,
    SheetFrozenView,
    SheetGuideContent,
    SheetNumberFormat,
    SheetReviewMetadata,
    SheetStyledRange,
    SheetValueCell,
    TabName,
)
from .review_labels import review_value_word_key
from .review_workbook_overview import append_calculation_overview, review_period_words
from .theme import StyleRole
from .workbook_cells import SheetCellValue

_MAX_ROWS = 10_000
_MAX_CELLS = 250_000
_MAX_CELL_TEXT = 40_000
_HEADER_ROW = 4
_FIRST_ROW = 5
_REVIEW_ROWS = 30
_SPREADSHEET_EPOCH: Final = date(1899, 12, 30)
_REVIEW_FINDING_PREFIX: Final = "review."
_PART_SEPARATOR: Final = " · "
_BYTES_PER_KILOBYTE: Final = 1024

#: The Detalle tab's columns in order: the ledger grid's facts a review needs, worded.
_LEDGER_HEADERS: Final[tuple[str, ...]] = (
    "booked_date",
    "value_date",
    "description",
    "counterparty",
    "counterparty_country",
    "direction",
    "amount",
    "currency",
    "eur_value",
    "fx_rate",
    "classification",
    "business_pct",
    "category",
    "irpf_category",
    "iva_category",
    "taxable_base",
    "iva_rate",
    "iva_amount",
    "recargo_amount",
    "deduction_fact_kind",
    "linked_invoice",
    "documents",
    "results",
    "lifecycle_state",
)
_LEDGER_COLUMN: Final[dict[str, int]] = {header: index for index, header in enumerate(_LEDGER_HEADERS, 1)}
#: The Cálculos tab's columns; ``row`` appears only when a saved figure belongs to a row of a repeating group.
_RESULT_HEADERS: Final[tuple[str, ...]] = (
    "section",
    "casilla",
    "concept",
    "row",
    "result_amount",
    "source_kind",
    "calculation_note",
)

type ReviewLabelResolver = Callable[[str], str]


def _column_width(header: str) -> int:
    if header in {"casilla", "currency", "row", "documents", "size_kb", "counterparty_country"}:
        return 14
    if header in {"booked_date", "value_date", "review_date"}:
        return 16
    if header in {"finding", "scenario", "description", "calculation_note", "concept", "movement"}:
        return 60
    if header in {"section", "value", "result_amount", "results", "evidence", "reference"}:
        return 38
    return 26


type _CellFormat = tuple[NumericFormatKind, str]


def _cell_format(unit: str, currency: str | None) -> _CellFormat:
    return numeric_format(unit, currency=currency) or ("decimal", "#,##0.############")


def _serial_date(value: str | None) -> Decimal | None:
    """A stored ISO date as the spreadsheet's day number, so the cell is a real date."""
    if value is None:
        return None
    return Decimal((date.fromisoformat(value) - _SPREADSHEET_EPOCH).days)


class _ReviewLayout:
    """Collect typed presentation facets, with no source reads or calculations."""

    def __init__(self, label: ReviewLabelResolver, language: OutputLanguage) -> None:
        self.label = label
        self.date_pattern = date_format(language)
        self.cells: list[SheetValueCell] = []
        self.styles: list[SheetStyledRange] = []
        self.widths: list[SheetColumnWidth] = []
        self.freezes: list[SheetFrozenView] = []
        self.filters: list[SheetAutoFilter] = []
        self.formats: list[SheetNumberFormat] = []
        self.tabs: list[TabName] = []

    def word(self, family: str, token: str | None) -> str | None:
        """Say a stored token in the review's language; an absent token stays absent."""
        if token is None or not token.strip():
            return None
        return self.label(review_value_word_key(family, token))

    def row(self, tab: TabName, row: int, values: Sequence[SheetCellValue]) -> None:
        if row > _MAX_ROWS or len(self.cells) + len(values) > _MAX_CELLS:
            raise ValueError("review exceeds workbook output limits; select a smaller snapshot")
        for column, value in enumerate(values, 1):
            # A value the calculation did not keep is a blank cell, as in every export.
            if isinstance(value, str) and len(value) > _MAX_CELL_TEXT:
                raise ValueError("review text exceeds workbook cell limit")
            if isinstance(value, Decimal) and not value.is_finite():
                raise ValueError("review numeric value must be finite")
            self.cells.append(
                SheetValueCell(address=SheetCellAddress.at(tab, row, column), value=value, role="metadata")
            )

    def style(
        self, tab: TabName, first: int, last: int, columns: int, role: StyleRole, *, start_column: int = 1
    ) -> None:
        self.styles.append(
            SheetStyledRange(
                tab=tab,
                start_row=first,
                end_row=last,
                start_column=start_column,
                end_column=columns,
                role=role,
                wrap=True,
            )
        )

    def table(
        self,
        tab: TabName,
        title: str,
        notice: str,
        headers: tuple[str, ...],
        rows: Sequence[Sequence[SheetCellValue]],
    ) -> None:
        projected_cells = len(self.cells) + 4 + len(headers) + len(rows) * len(headers)
        if _HEADER_ROW + len(rows) > _MAX_ROWS or projected_cells > _MAX_CELLS:
            raise ValueError("review exceeds workbook output limits; select a smaller snapshot")
        self.tabs.append(tab)
        self.row(tab, 1, (self.label(title),))
        notice_text = self.label(notice)
        if not rows:
            notice_text += "\n" + self.label("no_captured_rows")
        self.row(tab, 2, (notice_text,))
        self.row(tab, 3, (self.label("overview_hint"),))
        self.row(tab, _HEADER_ROW, tuple(self.label(header) for header in headers))
        for index, values in enumerate(rows, _FIRST_ROW):
            if len(values) != len(headers):
                raise ValueError("review table row does not match its header")
            self.row(tab, index, values)
        end = max(_HEADER_ROW, _HEADER_ROW + len(rows))
        self.style(tab, 1, 1, len(headers), StyleRole.TITLE)
        self.style(tab, 2, 3, len(headers), StyleRole.BODY)
        self.style(tab, _HEADER_ROW, _HEADER_ROW, len(headers), StyleRole.HEADER)
        self._style_table_rows(tab, end, headers, rows)
        self.widths.extend(
            SheetColumnWidth(tab=tab, column=column, width=_column_width(header))
            for column, header in enumerate(headers, 1)
        )
        self.freezes.append(SheetFrozenView(tab=tab, frozen_rows=_HEADER_ROW, frozen_columns=1))
        self.filters.append(
            SheetAutoFilter(tab=tab, start_row=_HEADER_ROW, end_row=end, start_column=1, end_column=len(headers))
        )

    def _style_table_rows(
        self, tab: TabName, end: int, headers: tuple[str, ...], rows: Sequence[Sequence[SheetCellValue]]
    ) -> None:
        if rows:
            self.style(tab, _FIRST_ROW, end, len(headers), StyleRole.BODY)
            for column, header in enumerate(headers, 1):
                if header == "casilla":
                    self.style(tab, _FIRST_ROW, end, column, StyleRole.CASILLA, start_column=column)

    def numeric(
        self,
        tab: TabName,
        row: int,
        column: int,
        value: Decimal | None,
        *,
        unit: str = "decimal",
        currency: str | None = None,
    ) -> None:
        if value is not None:
            self.formatted(tab, row, column, _cell_format(unit, currency))

    def formatted(self, tab: TabName, row: int, column: int, cell_format: _CellFormat) -> None:
        data_type, pattern = cell_format
        self.formats.append(
            SheetNumberFormat(address=SheetCellAddress.at(tab, row, column), data_type=data_type, pattern=pattern)
        )

    def date(self, tab: TabName, row: int, column: int, value: Decimal | None) -> None:
        if value is not None:
            self.formats.append(
                SheetNumberFormat(
                    address=SheetCellAddress.at(tab, row, column), data_type="date", pattern=self.date_pattern
                )
            )


@dataclass(frozen=True, slots=True)
class _CasillaName:
    """How the review names one casilla: as the calculation report does, from the saved form's registry."""

    #: The number the form prints, or empty for a working figure the form does not print.
    number: str
    concept: str | None
    section: str | None
    #: Printed boxes in the form's order first, then the rest in registry order.
    order: tuple[int, int]
    definition: CasillaDefinition | None
    #: The figure the official design fixes for the box, such as a printed tipo.
    design_value: Decimal | None


class _Names:
    """How the review names a casilla, a movement and an invoice, from captured facts only."""

    def __init__(
        self,
        snapshot: ReviewSnapshot,
        layout: _ReviewLayout,
        invoice_names: Mapping[str, str],
        language: OutputLanguage,
    ) -> None:
        self._label = layout.label
        self._casillas = _casilla_names(snapshot, language)
        self._invoices = invoice_names
        self._movements = {row.transaction_id: row for row in snapshot.ledger_rows}

    def name(self, casilla_id: str) -> _CasillaName:
        known = self._casillas.get(casilla_id)
        if known is not None:
            return known
        # Without a saved form only an id that is itself a box number names a printed box.
        number = casilla_id if casilla_id.isdigit() else ""
        return _CasillaName(number, None, None, (1, 0), None, None)

    def casilla(self, casilla_id: str) -> str:
        """A casilla in a sentence: ``Casilla 27``, or a working figure by its label."""
        name = self.name(casilla_id)
        if name.number:
            return f"{self._label('casilla')} {name.number}"
        return name.concept or f"{self._label('casilla')} {self._label('unnumbered')}"

    def movement(self, transaction_id: str) -> str | None:
        row = self._movements.get(transaction_id)
        if row is None:
            return None
        parts = (row.value_date or row.booked_date, row.description, row.counterparty or "")
        return _PART_SEPARATOR.join(part for part in parts if part)

    def invoice(self, invoice_id: str | None) -> str | None:
        if invoice_id is None:
            return None
        return self._invoices.get(invoice_id) or self._label("linked_invoice_unnamed")


def _casilla_names(snapshot: ReviewSnapshot, language: OutputLanguage) -> dict[str, _CasillaName]:
    """Each casilla's printed number, served label, form part and design figure, read as the report reads them.

    The saved form keeps the registry the calculation used; its layout gives the
    printed numbers, the order and the part headings, and the catalogue gives
    the label in ``language``. A label the catalogue lacks falls back to the
    wording the form saved.
    """
    saved = snapshot.saved_form
    if saved is None:
        return {}
    registry = saved.rendering.registry_snapshot
    layouts = registry.revision.form_layouts
    form = report_form_reading(
        registry,
        layouts[0] if len(layouts) == 1 else None,
        language=language,
        ejercicio=registry.filing_year,
    )
    wording = {item.key: item.text for item in saved.rendering.labels}
    names: dict[str, _CasillaName] = {}
    for index, casilla in enumerate(registry.revision.casillas):
        placement = form.placements.get(casilla.id)
        names[str(casilla.id)] = _CasillaName(
            number=form.printed_numbers.get(casilla.id, ""),
            concept=form.labels.get(casilla.id)
            or next((wording[key] for key in casilla.localization_keys if key in wording), None),
            section=form.off_form_heading if placement is None else placement.section_heading,
            order=(1, index) if placement is None else (0, placement.position),
            definition=casilla,
            design_value=form.design_values.get(casilla.id),
        )
    return names


def review_invoice_name(invoice: Invoice) -> str:
    """An invoice by its human identity: series and number, counterparty and issue date."""
    series = invoice.series
    number = (
        f"{series} {invoice.invoice_number}"
        if series is not None and not invoice.invoice_number.startswith(series)
        else invoice.invoice_number
    )
    return _PART_SEPARATOR.join((number, invoice.counterparty_name, invoice.issued_at.isoformat()))


def build_review_workbook(
    snapshot: ReviewSnapshot,
    *,
    publication_id: UUID,
    exported_at: datetime,
    label: ReviewLabelResolver,
    language: OutputLanguage,
    invoice_names: Mapping[str, str] | None = None,
) -> SheetExportPlan[SheetReviewMetadata]:
    """Render captured facts only; labels are supplied by the localized caller.

    Calculation rows retain snapshot order. A ledger review carries no calculation
    claim or casilla. A movement names the casillas it feeds only through the
    explicit contributions captured with the calculation, never by period
    proximity. The workbook holds the saved figures, not formulas: a formula
    would recompute a box rather than show the figure the calculation saved,
    which can be the filer's own value or the one the official design fixes.
    ``invoice_names`` names each linked invoice by its number and counterparty,
    keyed by the invoice the movement links; an invoice it does not name is
    said to be linked without a number. ``language`` is the language ``label``
    speaks; casilla labels, part headings and rates are read in it.
    """
    if (
        max(
            len(snapshot.amounts),
            len(snapshot.ledger_rows),
            len(snapshot.contributions),
            len(snapshot.evidence),
            len(snapshot.findings),
        )
        > _MAX_ROWS - _HEADER_ROW
    ):
        raise ValueError("review exceeds workbook output limits; select a smaller snapshot")
    layout = _ReviewLayout(label, language)
    names = _Names(snapshot, layout, invoice_names or {}, language)
    selection = snapshot.selection
    _render_overview(snapshot, exported_at, layout, names, language)
    _render_results(snapshot, layout, names, language)
    _render_ledger_table(snapshot, layout, names)
    _render_support_tables(snapshot, layout, names)
    plan = SheetExportPlan[SheetReviewMetadata](
        metadata=SheetReviewMetadata(
            kind=selection.kind,
            snapshot_digest=snapshot.snapshot_digest,
            publication_id=publication_id,
            title=(
                _PART_SEPARATOR.join(
                    (
                        modelo_title(selection.modelo, language),
                        review_period_words(selection, language),
                        label("calculation_state_" + snapshot.calculation_lifecycle.state.value)
                        if snapshot.calculation_lifecycle
                        else label("not_captured"),
                    )
                )
                if isinstance(selection, CalculationReviewSelection)
                else label("ledger")
            ),
            exported_at=exported_at,
        ),
        tabs=tuple(layout.tabs),
        value_cells=tuple(layout.cells),
        number_formats=tuple(layout.formats),
        styled_ranges=tuple(layout.styles),
        column_widths=tuple(layout.widths),
        frozen_views=tuple(layout.freezes),
        auto_filters=tuple(layout.filters),
        guide=SheetGuideContent(title=label("overview"), paragraphs=(label("baseline_notice"),)),
    )
    return add_saved_review_form(plan, snapshot.saved_form) if snapshot.saved_form is not None else plan


def _render_overview(
    snapshot: ReviewSnapshot, exported_at: datetime, layout: _ReviewLayout, names: _Names, language: OutputLanguage
) -> None:
    label = layout.label
    selection = snapshot.selection
    overview: list[tuple[SheetCellValue, ...]] = [
        (label("exported_at"), exported_at_words(exported_at, language)),
        (label("evidence_scope"), label("index_only_notice")),
        (label("missing_data"), label("not_captured_notice")),
    ]
    if isinstance(selection, CalculationReviewSelection):
        append_calculation_overview(overview, snapshot, selection, label, language)
    else:
        overview.append((label("scope"), label("ledger_scope_notice")))
    overview.extend((label("finding"), _finding_words(item, label, names)) for item in snapshot.findings)
    overview.extend(
        (label(key), Decimal(count))
        for key, count in (
            ("result_count", len(snapshot.amounts) + len(snapshot.text_values)),
            ("ledger_row_count", len(snapshot.ledger_rows)),
            ("evidence_count", len(snapshot.evidence)),
            ("finding_count", len(snapshot.findings)),
        )
    )
    layout.table(TabName.GUIDE, "overview", "baseline_notice", ("field", "value"), overview)
    layout.widths[-1] = SheetColumnWidth(tab=TabName.GUIDE, column=2, width=90)
    layout.style(TabName.GUIDE, _FIRST_ROW, _FIRST_ROW + 1, 2, StyleRole.SECTION_BANNER)


def _finding_words(finding: ReviewFinding, label: ReviewLabelResolver, names: _Names) -> str:
    """Say one review finding in words; a note that names a casilla says which."""
    code = finding.code
    if code.startswith(CALCULATION_NOTE_FINDING_PREFIX):
        key = "note_" + code.removeprefix(CALCULATION_NOTE_FINDING_PREFIX)
        try:
            words = label(key)
        except KeyError:
            words = label("finding_other")
        return _PART_SEPARATOR.join((names.casilla(finding.related_ids[0]), words)) if finding.related_ids else words
    try:
        return label("finding_" + code.removeprefix(_REVIEW_FINDING_PREFIX))
    except KeyError:
        return label("finding_other")


def _calculation_notes_by_casilla(snapshot: ReviewSnapshot, label: ReviewLabelResolver) -> dict[str, str]:
    """The words of each note that withholds a saved box from filing, by the box it names."""
    notes: dict[str, list[str]] = {}
    for finding in snapshot.findings:
        if not finding.code.startswith(CALCULATION_NOTE_FINDING_PREFIX) or not finding.related_ids:
            continue
        words = label("note_" + finding.code.removeprefix(CALCULATION_NOTE_FINDING_PREFIX))
        kept = notes.setdefault(finding.related_ids[0], [])
        if words not in kept:
            kept.append(words)
    return {casilla_id: "\n".join(words) for casilla_id, words in notes.items()}


def _source_kinds(snapshot: ReviewSnapshot, layout: _ReviewLayout, contribution_ids: Sequence[str]) -> str:
    kinds = {
        item.contribution_id: item.kind
        for item in snapshot.contributions
        if item.kind is not ReviewSourceKind.UNAVAILABLE
    }
    words = dict.fromkeys(layout.label("source_kind_" + kinds[key].value) for key in contribution_ids if key in kinds)
    return "\n".join(words)


def _result_value(
    value: Decimal | str, name: _CasillaName, currency: str | None
) -> tuple[SheetCellValue, _CellFormat | None]:
    """A saved figure as a number a reader can add up, and the format it shows in.

    Money, counts, plain decimals and rates are all numbers. A rate whose unit
    the registry declares holds its fraction and shows the percentage the
    report writes, with the same decimals, such as ``21 %`` or ``1,4 %``. A
    text value stays as stored. A box whose figure the official design fixes
    shows the design's figure, as the report does.
    """
    shown: Decimal | str = name.design_value if name.design_value is not None else value
    if isinstance(shown, str):
        return shown, None
    definition = name.definition
    if definition is None:
        return shown, _cell_format("decimal", currency)
    if value_presentation_kind(definition.data_type) is ValuePresentationKind.RATIO:
        maximum = None if definition.constraints is None else definition.constraints.max_value
        figure = percentage_figure(shown, ratio_unit(definition.data_type, maximum))
        if figure is not None:
            exponent = figure.as_tuple().exponent
            places = -exponent if isinstance(exponent, int) and exponent < 0 else 0
            return figure.scaleb(-2), ("percentage", percent_format(places))
    return shown, _cell_format(definition.data_type, currency)


def _render_results(snapshot: ReviewSnapshot, layout: _ReviewLayout, names: _Names, language: OutputLanguage) -> None:
    label = layout.label
    if not isinstance(snapshot.selection, CalculationReviewSelection):
        return
    notes = _calculation_notes_by_casilla(snapshot, label)
    entries = (*snapshot.amounts, *snapshot.text_values)
    # A row number says which row of a repeating group a figure fills; a return without one has no such column.
    headers = (
        _RESULT_HEADERS
        if any(isinstance(item, ReviewAmount) and item.row_id is not None for item in entries)
        else tuple(header for header in _RESULT_HEADERS if header != "row")
    )
    value_column = headers.index("result_amount") + 1
    items: list[tuple[tuple[int, int, int], tuple[SheetCellValue, ...], _CellFormat | None]] = []
    for index, item in enumerate(entries):
        casilla_id = str(item.casilla_id)
        name = names.name(casilla_id)
        amount = item if isinstance(item, ReviewAmount) else None
        cell, cell_format = _result_value(item.value, name, (amount.currency if amount is not None else None) or "EUR")
        cells: dict[str, SheetCellValue] = {
            "section": name.section or "",
            "casilla": name.number,
            "concept": name.concept or ("" if name.number else names.casilla(casilla_id)),
            "row": _row_number(amount),
            "result_amount": cell,
            "source_kind": _source_kinds(snapshot, layout, item.contribution_ids),
            "calculation_note": notes.get(casilla_id, ""),
        }
        items.append(((*name.order, index), tuple(cells[header] for header in headers), cell_format))
    items.sort(key=lambda entry: entry[0])
    layout.table(TabName.CALCULOS, "results", "baseline_notice", headers, [entry[1] for entry in items])
    for row, (_order, cells_in_row, cell_format) in enumerate(items, _FIRST_ROW):
        if isinstance(cells_in_row[value_column - 1], Decimal) and cell_format is not None:
            layout.formatted(TabName.CALCULOS, row, value_column, cell_format)
    if items:
        layout.style(
            TabName.CALCULOS,
            _FIRST_ROW,
            _HEADER_ROW + len(items),
            value_column,
            StyleRole.COMPUTED,
            start_column=value_column,
        )


def _row_number(amount: ReviewAmount | None) -> SheetCellValue:
    """Which row of its repeating group a saved figure fills; the calculation counts rows from one, as the form does."""
    if amount is None or amount.row_id is None:
        return None
    return Decimal(int(amount.row_id))


def _results_by_movement(snapshot: ReviewSnapshot, names: _Names) -> dict[str, list[str]]:
    """The casillas each movement feeds, through the contributions captured with the calculation."""
    casillas_by_contribution: dict[str, list[str]] = {}
    for amount in (*snapshot.amounts, *snapshot.text_values):
        for key in amount.contribution_ids:
            casillas_by_contribution.setdefault(key, []).append(names.casilla(str(amount.casilla_id)))
    fed: dict[str, list[str]] = {}
    for source in snapshot.contributions:
        if source.kind is ReviewSourceKind.LEDGER_ROW:
            fed.setdefault(source.source_id, []).extend(casillas_by_contribution.get(source.contribution_id, ()))
    return {key: list(dict.fromkeys(values)) for key, values in fed.items()}


def _document_count(row: LedgerEvidenceRow) -> Decimal:
    documents = {*row.attachment_ids, *row.document_link_ids}
    if row.purchase_invoice_evidence_id is not None:
        documents.add(row.purchase_invoice_evidence_id)
    return Decimal(len(documents))


def _render_ledger_table(snapshot: ReviewSnapshot, layout: _ReviewLayout, names: _Names) -> None:
    label = layout.label
    results = _results_by_movement(snapshot, names)
    rows: list[tuple[SheetCellValue, ...]] = []
    for index, row in enumerate(snapshot.ledger_rows, _FIRST_ROW):
        cells: dict[str, SheetCellValue] = {
            "booked_date": _serial_date(row.booked_date),
            "value_date": _serial_date(row.value_date),
            "description": row.description,
            "counterparty": row.counterparty,
            "counterparty_country": row.counterparty_country or "",
            "direction": layout.word("direction", row.direction),
            "amount": row.amount,
            "currency": row.currency,
            "eur_value": row.value_in_eur,
            "fx_rate": row.fx_rate,
            "classification": layout.word("classification", row.business_classification),
            "business_pct": row.business_pct,
            "category": layout.word("category", row.category_id) or "",
            "irpf_category": layout.word("irpf_category", row.irpf_category) or "",
            "iva_category": layout.word("iva_category", row.iva_category) or "",
            "taxable_base": row.taxable_base,
            "iva_rate": row.iva_rate,
            "iva_amount": row.iva_amount,
            "recargo_amount": row.recargo_amount,
            "deduction_fact_kind": layout.word("deduction_fact_kind", row.deduction_fact_kind) or "",
            "linked_invoice": names.invoice(row.invoice_id) or "",
            "documents": _document_count(row),
            "results": "\n".join(results.get(row.transaction_id, ())) or label("unattributed"),
            "lifecycle_state": layout.word("lifecycle", row.lifecycle_state),
        }
        rows.append(tuple(cells[header] for header in _LEDGER_HEADERS))
        _format_ledger_row(layout, index, row)
    layout.table(TabName.DETALLE, "ledger", "movements_notice", _LEDGER_HEADERS, rows)


def _evidence_movements(snapshot: ReviewSnapshot, names: _Names) -> dict[str, list[str]]:
    """The movements each attached document belongs to, by the documents each movement names."""
    movements: dict[str, list[str]] = {}
    for row in snapshot.ledger_rows:
        described = names.movement(row.transaction_id)
        if described is None:
            continue
        for key in (*row.attachment_ids, *row.document_link_ids, row.purchase_invoice_evidence_id):
            if key is not None:
                movements.setdefault(key, []).append(described)
    return {key: list(dict.fromkeys(values)) for key, values in movements.items()}


def _media_word(media_type: str | None) -> str:
    """A document's kind as its format's short name: ``application/pdf`` is PDF."""
    if media_type is None:
        return ""
    return media_type.rsplit("/", 1)[-1].split("+", 1)[0].upper()


def _render_support_tables(snapshot: ReviewSnapshot, layout: _ReviewLayout, names: _Names) -> None:
    label = layout.label
    amounts_by_contribution: dict[str, list[str]] = {}
    for amount in (*snapshot.amounts, *snapshot.text_values):
        for key in amount.contribution_ids:
            amounts_by_contribution.setdefault(key, []).append(names.casilla(str(amount.casilla_id)))
    layout.table(
        TabName.PROVENANCE,
        "sources",
        "attribution_notice",
        ("results", "source_kind", "movement", "documents"),
        [
            (
                "\n".join(dict.fromkeys(amounts_by_contribution.get(item.contribution_id, ())))
                or label("unattributed"),
                label("source_kind_" + item.kind.value),
                (names.movement(item.source_id) or "")
                if item.kind is ReviewSourceKind.LEDGER_ROW
                else label("not_ledger_source"),
                Decimal(len(item.evidence_ids)),
            )
            # A figure whose source the calculation did not keep has nothing to show here.
            for item in snapshot.contributions
            if item.kind is not ReviewSourceKind.UNAVAILABLE
        ],
    )
    movements = _evidence_movements(snapshot, names)
    layout.table(
        TabName.EVIDENCIA,
        "evidence",
        "index_only_notice",
        ("document", "movement", "media_type", "size_kb", "availability"),
        [
            (
                f"{label('document')} {position}",
                "\n".join(movements.get(item.evidence_id, ())) or label("unattributed"),
                _media_word(item.media_type),
                (Decimal(item.byte_length) / _BYTES_PER_KILOBYTE).quantize(Decimal(1))
                if item.byte_length is not None
                else "",
                label("evidence_" + item.disposition.value),
            )
            for position, item in enumerate(snapshot.evidence, 1)
        ],
    )
    layout.table(
        TabName.ENTRADAS,
        "review",
        "external_notes_notice",
        (
            "reference",
            "finding",
            "scenario",
            "reviewer",
            "review_date",
            "review_status",
        ),
        [(None,) * 6 for _ in range(_REVIEW_ROWS)],
    )
    layout.style(TabName.ENTRADAS, _FIRST_ROW, _HEADER_ROW + _REVIEW_ROWS, 6, StyleRole.INPUT)


def _format_ledger_row(layout: _ReviewLayout, index: int, row: LedgerEvidenceRow) -> None:
    for header, value in (("booked_date", row.booked_date), ("value_date", row.value_date)):
        layout.date(TabName.DETALLE, index, _LEDGER_COLUMN[header], _serial_date(value))
    for header, value, unit, currency in (
        ("amount", row.amount, "money", row.currency),
        ("eur_value", row.value_in_eur, "money", "EUR"),
        ("taxable_base", row.taxable_base, "money", row.currency),
        ("iva_amount", row.iva_amount, "money", row.currency),
        ("recargo_amount", row.recargo_amount, "money", row.currency),
        ("fx_rate", row.fx_rate, "decimal", None),
        ("business_pct", row.business_pct, "percentage", None),
        ("iva_rate", row.iva_rate, "percentage", None),
    ):
        layout.numeric(TabName.DETALLE, index, _LEDGER_COLUMN[header], value, unit=unit, currency=currency)
