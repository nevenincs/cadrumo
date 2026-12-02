"""Render calculation identity and lifecycle facts on a review overview."""

from __future__ import annotations

from collections.abc import Callable

from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ...export.review_snapshot import CalculationReviewSelection, ReviewCalculationLifecycle, ReviewSnapshot
from ...modelo.calculation_report import report_catalogue_text
from ...modelo.calculation_summary_presentation import FACT_MODELO_LOCALE_KEY, FACT_PERIOD_LOCALE_KEY
from ...modelo.work_form_wording import modelo_title, period_words
from .workbook_cells import SheetCellValue

type ReviewLabelResolver = Callable[[str], str]


def append_calculation_overview(
    overview: list[tuple[SheetCellValue, ...]],
    snapshot: ReviewSnapshot,
    selection: CalculationReviewSelection,
    label: ReviewLabelResolver,
    language: OutputLanguage,
) -> None:
    """Append the captured lifecycle, then the modelo and period, in words and without identifiers."""
    lifecycle = snapshot.calculation_lifecycle
    overview.extend(
        (
            (
                label("calculation_state"),
                _calculation_state(lifecycle, label),
            ),
            (
                label("current_calculation"),
                _lifecycle_flag(lifecycle.is_current_calculation if lifecycle else None, label),
            ),
            (
                label("current_filing"),
                _lifecycle_flag(lifecycle.is_current_filing if lifecycle else None, label),
            ),
            (
                label("aeat_confirmation"),
                label("aeat_confirmation_" + lifecycle.aeat_confirmation.value)
                if lifecycle and (lifecycle.aeat_confirmation is not None and lifecycle.aeat_confirmation)
                else label("not_captured"),
            ),
            (
                label("filing_status"),
                label("filing_status_" + lifecycle.filing_status.value)
                if lifecycle and (lifecycle.filing_status is not None and lifecycle.filing_status)
                else label("not_captured"),
            ),
        )
    )
    overview.extend(
        (
            (report_catalogue_text(FACT_MODELO_LOCALE_KEY, language), modelo_title(selection.modelo, language)),
            (report_catalogue_text(FACT_PERIOD_LOCALE_KEY, language), review_period_words(selection, language)),
        )
    )


def review_period_words(selection: CalculationReviewSelection, language: OutputLanguage) -> str:
    """The reviewed period as the calculation report names it, such as ``2.º trimestre 2026``."""
    return period_words(Period.from_year_and_code(selection.filing_year, selection.period), language)


def _lifecycle_flag(value: bool | None, label: ReviewLabelResolver) -> str:
    if value is None:
        return label("not_captured")
    return label("yes") if value else label("no")


def _calculation_state(lifecycle: ReviewCalculationLifecycle | None, label: ReviewLabelResolver) -> str:
    return label("calculation_state_" + lifecycle.state.value) if lifecycle else label("not_captured")
