"""A profile detail stated per ejercicio names the ejercicios each of its values covers.

The imputation criterion is saved for one ejercicio at a time, and only a fact
dated into an ejercicio answers it. Its row used to show the bare stored value,
so "Devengo" stated for one year read as answering every year while a quarter
of the next year still asked for it. The overview now serves the row's words:
each value with its years, and that the other ejercicios state none.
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
from ...wizard.catalogue import build_setup_flow
from ..overview import ProfileFieldView, build_profile_overview, relocalize_profile_field

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE_ID = "44444444-4444-4444-8444-444444444444"
_CRITERION = "irpf.activity_income_imputation_criterion"
_ACCOUNTING = "irpf.codigo_comercio_accounting"
#: The newest supported ejercicio and the one before it.
_LATER = filing_year_envelope().horizon
_EARLIER = _LATER - 1


def _stated(path: str, value: object, ejercicio: int) -> UserProfileFact:
    return UserProfileFact(path=path, value=value, valid_from=date(ejercicio, 1, 1), valid_to=date(ejercicio, 12, 31))


def _rows(language: OutputLanguage, *facts: UserProfileFact) -> dict[str, ProfileFieldView]:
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
                *facts,
            ),
        )
        overview = build_profile_overview(
            record,
            label="Perfil",
            schema=operation.profile_schema(),
            flow=build_setup_flow(operation),
            authority=operation,
        )
    return {field.path: field for section in overview.sections for field in section.fields}


def test_a_criterion_stated_for_one_ejercicio_names_that_ejercicio_and_that_the_rest_state_none() -> None:
    row = _rows(OutputLanguage.ES, _stated(_CRITERION, "devengo", _EARLIER))[_CRITERION]

    assert row.value_words == f"Devengo ({_EARLIER}); los demás ejercicios, sin indicar"


def test_one_value_stated_for_two_ejercicios_lists_both_in_order() -> None:
    row = _rows(OutputLanguage.ES, _stated(_CRITERION, "devengo", _LATER), _stated(_CRITERION, "devengo", _EARLIER))[
        _CRITERION
    ]

    assert row.value_words == f"Devengo ({_EARLIER}, {_LATER}); los demás ejercicios, sin indicar"


def test_two_values_each_name_their_own_ejercicio() -> None:
    row = _rows(
        OutputLanguage.ES, _stated(_CRITERION, "devengo", _EARLIER), _stated(_CRITERION, "cobros_y_pagos", _LATER)
    )[_CRITERION]
    labels = {choice.value: choice.label for choice in row.choices}

    assert row.value_words == (
        f"{labels['devengo']} ({_EARLIER}); {labels['cobros_y_pagos']} ({_LATER}); los demás ejercicios, sin indicar"
    )
    assert labels["cobros_y_pagos"] != "cobros_y_pagos"


def test_an_undated_criterion_says_it_answers_no_ejercicio() -> None:
    row = _rows(OutputLanguage.ES, UserProfileFact(path=_CRITERION, value="devengo"))[_CRITERION]

    assert row.value_words == "Devengo (sin ejercicio, así que no sirve para ninguno)"


def test_an_unstated_criterion_has_no_words() -> None:
    assert _rows(OutputLanguage.ES)[_CRITERION].value_words is None


def test_the_accounting_election_shares_the_per_ejercicio_words() -> None:
    row = _rows(OutputLanguage.EN, _stated(_ACCOUNTING, True, _LATER))[_ACCOUNTING]
    labels = {choice.value: choice.label for choice in row.choices}

    assert row.value_words == f"{labels['true']} ({_LATER}); no other tax year stated"


def test_a_relocalized_row_keeps_its_ejercicios_in_the_new_language() -> None:
    row = _rows(OutputLanguage.ES, _stated(_CRITERION, "devengo", _EARLIER))[_CRITERION]

    with override_settings(cadrumo_output_language=OutputLanguage.EN):
        reworded = relocalize_profile_field(row)

    labels = {choice.value: choice.label for choice in reworded.choices}
    assert reworded.value_words == f"{labels['devengo']} ({_EARLIER}); no other tax year stated"
    assert reworded.value_words != row.value_words
