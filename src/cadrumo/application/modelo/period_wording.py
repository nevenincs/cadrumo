"""A filing period in the filer's words: "1st quarter 2026", "Annual 2025", never ``1T`` or ``0A``.

The one rule that names a period, used by the declaration's form and by the
refusals that hold a period only as its public coordinates. It depends on
nothing but the period and the catalogue, so any message owner can word a
period without reaching the form.
"""

from __future__ import annotations

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.period import Period, PeriodError, PeriodKind


def filing_period_words(period: Period, *, locale: str) -> str:
    """Name ``period`` in ``locale``; a period without a worded name reads as its code and year."""
    code = str(period.code)
    year = period.filing_year
    if period.kind is PeriodKind.QUARTERLY and code[:1].isdigit():
        name = f"quarter_{code[0]}"
    elif period.kind is PeriodKind.MONTHLY and code.isdigit():
        name = f"month_{int(code):02d}"
    elif period.kind is PeriodKind.ANNUAL:
        name = "annual"
    else:
        return f"{code} {year}"
    return tr(f"workspace.modelo.period.{name}", year=year, locale=locale)


def period_coordinate_words(code: str, filing_year: str | int, language: OutputLanguage) -> str:
    """Name the period a refusal holds as its registry code and year, in words.

    Coordinates that do not form a filing period read as they stand.
    """
    try:
        period = Period.from_year_and_code(int(filing_year), code)
    except (PeriodError, ValueError):
        return f"{code} {filing_year}"
    return filing_period_words(period, locale=language.value)


__all__ = ["filing_period_words", "period_coordinate_words"]
