"""Project a sealed local review baseline through the canonical workbook plan.

The review is read by people: the person and anyone they give it to, such as
their gestor. Every heading and every stored token is said in the person's
language through the locale catalogue; a casilla is named by its printed number
and, where the saved form kept it, its concept; a movement by its date and
description; a linked invoice by its number and counterparty; an attached
document by the movement it belongs to. The workbook carries no internal
identifier, digest, revision or schema field: the saved snapshot keeps those,
and the operation's receipt reports them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from ....core.casilla_id import CasillaId
from ....domain.invoices.models import Invoice
from ....domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow
from ...export.review_snapshot import (
    CalculationReviewSelection,
    ReviewFinding,
    ReviewSnapshot,
    ReviewSourceKind,
)
from ...export.review_snapshot_loader import CALCULATION_NOTE_FINDING_PREFIX
from .form_workbook import add_saved_review_form
from .number_formats import DATE_FORMAT, numeric_format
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
from .review_workbook_overview import append_calculation_overview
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
_RESULT_HEADERS: Final[tuple[str, ...]] = (
    "casilla",
    "concept",
    "row",
    "value",
    "exact_value",
    "currency",
    "source_kind",
    "calculation_note",
)
_RESULT_VALUE_COLUMN: Final = _RESULT_HEADERS.index("value") + 1

type ReviewLabelResolver = Callable[[str], str]


def _column_width(header: str) -> int:
    if header in {"casilla", "currency", "row", "documents", "size_kb", "counterparty_country"}:
        return 14
    if header in {"booked_date", "value_date", "review_date"}:
        return 16
    if header in {"finding", "scenario", "description", "calculation_note", "concept", "movement"}:
        return 60
    if header in {"value", "results", "evidence", "reference"}:
        return 38
    return 26


def _serial_date(value: str | None) -> Decimal | None:
    """A stored ISO date as the spreadsheet's day number, so the cell is a real date."""
    if value is None:
        return None
    return Decimal((date.fromisoformat(value) - _SPREADSHEET_EPOCH).days)


class _ReviewLayout:
    """Collect typed presentation facets, with no source reads or calculations."""

    def __init__(self, label: ReviewLabelResolver) -> None:
        self.label = label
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
            if value is None and tab is not TabName.ENTRADAS:
                value = self.label("not_captured")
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
            data_type, pattern = numeric_format(unit, currency=currency) or ("decimal", "#,##0.############")
            self.formats.append(
                SheetNumberFormat(
                    address=SheetCellAddress.at(tab, row, column),
                    data_type=data_type,
                    pattern=pattern,
                )
            )

    def date(self, tab: TabName, row: int, column: int, value: Decimal | None) -> None:
        if value is not None:
            self.formats.append(
                SheetNumberFormat(address=SheetCellAddress.at(tab, row, column), data_type="date", pattern=DATE_FORMAT)
            )


class _Names:
    """How the review names a casilla, a movement and an invoice, from captured facts only."""

    def __init__(self, snapshot: ReviewSnapshot, layout: _ReviewLayout, invoice_names: Mapping[str, str]) -> None:
        self._label = layout.label
        self._casillas = _casilla_names(snapshot)
        self._invoices = invoice_names
        self._movements = {row.transaction_id: row for row in snapshot.ledger_rows}

    def casilla_number(self, casilla_id: str) -> str:
        return self._casillas.get(casilla_id, (casilla_id, ""))[0]

    def casilla_concept(self, casilla_id: str) -> str | None:
        concept = self._casillas.get(casilla_id, ("", ""))[1]
        return concept or None

    def casilla(self, casilla_id: str) -> str:
        return f"{self._label('casilla')} {self.casilla_number(casilla_id)}"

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


def _casilla_names(snapshot: ReviewSnapshot) -> dict[str, tuple[str, str]]:
    """Each casilla's printed number and saved concept, as the saved form captured them."""
    saved = snapshot.saved_form
    if saved is None:
        return {}
    wording = {item.key: item.text for item in saved.rendering.labels}
    return {
        str(casilla.id): (
            casilla.number,
            next((wording[key] for key in casilla.localization_keys if key in wording), ""),
        )
        for casilla in saved.rendering.registry_snapshot.revision.casillas
    }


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
    invoice_names: Mapping[str, str] | None = None,
) -> SheetExportPlan[SheetReviewMetadata]:
    """Render captured facts only; labels are supplied by the localized caller.

    Calculation rows retain snapshot order. A ledger review carries no calculation
    claim or casilla. A movement names the casillas it feeds only through the
    explicit contributions captured with the calculation, never by period
    proximity. No live formulas or external acquisition are generated.
    ``invoice_names`` names each linked invoice by its number and counterparty,
    keyed by the invoice the movement links; an invoice it does not name is
    said to be linked without a number.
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
    layout = _ReviewLayout(label)
    names = _Names(snapshot, layout, invoice_names or {})
    selection = snapshot.selection
    _render_overview(snapshot, exported_at, layout, names)
    _render_results(snapshot, layout, names)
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
                        f"{label('modelo')} {selection.modelo}",
                        f"{selection.filing_year} {selection.period}",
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


def _render_overview(snapshot: ReviewSnapshot, exported_at: datetime, layout: _ReviewLayout, names: _Names) -> None:
    label = layout.label
    selection = snapshot.selection
    overview: list[tuple[SheetCellValue, ...]] = [
        (label("review_quality"), label("status_" + snapshot.status.value)),
        (label("exported_at"), f"{exported_at:%Y-%m-%d %H:%M} UTC"),
        (label("evidence_scope"), label("index_only_notice")),
        (label("numeric_notice"), label("exact_decimal_notice")),
        (label("missing_data"), label("not_captured_notice")),
    ]
    if isinstance(selection, CalculationReviewSelection):
        append_calculation_overview(overview, snapshot, selection, label)
    else:
        overview.append((label("scope"), label("ledger_scope_notice")))
    overview.extend((label("finding"), _finding_words(item, label, names)) for item in snapshot.findings)
    overview.extend(
        (label(key), Decimal(count))
        for key, count in (
            ("result_count", len(snapshot.amounts) + len(snapshot.text_values)),
            ("ledger_row_count", len(snapshot.ledger_rows)),
            ("contribution_count", len(snapshot.contributions)),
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
    kinds = {item.contribution_id: item.kind for item in snapshot.contributions}
    words = dict.fromkeys(layout.label("source_kind_" + kinds[key].value) for key in contribution_ids if key in kinds)
    return "\n".join(words)


def _render_results(snapshot: ReviewSnapshot, layout: _ReviewLayout, names: _Names) -> None:
    label = layout.label
    if not isinstance(snapshot.selection, CalculationReviewSelection):
        return
    notes = _calculation_notes_by_casilla(snapshot, label)

    def casilla_cells(casilla_id: CasillaId) -> tuple[str, str | None]:
        return names.casilla_number(str(casilla_id)), names.casilla_concept(str(casilla_id))

    layout.table(
        TabName.CALCULOS,
        "results",
        "baseline_notice",
        _RESULT_HEADERS,
        [
            (
                *casilla_cells(item.casilla_id),
                item.row_id or "",
                item.value,
                str(item.value),
                item.currency or "",
                _source_kinds(snapshot, layout, item.contribution_ids),
                notes.get(str(item.casilla_id), ""),
            )
            for item in snapshot.amounts
        ]
        + [
            (
                *casilla_cells(item.casilla_id),
                "",
                item.value,
                item.value,
                "",
                _source_kinds(snapshot, layout, item.contribution_ids),
                notes.get(str(item.casilla_id), ""),
            )
            for item in snapshot.text_values
        ],
    )
    for index, amount in enumerate(snapshot.amounts, _FIRST_ROW):
        layout.numeric(
            TabName.CALCULOS, index, _RESULT_VALUE_COLUMN, amount.value, unit=amount.unit, currency=amount.currency
        )
    if snapshot.amounts:
        layout.style(
            TabName.CALCULOS,
            _FIRST_ROW,
            _HEADER_ROW + len(snapshot.amounts),
            _RESULT_VALUE_COLUMN,
            StyleRole.COMPUTED,
            start_column=_RESULT_VALUE_COLUMN,
        )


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
            for item in snapshot.contributions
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
