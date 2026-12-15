"""Scalar source and cell rendering for form workbooks.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal

from ....core.i18n.render import lookup_translation
from ....core.period import Period
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.schema import ModeloRevision
from ....domain.calculations.registry.schema_form_layouts import (
    FormContextFieldBlock,
    FormLayoutDefinition,
    FormRepeatingGroupBlock,
)
from ....domain.calculations.registry.schema_surfaces import CasillaDefinition
from ...export.review_form_data import ReviewSavedForm
from ...modelo.edit_value_grammar import ratio_unit
from ...modelo.settlement_casilla import declaration_result_casillas
from ...modelo.value_presentation import ValuePresentationKind, percentage_figure, value_presentation_kind
from ...modelo.work_form_context import export_decimal_index
from ...modelo.work_form_field_vocabulary import ModeloFormScalar
from ...modelo.work_form_models import ModeloFormRepeatingRow
from ...modelo.work_form_rates import read_design_value
from .errors import CalcSheetsEngineError
from .form_geometry import form_column_widths, form_sources
from .form_value_presentation import compact_date_casillas, compact_date_expression
from .number_formats import NumericFormatKind, numeric_format, percent_format
from .records import (
    SheetAdministrativeFrame,
    SheetCellAddress,
    SheetExportMetadata,
    SheetExportPlan,
    SheetFormulaCell,
    SheetMergedRange,
    SheetNumberFormat,
    SheetReviewMetadata,
    SheetRoundingRule,
    SheetRowHeight,
    SheetStyledRange,
    SheetTemplatePreviewMetadata,
    SheetValueCell,
    TabName,
)
from .theme import StyleRole

type CellFormat = tuple[NumericFormatKind, str]

_PLAIN_DECIMAL: CellFormat = ("decimal", "#,##0.############")


def casilla_cell(
    definition: CasillaDefinition | None, value: Decimal, *, currency: str | None = "EUR"
) -> tuple[Decimal, CellFormat]:
    """A box's saved figure as the number its cell holds, and the format the box's own declared type gives it.

    The format follows the box itself, never the cell beside it. A rate whose
    unit the registry declares holds its fraction and shows the percentage the
    report writes, with the same decimals: a tipo saved as ``21`` is the number
    0.21 shown as ``21 %``, so the spreadsheet's ``%`` never multiplies a figure
    that is already a percentage. Money shows its currency, a count no decimals,
    and a box the registry does not describe a plain decimal.
    """
    if definition is None:
        return value, _PLAIN_DECIMAL
    if value_presentation_kind(definition.data_type) is ValuePresentationKind.RATIO:
        maximum = None if definition.constraints is None else definition.constraints.max_value
        figure = percentage_figure(value, ratio_unit(definition.data_type, maximum))
        if figure is not None:
            exponent = figure.as_tuple().exponent
            places = -exponent if isinstance(exponent, int) and exponent < 0 else 0
            return figure.scaleb(-2), ("percentage", percent_format(places))
    return value, numeric_format(definition.data_type, currency=currency) or _PLAIN_DECIMAL


def saved_cell_value(value: ModeloFormScalar) -> str | Decimal | bool | None:
    """Convert saved scalar values to transport cell values."""
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    return value


class FormCellBuilder[M: (SheetExportMetadata, SheetReviewMetadata, SheetTemplatePreviewMetadata)]:
    """Render the corresponding declared form phase."""

    def __init__(
        self,
        plan: SheetExportPlan[M],
        registry_revision: ModeloRevision,
        modelo_id: str,
        frame: Period | SheetAdministrativeFrame,
        layout: FormLayoutDefinition,
        context: Callable[[FormContextFieldBlock], ModeloFormScalar],
        records: Callable[[FormRepeatingGroupBlock], tuple[bool, tuple[ModeloFormRepeatingRow, ...]]],
        *,
        saved_form: ReviewSavedForm | None = None,
        authority: GovernedFactSource,
    ) -> None:
        """Render or initialize this form component."""
        self.plan = plan
        self.registry_revision = registry_revision
        self.modelo_id = modelo_id
        self.frame = frame
        self.layout = layout
        self.context = context
        self.records = records
        self.saved_form = saved_form
        self.saved_labels = {label.key: label.text for label in saved_form.rendering.labels} if saved_form else None
        self.casillas = {c.id: c for c in registry_revision.casillas}
        self.compact_dates = compact_date_casillas(registry_revision)
        result = declaration_result_casillas(modelo_id, registry_revision, authority=authority)
        self.result_ids: frozenset[str] = frozenset(result.casilla_ids) if result is not None else frozenset()
        self.placements = {p.casilla_id: p for p in layout.placements}
        self.export_decimals = export_decimal_index(registry_revision)
        self.sources = form_sources(plan, self.casillas, saved_form, saved_cell_value)
        self.address_sources = {c.address.qualified(): c for c in (*plan.value_cells, *plan.formula_cells)}
        self.values: list[SheetValueCell] = []
        self.formulas: list[SheetFormulaCell] = []
        self.merges: list[SheetMergedRange] = []
        self.heights: list[SheetRowHeight] = []
        self.styles: list[SheetStyledRange] = []
        self.formats: list[SheetNumberFormat] = []
        self.row: int = 2
        self.binding_addresses: dict[str, SheetCellAddress] = {}
        self.column_widths = form_column_widths(layout)

    def localized(self, key: str | None) -> str | None:
        """Use captured original wording for a saved form, never today's catalogue."""
        if key is None:
            return None
        return self.saved_labels.get(key) if self.saved_labels is not None else lookup_translation(key, locale="es")

    def casilla_label(self, casilla_id: str) -> str:
        """Resolve one saved label from the original immutable presentation metadata."""
        casilla = self.casillas[casilla_id]
        if self.saved_labels is None:
            return casilla.label
        return next(
            (self.saved_labels[key] for key in casilla.localization_keys if key in self.saved_labels), "Dato guardado"
        )

    def text(self, text: str | Decimal | bool | None, column: int = 2) -> None:
        """Render or initialize this form component."""
        address = SheetCellAddress.at(TabName.FORM, self.row, column)
        self.values.append(SheetValueCell(address=address, value=text, role="label"))
        if isinstance(text, str):
            self.formats.append(SheetNumberFormat(address=address, data_type="text", pattern="@"))
        elif isinstance(text, Decimal):
            pattern = numeric_format("decimal")
            if pattern is not None:
                self.formats.append(SheetNumberFormat(address=address, data_type=pattern[0], pattern=pattern[1]))

    def span(self, start: int, end: int, role: StyleRole, *, boxed: bool = False) -> None:
        """Render or initialize this form component."""
        if start < end:
            self.merges.append(
                SheetMergedRange(
                    tab=TabName.FORM, start_row=self.row, end_row=self.row, start_column=start, end_column=end
                )
            )
        self.styles.append(
            SheetStyledRange(
                tab=TabName.FORM,
                start_row=self.row,
                end_row=self.row,
                start_column=start,
                end_column=end,
                role=role,
                wrap=True,
                boxed=boxed or role is StyleRole.FORM_SECTION,
            )
        )

    def line(self, text: str, role: StyleRole = StyleRole.FORM_LABEL) -> None:
        """Render or initialize this form component."""
        self.text(text)
        self.span(2, len(self.column_widths) - 1, role)
        self.heights.append(
            SheetRowHeight(tab=TabName.FORM, row=self.row, height_pixels=max(28, 20 * (1 + len(text) // 110)))
        )
        self.row += 1

    def _value_formula(
        self, source: SheetValueCell | SheetFormulaCell, casilla_id: str, address: SheetCellAddress
    ) -> None:
        reference = source.address.qualified()
        leaves = self.input_leaves(source, frozenset())
        guards = ",".join(f"ISBLANK({leaf})" for leaf in sorted(leaves))
        guard = f"OR({guards})" if len(leaves) > 1 else guards or f"ISBLANK({reference})"
        if isinstance(source, SheetFormulaCell) and source.missing_input_condition is not None:
            guard = source.missing_input_condition
        displayed = compact_date_expression(reference) if casilla_id in self.compact_dates else reference
        self.formulas.append(
            SheetFormulaCell(
                address=address,
                formula=f'IF({guard},"Sin dato",{displayed})',
                casilla_id=casilla_id,
                rounding_rule=SheetRoundingRule.NONE,
            )
        )

    def _value_style(
        self, source: SheetValueCell | SheetFormulaCell | None, casilla_id: str, column: int, end: int
    ) -> None:
        role = StyleRole.FORM_COMPUTED
        if isinstance(source, SheetValueCell) and source.role == "operator_input":
            role = StyleRole.FORM_INPUT
        if casilla_id in self.result_ids:
            role = StyleRole.FORM_RESULT
        self.span(column, end, role, boxed=True)

    def _figure(self, casilla_id: str, value: str | Decimal | bool | None, column: int) -> None:
        """Write a box's own figure, formatted by that box's declared type."""
        if not isinstance(value, Decimal):
            self.text(value, column)
            return
        address = SheetCellAddress.at(TabName.FORM, self.row, column)
        definition = self.casillas.get(casilla_id)
        if self.saved_form is not None:
            # A saved form shows the figure as the review's Cálculos sheet does.
            value, (data_type, pattern) = casilla_cell(definition, value)
        else:
            # A scenario form links its other boxes to the input sheets, whose
            # cells keep each figure on its own scale; a literal box matches them.
            data_type, pattern = (
                numeric_format(definition.data_type) if definition is not None else None
            ) or _PLAIN_DECIMAL
        self.values.append(SheetValueCell(address=address, value=value, role="label"))
        self.formats.append(SheetNumberFormat(address=address, data_type=data_type, pattern=pattern))

    def _design_figure(self, casilla_id: str, literal: str, decimals: int | None) -> Decimal | None:
        """The figure the official design prints in a box, read with the fichero's implied decimals.

        ``None`` when the design states no figure, as the editor form reads it:
        a file constant such as the 303's ``00000`` in boxes 151 and 17 is a
        placeholder the file always carries, not a rate, so its cell stays empty.
        """
        return read_design_value(literal, decimals if decimals is not None else self.export_decimals.get(casilla_id))

    def value(
        self, casilla_id: str, column: int, end: int, *, constant: str | None = None, decimals: int | None = None
    ) -> None:
        """Write one box's figure: the design's literal, the saved value, or a link to its source cell.

        Each figure takes the number format of its own box. A link copies the
        format of the source cell it reads; a saved form has no source sheet,
        so its figures are formatted from the box's declared type alone.
        """
        source = self.sources.get(casilla_id)
        address = SheetCellAddress.at(TabName.FORM, self.row, column)
        if constant is not None:
            self._figure(casilla_id, self._design_figure(casilla_id, constant, decimals), column)
        elif source is None:
            self.text("Sin dato", column)
        elif self.saved_form is not None and isinstance(source, SheetValueCell):
            self._figure(casilla_id, source.value, column)
        else:
            self._value_formula(source, casilla_id, address)
            for directive in self.plan.number_formats:
                if directive.address == source.address:
                    self.formats.append(directive.model_copy(update={"address": address}))
        self._value_style(source, casilla_id, column, end)

    def guarded_calculations(self) -> tuple[SheetFormulaCell, ...]:
        """Keep supporting calculations unknown when their scalar inputs are blank.

        The canonical arithmetic remains the populated branch. The same
        transitive-input policy already used by the form applies to every
        visible calculation, so supporting sheets cannot imply a known zero.
        """
        guarded: list[SheetFormulaCell] = []
        for cell in self.plan.formula_cells:
            if cell.missing_input_condition is not None:
                guarded.append(
                    cell.model_copy(update={"formula": f'IF({cell.missing_input_condition},"Sin dato",{cell.formula})'})
                )
                continue
            leaves = sorted(self.input_leaves(cell, frozenset()))
            if not leaves:
                guarded.append(cell)
                continue
            checks = ",".join(f"ISBLANK({leaf})" for leaf in leaves)
            condition = f"OR({checks})" if len(leaves) > 1 else checks
            guarded.append(cell.model_copy(update={"formula": f'IF({condition},"Sin dato",{cell.formula})'}))
        return tuple(guarded)

    def input_leaves(
        self,
        source: SheetValueCell | SheetFormulaCell,
        visited: frozenset[str],
    ) -> set[str]:
        """Conservatively require every transitive scalar input, including branch inputs.

        This projection does not resolve missing inputs to spreadsheet zero.
        Dynamic guards also react when an initially populated input is cleared.
        """
        address = source.address.qualified()
        if address in visited:
            raise CalcSheetsEngineError("form source formula dependency cycle")
        if isinstance(source, SheetValueCell):
            return {address} if source.role in ("operator_input", "parameter_value") or source.value is None else set()
        leaves: set[str] = set()
        for reference in re.findall(r"'[^']+'!\$?[A-Z]+\$?[0-9]+", source.formula):
            dependency = self.address_sources.get(reference.replace("$", ""))
            if dependency is not None:
                leaves.update(self.input_leaves(dependency, visited | {address}))
        return leaves
