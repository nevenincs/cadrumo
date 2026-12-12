"""Load the public registry facts a calendar of the coming months reads, before anyone asks for one.

A calendar's first read in a process projects each covered year's deadline
windows and loads its holiday calendars from the pinned authority, and its
first applicability judgement proves that the published rules and profile
grounding were derived by this process's code: public facts and checks, shared
per generation by their own loaders. A worker that
is idle before sign-in prepares them through those same loaders, so the
person's first calendar reads them instead of deriving them. The first Home
read also selects, for every supported year, the revision each ledger-answered
payer fact is counted under, reads the profile category catalogue,
hydrates every modelo's applicability rule and selects the revision of every
period a new declaration may be started for, and a late obligation reads the
surcharge bands; those are prepared the same way.
Nothing here reads a profile.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING, Final

from ...domain.calculations.registry.applicability import modelo_requires_iva_regime
from ...domain.calculations.registry.applicability_payer_facts import resolve_payer_fact_catalogue
from ...domain.calculations.registry.applicability_rule_publication import published_applicability_fragment
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.profile_grounding import build_profile_grounding_index
from ...domain.categories.registry import CATEGORY_PROFILE_FACT_ID
from ...domain.deadlines.engine import prepare_public_window_deadlines
from ...domain.deadlines.errors import DeadlineValidationError, NoDeadlineWindowsError
from ...domain.deadlines.festivos import load_holiday_calendar
from ...domain.deadlines.recargo import load_recargo_bands
from ..aggregation.m232_registry_parameters import modelo_232_thresholds
from ..modelo.declaration_targets import admitted_declaration_coordinates
from .calendar_models import OverviewCalendarRange

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

_PREPARED_HORIZON: Final = timedelta(days=366)
"""How far past today the prepared years reach: the calendar's own ranges look months ahead."""


def prepare_calendar_public_facts(operation: PinnedAuthorityOperation, *, today: date) -> None:
    """Project the deadline windows of the years a calendar from ``today`` covers, with their public deadlines.

    Each window's effective close, payment cutoff and holiday calendars are
    derived here once for the generation; a calendar then judges only what
    concerns its own taxpayer.

    A year the registry does not support, or has no windows or published
    holidays for, is skipped: the calendar that asks for it reports it itself.
    """
    calendar_range = OverviewCalendarRange(from_date=today, to_date=today + _PREPARED_HORIZON)
    modelo_ids = operation.modelo_ids()
    support = operation.modelo_directory(modelo_ids[0]).supported_filing_years if modelo_ids else None
    if modelo_ids:
        published_applicability_fragment(operation, modelo_ids[0])
    build_profile_grounding_index(operation)
    with validating_governed_facts(operation):
        # Home's calendar starts with the last completed year, so it reads the year before that too.
        for year in (calendar_range.from_date.year - 2, *calendar_range.covered_years()):
            if support is not None and not support.admits_filing_year(year):
                continue
            try:
                prepare_public_window_deadlines(operation, year)
            except (NoDeadlineWindowsError, DeadlineValidationError):
                continue
        # A window of a covered year can close in the year after it.
        for year in (*calendar_range.covered_years(), calendar_range.to_date.year + 1):
            try:
                load_holiday_calendar(year, operation=operation)
            except DeadlineValidationError:
                continue
        # A late obligation's surcharge preview reads the published bands.
        load_recargo_bands(operation=operation)
        operation.governed_fact(CATEGORY_PROFILE_FACT_ID)
        _prepare_payer_fact_source_revisions(operation)
        # Asking each modelo's rule a question hydrates and keeps the rule for the generation.
        for modelo_id in modelo_ids:
            modelo_requires_iva_regime(modelo_id, operation=operation)
        admitted_declaration_coordinates(operation)


def _prepare_payer_fact_source_revisions(operation: PinnedAuthorityOperation) -> None:
    """Select each supported year's revision of every modelo a payer fact is counted under, and its thresholds.

    A ledger-answered fact counts under its source modelo's revision; a fact the
    taxpayer's stated records answer is judged against that revision's
    thresholds.
    """
    for year in operation.supported_filing_years().years:
        for fact in resolve_payer_fact_catalogue(effective_date=date(year, 12, 31)):
            source = fact.ledger_source or fact.records_source
            if source is None:
                continue
            support = operation.modelo_directory(source.modelo).supported_filing_years
            if support is not None and not support.admits_filing_year(year):
                continue
            records = fact.records_source
            if records is None:
                operation.revision_for_context(source.modelo, filing_year=year, period=source.period)
            else:
                # The one kind of stated records, Modelo 232 related-party operations, is judged against these.
                modelo_232_thresholds(year, operation=operation, modelo=records.modelo, period=records.period)


__all__ = ["prepare_calendar_public_facts"]
