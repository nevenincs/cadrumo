"""Classifier diagnostics: model usage, cost and confidence over an optional served period.

A read-only report. Usage counts each provider's calls and what they cost;
confidence counts the classifications each provider proposed and how many fell
below the chosen threshold. An unpriced call is counted, never priced at zero.

The period is chosen from the served years and periods the ledger browse offers,
never typed, and is sent as its first and last day. Every figure is written by
the shared owners the rest of the workbench uses: a count in the language's
grouping, the cost through the money owner, and the threshold and mean
confidence as percentages. The threshold is shown and typed as a percentage
under its own label and sent as the fraction the operation takes. A cost of zero
and unpriced calls are left out while there are none.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import cast, override

from textual.widget import Widget
from textual.widgets import DataTable, Input, Static

from ....application.ledger.llm_diagnostics import DEFAULT_LOW_CONFIDENCE_THRESHOLD
from ....application.ledger.llm_diagnostics_operation import (
    LedgerLlmDiagnosticsProjection,
    LedgerLlmDiagnosticsRequest,
)
from ....application.modelo.edit_value_grammar import ModeloEditRatioUnit
from ....application.modelo.value_presentation import format_casilla_value, group_decimal_text
from ....application.operations.public_scalar import PublicDecimal
from ....core.decimal.coercion import coerce_finite_european_decimal
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import output_language, tr
from ..components.widgets import ContentDataTable
from .categorisation_common import CategorisationScreen, action, action_row, field, heading, line
from .categorisation_doors import LedgerLlmDiagnosticsDoorV1
from .controller import LedgerWorkspaceController
from .entries_common import entry_amount_words
from .served_periods import ServedPeriodPicker, served_options

#: The currency the classifier's providers price their calls in.
_COST_CURRENCY = "USD"
_HUNDRED = Decimal(100)


def count_words(count: int) -> str:
    """A count in the language's grouping ("12.000")."""
    text = str(count)
    return group_decimal_text(text, OutputLanguage(output_language())) or text


def percent_words(fraction: PublicDecimal | None) -> str:
    """A served fraction as the percentage a person reads ("50 %"), or a dash where none is served."""
    if fraction is None:
        return "-"
    return format_casilla_value(
        Decimal(fraction.decimal),
        data_type="ratio",
        language=OutputLanguage(output_language()),
        ratio_unit=ModeloEditRatioUnit.FRACTION,
    )


def cost_words(cost: PublicDecimal | None) -> str:
    """An estimated cost through the money owner, a dash where it is not known, nothing where it is zero."""
    if cost is None:
        return "-"
    if not Decimal(cost.decimal):
        return ""
    return entry_amount_words(cost.decimal, _COST_CURRENCY)


def read_threshold(typed: str) -> PublicDecimal:
    """Read a typed percentage as the fraction the operation takes; blank keeps the default.

    Raises:
        ValueError: With operator copy when the text is no percentage from 0 to 100.
    """
    stripped = typed.strip().removesuffix("%").strip()
    if not stripped:
        return PublicDecimal(decimal=str(DEFAULT_LOW_CONFIDENCE_THRESHOLD))
    percent = coerce_finite_european_decimal(stripped)
    if percent is None or not Decimal(0) <= percent <= _HUNDRED:
        raise ValueError(tr("tui.ledger.categorisation.diagnostics.threshold_invalid"))
    return PublicDecimal(decimal=str(percent / _HUNDRED))


def totals_text(report: LedgerLlmDiagnosticsProjection) -> str:
    """Summarise the whole report, one measure per line, leaving out counts that are zero."""
    snapshot = report.report
    lines = [tr("tui.ledger.categorisation.diagnostics.totals.calls", count=count_words(snapshot.total_calls))]
    cost = cost_words(snapshot.total_cost_estimate_usd)
    if snapshot.total_cost_estimate_usd is None:
        lines.append(tr("tui.ledger.categorisation.diagnostics.totals.cost_unknown"))
    elif cost:
        lines.append(tr("tui.ledger.categorisation.diagnostics.totals.cost", cost=cost))
    if snapshot.total_unpriced_calls:
        lines.append(
            tr(
                "tui.ledger.categorisation.diagnostics.totals.unpriced",
                count=count_words(snapshot.total_unpriced_calls),
            )
        )
    lines.append(
        tr(
            "tui.ledger.categorisation.diagnostics.totals.confidence",
            classified=count_words(snapshot.total_classified),
            low=count_words(snapshot.total_low_confidence),
            threshold=percent_words(snapshot.low_confidence_threshold),
        )
    )
    return "\n".join(lines)


class LedgerDiagnosticsScreen(CategorisationScreen):
    """Read the classifier's usage, cost and confidence report."""

    @override
    def banner(self) -> Static:
        return line("tui.ledger.categorisation.diagnostics.title", classes="cadrumo-banner")

    @override
    def prompt(self) -> Static:
        return line("tui.ledger.categorisation.diagnostics.prompt")

    def __init__(self, controller: LedgerWorkspaceController, *, door: LedgerLlmDiagnosticsDoorV1) -> None:
        """Keep the profile-bound diagnostics door."""
        super().__init__(controller, id="ledger-categorisation-diagnostics-screen")
        self.door = door
        self.report: LedgerLlmDiagnosticsProjection | None = None

    @override
    def compose_body(self) -> Iterator[Widget]:
        yield line("tui.ledger.categorisation.diagnostics.period")
        yield ServedPeriodPicker(
            served_options(self.controller), refused=self.refuse, prefix="categorisation-diagnostics"
        )
        yield line(
            "tui.ledger.categorisation.diagnostics.threshold_percent", id="categorisation-diagnostics-threshold-label"
        )
        yield field(
            "tui.ledger.categorisation.diagnostics.threshold_percent",
            id="categorisation-diagnostics-threshold",
            max_length=8,
        )
        yield action_row(action("tui.ledger.categorisation.diagnostics.read", id="categorisation-diagnostics-read"))
        yield Static("", id="categorisation-diagnostics-totals", markup=False)
        yield heading("tui.ledger.categorisation.diagnostics.usage_heading")
        yield ContentDataTable[str](id="categorisation-diagnostics-usage", cursor_type="row", zebra_stripes=True)
        yield heading("tui.ledger.categorisation.diagnostics.confidence_heading")
        yield ContentDataTable[str](id="categorisation-diagnostics-confidence", cursor_type="row", zebra_stripes=True)

    @override
    def mount_body(self) -> None:
        self.query_one("#categorisation-diagnostics-threshold", Input).value = percent_words(
            PublicDecimal(decimal=str(DEFAULT_LOW_CONFIDENCE_THRESHOLD))
        )
        self.run_read(self._read_typed)

    @override
    def paint_tables(self) -> None:
        usage = cast("DataTable[str]", self.query_one("#categorisation-diagnostics-usage", DataTable))
        if not usage.columns:
            usage.add_columns(
                tr("tui.ledger.categorisation.diagnostics.column.provider"),
                tr("tui.ledger.categorisation.diagnostics.column.calls"),
                tr("tui.ledger.categorisation.diagnostics.column.cost"),
                tr("tui.ledger.categorisation.diagnostics.column.unpriced"),
            )
        confidence = cast("DataTable[str]", self.query_one("#categorisation-diagnostics-confidence", DataTable))
        if not confidence.columns:
            confidence.add_columns(
                tr("tui.ledger.categorisation.diagnostics.column.provider"),
                tr("tui.ledger.categorisation.diagnostics.column.classified"),
                tr("tui.ledger.categorisation.diagnostics.column.low"),
                tr("tui.ledger.categorisation.diagnostics.column.medium"),
                tr("tui.ledger.categorisation.diagnostics.column.high"),
                tr("tui.ledger.categorisation.diagnostics.column.mean"),
            )
        usage.clear()
        confidence.clear()
        totals = self.query_one("#categorisation-diagnostics-totals", Static)
        report = self.report
        if report is None:
            totals.update("")
            return
        totals.update(totals_text(report))
        for row in report.report.usage_providers:
            usage.add_row(
                row.provider,
                count_words(row.calls),
                cost_words(row.cost_estimate_usd),
                count_words(row.unpriced_calls),
                key=row.provider,
            )
        for row in report.report.confidence_providers:
            confidence.add_row(
                row.provider,
                count_words(row.classified_count),
                count_words(row.low_confidence_count),
                count_words(row.medium_confidence_count),
                count_words(row.high_confidence_count),
                percent_words(row.mean_confidence),
                key=row.provider,
            )

    def _request(self) -> LedgerLlmDiagnosticsRequest:
        chosen = self.query_one("#categorisation-diagnostics-when", ServedPeriodPicker).chosen()
        period = None if chosen is None else chosen.to_period()
        return LedgerLlmDiagnosticsRequest(
            profile_id=self.door.profile_id,
            since=None if period is None else period.start_date,
            until=None if period is None else period.end_date,
            low_confidence_threshold=read_threshold(
                self.query_one("#categorisation-diagnostics-threshold", Input).value
            ),
        )

    async def _read_typed(self) -> None:
        await self._read(self._request())

    async def _read(self, request: LedgerLlmDiagnosticsRequest) -> None:
        self.report = await self.door(request)
        self.paint_tables()
        snapshot = self.report.report
        if not snapshot.usage_providers and not snapshot.confidence_providers:
            self.show_outcome(lambda: tr("tui.ledger.categorisation.diagnostics.empty"))
        else:
            self.show_outcome(None)

    @override
    def on_tool_button(self, button_id: str) -> None:
        if button_id != "categorisation-diagnostics-read":
            return
        try:
            request = self._request()
        except ValueError as error:
            self.refuse_error(error)
            return
        self.run_read(lambda: self._read(request))

    @override
    def clear_private_view(self) -> None:
        super().clear_private_view()
        self.report = None
        self.paint_tables()


__all__ = ["LedgerDiagnosticsScreen", "cost_words", "count_words", "percent_words", "read_threshold", "totals_text"]
