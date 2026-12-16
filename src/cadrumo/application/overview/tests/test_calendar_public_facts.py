"""Preparing a calendar's public facts fills the loaders the calendar reads, and changes no calendar."""

from __future__ import annotations

import sys
from collections import OrderedDict
from collections.abc import Callable
from datetime import date, timedelta
from types import FrameType

import pytest

from ....core.time.clock import today_madrid
from ....domain.calculations.registry import applicability, profile_grounding, temporal
from ....domain.calculations.registry.applicability_payer_facts import resolve_payer_fact_catalogue
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.authority_artifact import AuthorityComponentQuery, AuthorityGenerationPin
from ....domain.calculations.registry.authority_cache import RetainedAuthorityValue
from ....domain.calculations.registry.authority_store import SQLiteAuthorityReader
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.categories.registry import CATEGORY_PROFILE_FACT_ID
from ....domain.deadlines import effective_close, engine, festivos
from ...modelo import declaration_targets
from ..calendar import build_overview_calendar
from ..calendar_models import OverviewCalendarRange
from ..calendar_public_facts import prepare_calendar_public_facts
from .calendar_test_support import profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture
def _cold_loaders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "DEADLINE_WINDOW_INDEX", OrderedDict())
    monkeypatch.setattr(engine, "PUBLIC_WINDOW_DEADLINES", OrderedDict())
    monkeypatch.setattr(engine, "PUBLIC_EFFECTIVE_CLOSES", OrderedDict())
    monkeypatch.setattr(declaration_targets, "_ADMITTED_COORDINATES", OrderedDict())
    monkeypatch.setattr(festivos, "_holiday_calendar_cache", OrderedDict())
    monkeypatch.setattr(profile_grounding, "_grounding_index_cache", {})


@pytest.mark.usefixtures("_cold_loaders")
def test_preparing_loads_each_covered_year_s_windows_and_holidays_for_the_pinned_generation(
    operation: PinnedAuthorityOperation,
) -> None:
    today = today_madrid()
    prepare_calendar_public_facts(operation, today=today)

    support = operation.modelo_directory(operation.modelo_ids()[0]).supported_filing_years
    covered = OverviewCalendarRange(from_date=today, to_date=today + timedelta(days=90)).covered_years()
    supported = [year for year in covered if support is None or support.admits_filing_year(year)]
    assert supported
    windows = {year for pin, year in engine.DEADLINE_WINDOW_INDEX if pin == operation.pin()}
    holidays = {year for pin, year in festivos._holiday_calendar_cache if pin == operation.pin()}
    assert set(supported) <= windows
    assert holidays
    assert profile_grounding._grounding_index_cache, "the profile grounding index was left for the first read"


@pytest.mark.usefixtures("_cold_loaders")
def test_a_calendar_after_preparation_equals_one_derived_from_nothing(operation: PinnedAuthorityOperation) -> None:
    today = today_madrid()
    calendar_range = OverviewCalendarRange(from_date=today, to_date=today + timedelta(days=90))
    taxpayer = profile()

    derived = build_overview_calendar(taxpayer, calendar_range, operation=operation, today=today)
    engine.DEADLINE_WINDOW_INDEX.clear()
    engine.PUBLIC_WINDOW_DEADLINES.clear()
    engine.PUBLIC_EFFECTIVE_CLOSES.clear()
    festivos._holiday_calendar_cache.clear()
    prepare_calendar_public_facts(operation, today=today)
    prepared = build_overview_calendar(taxpayer, calendar_range, operation=operation, today=today)

    assert prepared.model_dump(exclude={"generated_at"}) == derived.model_dump(exclude={"generated_at"})


@pytest.mark.usefixtures("_cold_loaders")
def test_preparing_decodes_the_payer_fact_source_revisions_and_category_catalogue_home_reads(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_calendar_public_facts(operation, today=today_madrid())
    decoded: list[AuthorityComponentQuery] = []
    load_uncached = SQLiteAuthorityReader._load_uncached

    def counted(
        self: SQLiteAuthorityReader, query: AuthorityComponentQuery, *, pin: AuthorityGenerationPin
    ) -> RetainedAuthorityValue[object]:
        decoded.append(query)
        return load_uncached(self, query, pin=pin)

    monkeypatch.setattr(SQLiteAuthorityReader, "_load_uncached", counted)
    selected = 0
    with validating_governed_facts(operation):
        operation.governed_fact(CATEGORY_PROFILE_FACT_ID)
        for year in operation.supported_filing_years().years:
            for fact in resolve_payer_fact_catalogue(effective_date=date(year, 12, 31), authority=operation):
                source = fact.ledger_source
                support = None if source is None else operation.modelo_directory(source.modelo).supported_filing_years
                if source is None or (support is not None and not support.admits_filing_year(year)):
                    continue
                operation.revision_for_context(source.modelo, filing_year=year, period=source.period)
                selected += 1

    assert selected
    assert decoded == []


@pytest.mark.usefixtures("_cold_loaders")
def test_preparing_hydrates_every_modelo_s_applicability_rule(operation: PinnedAuthorityOperation) -> None:
    prepare_calendar_public_facts(operation, today=today_madrid())
    code = applicability._hydrate_declared_applicability_rule.__code__
    hydrated = 0
    previous = sys.getprofile()

    def observe(frame: FrameType, event: str, arg: object) -> None:
        nonlocal hydrated
        del arg
        if event == "call" and frame.f_code is code:
            hydrated += 1

    sys.setprofile(observe)
    try:
        with validating_governed_facts(operation):
            for modelo_id in operation.modelo_ids():
                applicability.modelo_requires_iva_regime(modelo_id, operation=operation)
    finally:
        sys.setprofile(previous)

    assert operation.modelo_ids()
    assert hydrated == 0


def _calls_during(code: object, action: Callable[[], object]) -> int:
    """Count the calls of the function with ``code`` that ``action`` makes on this thread."""
    calls = 0
    previous = sys.getprofile()

    def observe(frame: FrameType, event: str, arg: object) -> None:
        nonlocal calls
        del arg
        if event == "call" and frame.f_code is code:
            calls += 1

    sys.setprofile(observe)
    try:
        action()
    finally:
        sys.setprofile(previous)
    return calls


@pytest.mark.usefixtures("_cold_loaders")
def test_a_calendar_after_preparation_shifts_no_window_close_over_the_holidays(
    operation: PinnedAuthorityOperation,
) -> None:
    today = today_madrid()
    prepare_calendar_public_facts(operation, today=today)
    calendar_range = OverviewCalendarRange(from_date=today, to_date=today + timedelta(days=90))

    def build() -> object:
        with validating_governed_facts(operation):
            return build_overview_calendar(profile(), calendar_range, operation=operation, today=today)

    assert _calls_during(effective_close.effective_filing_deadline.__code__, build) == 0
    assert any(pin == operation.pin() for pin, _modelo, _window in engine.PUBLIC_WINDOW_DEADLINES)


@pytest.mark.usefixtures("_cold_loaders")
def test_preparing_selects_the_revision_of_every_period_a_declaration_may_be_started_for(
    operation: PinnedAuthorityOperation,
) -> None:
    prepare_calendar_public_facts(operation, today=today_madrid())

    def offer() -> object:
        with validating_governed_facts(operation):
            return declaration_targets.declaration_targets(operation, profile=None)

    assert _calls_during(temporal.select_revision_metadata.__code__, offer) == 0
