"""A stated profile date is served in the words the window reads every other date in.

The alta date of the activity used to show as its stored ISO text beside
dates that read as "15 sept" and the year. The overview now serves each stated
date's words beside the stored value, which stays the one text an edit writes.
"""

from __future__ import annotations

from datetime import date

import pytest

from ....core.config import override_settings
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.contribuyente.entity_type import entity_type_natural_person_token
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ..overview import ProfileFieldView, build_profile_overview

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE_ID = "44444444-4444-4444-8444-444444444444"
_ALTA = "censo.activity_start_date"
#: A first of January inside the supported envelope.
_ALTA_DAY = date(filing_year_envelope().horizon, 1, 1)


def _rows(language: OutputLanguage, *, alta: date | None) -> dict[str, ProfileFieldView]:
    with (
        override_settings(cadrumo_output_language=language),
        bundled_indexed_authority().operation() as operation,
        validating_governed_facts(operation),
    ):
        record = create_user_profile_record(
            context=operation.profile_create_context(),
            profile_id=_PROFILE_ID,
            setup_state=ProfileSetupState.INCOMPLETE,
            facts=(
                UserProfileFact(path="identity.tax_id", value="12345678Z"),
                UserProfileFact(
                    path="taxpayer_type.entity_type", value=entity_type_natural_person_token(authority=operation).value
                ),
                *(() if alta is None else (UserProfileFact(path=_ALTA, value=alta),)),
            ),
        )
        overview = build_profile_overview(
            record, label="Perfil", schema=operation.profile_schema(), authority=operation
        )
    return {field.path: field for section in overview.sections for field in section.fields}


@pytest.mark.parametrize(
    ("language", "words"),
    [(OutputLanguage.ES, "1 ene {year}"), (OutputLanguage.EN, "Jan 1, {year}")],
)
def test_a_stated_alta_date_reads_as_the_windows_other_dates(language: OutputLanguage, words: str) -> None:
    row = _rows(language, alta=_ALTA_DAY)[_ALTA]

    assert row.value == _ALTA_DAY.isoformat()
    assert row.value_words == words.format(year=_ALTA_DAY.year)


def test_only_a_stated_date_has_words() -> None:
    rows = _rows(OutputLanguage.ES, alta=None)

    assert rows[_ALTA].value_words is None
    # A field that is not a date never carries date words.
    assert rows["identity.tax_id"].value_words is None
