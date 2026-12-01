"""A period is offered and named in the words the entry-options read serves, never in words the TUI builds."""

from __future__ import annotations

from dataclasses import dataclass
from typing import override
from uuid import UUID

import pytest
from textual.app import App, ComposeResult

from .....application.ledger.period_options import LedgerPeriodsQuery
from .....application.ledger.track_operation import LedgerTrackRequest
from .....application.ledger.tracking_projection import LedgerParticipationProjection
from .....application.operations.public_period import PublicPeriod
from .....core.config import override_settings
from .....core.errors.hierarchy import InternalInvariantError
from .....core.external_constants import SUPPORTED_OUTPUT_LANGUAGES, OutputLanguage
from .....core.filing_year import FilingYear
from .....core.i18n.render import tr
from .....core.period import Period
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.modelos.codes import ModeloCode
from ...aeat_sync.screen_presentation import declaration_address
from ...tests.settling import settle
from ..entries_trace import track_lines
from ..served_periods import (
    ServedPeriodPicker,
    ServedPeriodWords,
    ServedYearSelect,
    chosen_period,
    period_choices,
    year_choices,
)
from .entries_door_fixtures import ENTRIES_PROFILE_ID, MemoryEntriesLedger, entry_id
from .served_period_fixtures import ServedOptionsDoor, served_entry_options

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("7dd00000-0000-4000-8000-0000000000aa")


def test_every_period_choice_is_the_served_words_and_still_submits_its_code() -> None:
    served = served_entry_options(_PROFILE, None, OutputLanguage("es")).periods
    choices = period_choices(served)

    assert choices == tuple((period.name_words, period.period.code) for period in served.periods)
    assert dict((code, words) for words, code in choices)["0A"] != "0A"


def test_the_year_choices_are_the_served_years_newest_first() -> None:
    served = served_entry_options(_PROFILE, None, OutputLanguage("en")).periods
    envelope = filing_year_envelope()

    assert [year for _words, year in year_choices(served)] == [
        str(year) for year in range(envelope.horizon, envelope.floor - 1, -1)
    ]


@pytest.mark.asyncio
async def test_a_shown_period_is_written_in_the_words_served_for_its_year_and_language() -> None:
    year = filing_year_envelope().horizon
    door = ServedOptionsDoor(_PROFILE)
    words = ServedPeriodWords(door, profile_id=_PROFILE)
    period = PublicPeriod(filing_year=year, code="1T")
    labels: dict[str, str] = {}
    for language in ("es", "en", "es"):
        with override_settings(cadrumo_output_language=language):
            await words.fetch((period, None))
            labels[language] = words.label(period)
            assert words.label(None) == tr("tui.ledger.entry_tools.period.all")

    served = {
        language: {
            item.period.code: item.label_words
            for item in served_entry_options(_PROFILE, year, OutputLanguage(language)).periods.periods
        }["1T"]
        for language in ("es", "en")
    }
    assert labels == served
    assert str(year) in labels["es"]
    # Each year and language is read once; the second Spanish label reuses the first read.
    assert door.queries == [LedgerPeriodsQuery(year=year), LedgerPeriodsQuery(year=year)]


@pytest.mark.asyncio
async def test_a_period_shown_before_its_words_were_read_is_an_invariant_breach() -> None:
    words = ServedPeriodWords(ServedOptionsDoor(_PROFILE), profile_id=_PROFILE)
    with pytest.raises(InternalInvariantError):
        words.label(PublicPeriod(filing_year=filing_year_envelope().horizon, code="1T"))


@pytest.mark.asyncio
async def test_words_served_for_another_profile_are_refused() -> None:
    words = ServedPeriodWords(ServedOptionsDoor(UUID(int=1)), profile_id=_PROFILE)
    with pytest.raises(InternalInvariantError):
        await words.fetch((PublicPeriod(filing_year=filing_year_envelope().horizon, code="1T"),))


def test_a_chosen_year_and_period_name_one_period_and_half_a_choice_is_refused() -> None:
    year = filing_year_envelope().horizon
    with override_settings(cadrumo_output_language="en"):
        assert chosen_period(str(year), "0A") == PublicPeriod(filing_year=year, code="0A")
        assert chosen_period(None, None) is None
        with pytest.raises(ValueError, match=tr("tui.ledger.entry_tools.period.pair")):
            chosen_period(str(year), None)
        with pytest.raises(ValueError, match=tr("tui.ledger.entry_tools.period.pair")):
            chosen_period(None, "1T")
        with pytest.raises(ValueError, match=tr("tui.ledger.entry_tools.period.required")):
            chosen_period(None, None, required=True)
        with pytest.raises(ValueError, match=tr("tui.ledger.entry_tools.period.invalid")):
            chosen_period(str(year), "9Z")


@pytest.mark.asyncio
async def test_an_entry_used_by_a_declaration_names_its_period_in_the_served_words() -> None:
    year = filing_year_envelope().horizon
    ledger = MemoryEntriesLedger.with_entries(1)
    track = ledger.track(
        LedgerTrackRequest(
            profile_id=ENTRIES_PROFILE_ID, transaction_prefix=entry_id(0), output_language=OutputLanguage("es")
        )
    ).model_copy(
        update={
            "participated_in": (
                LedgerParticipationProjection(
                    calculation_revision_id="a" * 64,
                    work_unit_id="b" * 64,
                    modelo="303",
                    filing_year=year,
                    period=PublicPeriod(filing_year=year, code="2T"),
                    revision_state="PRESENTADO",
                    filing_record_id=None,
                    justificante_reference=None,
                ),
            )
        }
    )
    words = ServedPeriodWords(ServedOptionsDoor(ENTRIES_PROFILE_ID), profile_id=ENTRIES_PROFILE_ID)
    with override_settings(cadrumo_output_language="es"):
        await words.fetch((PublicPeriod(filing_year=year, code="2T"),))
        lines = track_lines(track, words)
        served = next(
            item.name_words
            for item in served_entry_options(ENTRIES_PROFILE_ID, year, OutputLanguage("es")).periods.periods
            if item.period.code == "2T"
        )
        expected = tr(
            "tui.ledger.entry_tools.trace.participation", modelo="303", year=year, period=served, state="PRESENTADO"
        )

    assert expected in lines


@dataclass
class _Row:
    modelo: ModeloCode
    filing_year: FilingYear
    period: Period


def test_an_aeat_sync_declaration_is_addressed_by_its_period_in_words() -> None:
    year = filing_year_envelope().horizon
    with override_settings(cadrumo_output_language="es"):
        address = declaration_address(_Row(ModeloCode("390"), year, Period.from_year_and_code(year, "0A")))
        annual = tr("application.modelo.finding_fact.period.annual")

    assert annual in address
    assert "0A" not in address.split()


class _PickerHost(App[None]):
    @override
    def compose(self) -> ComposeResult:
        yield ServedPeriodPicker(ServedOptionsDoor(_PROFILE), refused=print, prefix="host", profile_id=_PROFILE)


@pytest.mark.asyncio
@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
async def test_a_year_offered_as_a_choice_is_labelled_without_a_format_code(language: str) -> None:
    with override_settings(cadrumo_output_language=language):
        app = _PickerHost()
        async with app.run_test() as pilot:
            await settle(pilot)
            prompt = str(app.query_one("#host-year", ServedYearSelect).prompt)

    assert prompt == tr("tui.ledger.entry_tools.field.year", locale=language)
    assert "(" not in prompt
    assert not any(code in prompt for code in ("YYYY", "AAAA", "ÉÉÉÉ"))
